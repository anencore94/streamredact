package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"

	i "github.com/modelcontextprotocol/ext-interceptors/go/sdk/interceptors"
	"github.com/modelcontextprotocol/ext-interceptors/go/sdk/interceptors/chain"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

var (
	denied   = errors.New("request withheld")
	withheld = errors.New("result withheld")
)

// Pin both active hooks before opening a target connection. The policy
// service must keep the discovery metadata stable for this session.
func discover(ctx context.Context, cs *mcp.ClientSession) (*chain.Chain, error) {
	list, err := mcp.CallCustomMethod[*i.ListParams, *i.ListResult](ctx, cs, i.MethodList, nil)
	if err != nil || list == nil || len(list.Interceptors) != 2 {
		return nil, denied
	}
	var validate, mask bool
	for _, info := range list.Interceptors {
		if info.FailOpen || info.Mode != i.ModeActive || len(info.Hooks) != 1 {
			return nil, denied
		}
		hook := info.Hooks[0]
		if len(hook.Events) != 1 || hook.Events[0] != i.EventToolsCall {
			return nil, denied
		}
		switch info.Name {
		case "streamredact-check":
			validate = info.Type == i.TypeValidation && hook.Phase == i.PhaseRequest
		case "streamredact-mask":
			mask = info.Type == i.TypeMutation && hook.Phase == i.PhaseResponse
		}
	}
	if !validate || !mask {
		return nil, denied
	}
	ch := chain.NewChain()
	if ch.AddMCPServer(ctx, cs) != nil {
		return nil, denied
	}
	return ch, nil
}

// This host expects exactly one validator and one mutator on separate phases.
// A successful chain status alone does not prove the expected hook ran.
func execute(ctx context.Context, ch *chain.Chain, phase i.InterceptionPhase, input any) *chain.ExecutionResult {
	data, err := json.Marshal(input)
	if err != nil {
		return nil
	}
	r, err := ch.Execute(ctx, &chain.ExecutionParams{Event: i.EventToolsCall, Phase: phase, Payload: data, TimeoutMs: 5000})
	if err != nil || ctx.Err() != nil || r == nil || r.Status != chain.ChainSuccess || len(r.AbortedAt) != 0 ||
		len(r.Results) != 1 || r.Phase != phase || r.Event != i.EventToolsCall || r.Results[0].Phase != phase {
		return nil
	}
	return r
}

// A chain may succeed with an inconsistent positive decision. Only accept
// known nonblocking severities on both the result and individual messages.
func approved(v *i.ValidationResult) bool {
	if v == nil || !v.Valid || (v.Severity != "" && v.Severity != i.SeverityInfo && v.Severity != i.SeverityWarn) {
		return false
	}
	for _, msg := range v.Messages {
		if msg.Severity != i.SeverityInfo && msg.Severity != i.SeverityWarn {
			return false
		}
	}
	return true
}

// guardedRead connects to the target only after approval and exposes a single
// text block. The host owns the request until dispatch and never retries.
func guardedRead(ctx context.Context, ch *chain.Chain, endpoint, path string) (string, error) {
	params := &mcp.CallToolParams{Name: "read", Arguments: map[string]any{"path": path}}
	pre := execute(ctx, ch, i.PhaseRequest, params)
	if pre == nil {
		return "", denied
	}
	decision := pre.Results[0]
	if decision.Interceptor != "streamredact-check" || decision.Type != i.TypeValidation ||
		!approved(decision.Validation) || decision.Mutation != nil || pre.FinalPayload != nil {
		return "", denied
	}

	client := mcp.NewClient(&mcp.Implementation{Name: "guarded-reader", Version: "1"}, nil)
	target, err := client.Connect(ctx, &mcp.StreamableClientTransport{Endpoint: endpoint}, nil)
	if err != nil {
		return "", withheld
	}
	defer target.Close()
	result, err := target.CallTool(ctx, params)
	if err != nil || result == nil || result.IsError || result.NeedsInput() {
		return "", withheld
	}

	post := execute(ctx, ch, i.PhaseResponse, result)
	if post == nil {
		return "", withheld
	}
	mutation := post.Results[0]
	if mutation.Interceptor != "streamredact-mask" || mutation.Type != i.TypeMutation ||
		mutation.Mutation == nil || mutation.Validation != nil || len(post.FinalPayload) == 0 ||
		!bytes.Equal(post.FinalPayload, mutation.Payload) || !bytes.Equal(post.FinalPayload, mutation.Mutation.Payload) {
		return "", withheld
	}
	var clean mcp.CallToolResult
	if json.Unmarshal(post.FinalPayload, &clean) != nil || clean.IsError || clean.NeedsInput() || len(clean.Content) != 1 {
		return "", withheld
	}
	text, ok := clean.Content[0].(*mcp.TextContent)
	if !ok || text == nil {
		return "", withheld
	}
	return text.Text, nil
}
