// Loopback probe using the working group's Go wire types and method registration.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"time"

	i "github.com/modelcontextprotocol/ext-interceptors/go/sdk/interceptors"
	"github.com/modelcontextprotocol/ext-interceptors/go/sdk/interceptors/extension"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func check(ok bool, step string) {
	if !ok {
		panic(step)
	}
}

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	client := mcp.NewClient(&mcp.Implementation{Name: "streamredact-test", Version: "1"}, nil)
	check(extension.RegisterSendingMethods(client) == nil, "register")
	cs, err := client.Connect(ctx, &mcp.StreamableClientTransport{Endpoint: os.Args[1]}, nil)
	check(err == nil, "connect")
	defer cs.Close()
	if len(os.Args) == 4 {
		ch, err := discover(ctx, cs)
		if os.Args[3] == "missing-hook" {
			check(err == denied && ch == nil, "incomplete discovery")
			return
		}
		check(err == nil, "discover")
		path, want, expected := "public", "ok", error(nil)
		switch os.Args[3] {
		case "deny":
			path, want, expected = "DEMO-123456", "", denied
		case "card-deny":
			path, want, expected = "4111111111111111", "", denied
		case "card-mask":
			path, want = "statement", "Card [REDACTED]"
		case "missing", "error-message", "error-severity":
			want, expected = "", denied
		case "mask":
			path, want = "secret", "found [REDACTED]"
		case "embedded", "error":
			path, want, expected = os.Args[3], "", withheld
		case "conflicting-mask":
			path, want, expected = "statement", "", withheld
		case "missing-mask":
			path, want, expected = "secret", "", withheld
		case "clean", "warning":
		default:
			panic("unknown scenario")
		}
		text, err := guardedRead(ctx, ch, os.Args[2], path)
		check(text == want && err == expected, "unexpected host verdict: "+os.Args[3])
		return
	}
	all, err := mcp.CallCustomMethod[*i.ListParams, *i.ListResult](ctx, cs, i.MethodList, nil)
	check(err == nil && len(all.Interceptors) == 2, "list without params")
	listed, err := mcp.CallCustomMethod[*i.ListParams, *i.ListResult](ctx, cs, i.MethodList, &i.ListParams{Event: i.EventToolsCall})
	check(err == nil && len(listed.Interceptors) == 2, "list")
	validate, mask := listed.Interceptors[0], listed.Interceptors[1]
	check(validate.Type == i.TypeValidation && mask.Type == i.TypeMutation && !validate.FailOpen && !mask.FailOpen, "metadata")
	invoke := func(name string, phase i.InterceptionPhase, body string) (*i.InvokeResult, error) {
		return mcp.CallCustomMethod[*i.InvokeParams, *i.InvokeResult](ctx, cs, i.MethodInvoke, &i.InvokeParams{Name: name, Phase: phase, Event: i.EventToolsCall, Payload: json.RawMessage(body)})
	}
	_, err = invoke(validate.Name, i.PhaseRequest, `{"method":"tools/call","params":{"name":"read","arguments":{}}}`)
	check(err != nil, "wrong wire shape")
	for _, tc := range []struct {
		input string
		allow bool
	}{
		{`{"name":"read","arguments":{"path":"public"}}`, true},
		{`{"name":"read","arguments":{"path":"DEMO-12345\u0036"}}`, false},
		{`{"name":"payments.submit","arguments":{"amount_minor":1234}}`, true},
		{`{"name":"payments.submit","arguments":{"cvv2":"000"}}`, false},
		{`{"name":"payments.submit","arguments":{"card":"4111 1111 1111 111\u0031"}}`, false},
		{`{"name":"read","arguments":[]}`, false},
	} {
		res, err := invoke(validate.Name, i.PhaseRequest, tc.input)
		check(err == nil && res.Validation != nil && res.Validation.Valid == tc.allow, "validation")
		if !tc.allow {
			check(len(res.Validation.Messages) == 1 && res.Validation.Messages[0].Severity == i.SeverityError, "blocking severity")
		}
	}
	for _, tc := range []struct {
		input, want string
		changed     bool
	}{
		{"Card 4111111111111111", "Card [REDACTED]", true},
		{"public", "public", false}, {"found DEMO-123456", "found [REDACTED]", true},
	} {
		body := fmt.Sprintf(`{"content":[{"type":"text","text":%q}]}`, tc.input)
		res, err := invoke(mask.Name, i.PhaseResponse, body)
		check(err == nil && res.Mutation != nil && res.Mutation.Modified == tc.changed, "mutation")
		check(bytes.Equal(res.Payload, res.Mutation.Payload), "mismatched output")
		var result struct{ Content []struct{ Text string } }
		check(json.Unmarshal(res.Payload, &result) == nil && len(result.Content) == 1 && result.Content[0].Text == tc.want, "masked content")
	}
	_, err = invoke(mask.Name, i.PhaseResponse, `{"content":[{"type":"image"}]}`)
	check(err != nil, "unsupported output")
	fmt.Println("PASS Go interceptor client")
}
