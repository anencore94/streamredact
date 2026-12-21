package bifrostdlp

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"regexp"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/mark3labs/mcp-go/mcp"
	"github.com/mark3labs/mcp-go/server"
	bifrost "github.com/maximhq/bifrost/core"
	"github.com/maximhq/bifrost/core/schemas"
)

func TestMCPDispatch(t *testing.T) {
	for _, mode := range []string{"request", "block", "mask"} {
		t.Run(mode, func(t *testing.T) { testDispatch(t, mode) })
	}
}

func testDispatch(t *testing.T, mode string) {
	var requests, received, calls atomic.Int64
	svc := server.NewMCPServer("local", "1", server.WithToolCapabilities(true))
	svc.AddTool(mcp.NewTool("read", mcp.WithString("path", mcp.Required())), func(_ context.Context, req mcp.CallToolRequest) (*mcp.CallToolResult, error) {
		calls.Add(1)
		path, _ := req.GetArguments()["path"].(string)
		switch path {
		case "secret":
			return mcp.NewToolResultText("found DEMO-123456"), nil
		case "embedded":
			return mcp.NewToolResultText(`{"x":"DEMO-12345\u0036"}`), nil
		case "failure":
			return mcp.NewToolResultError("failure DEMO-123456"), nil
		case "DEMO-12345x":
		default:
			t.Error("unexpected tool argument")
		}
		return mcp.NewToolResultText(path), nil
	})
	handler := server.NewStreamableHTTPServer(svc)
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		if r.Body != nil {
			data, err := io.ReadAll(r.Body)
			if err != nil {
				t.Error(err)
				return
			}
			received.Add(int64(len(data)))
			r.Body = io.NopCloser(bytes.NewReader(data))
		}
		handler.ServeHTTP(w, r)
	}))
	t.Cleanup(target.Close)
	guard := &MCPGuard{Engine: engine(t)}
	var plugin schemas.MCPPlugin = guard
	switch mode {
	case "mask":
		plugin = guard.WithMaskedResults()
	case "block":
		plugin = guard.WithBlockedResults()
	}
	client, err := bifrost.Init(context.Background(), schemas.BifrostConfig{
		Account: account{target.URL}, Logger: bifrost.NewNoOpLogger(),
		MCPPlugins: []schemas.MCPPlugin{plugin},
		MCPConfig: &schemas.MCPConfig{ClientConfigs: []*schemas.MCPClientConfig{{
			ID: "local", Name: "local", ConnectionType: schemas.MCPConnectionTypeHTTP,
			ConnectionString: schemas.NewSecretVar(target.URL + "/mcp"), AuthType: schemas.MCPAuthTypeNone,
			ToolsToExecute: schemas.WhiteList{"read"},
		}}},
	})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(client.Shutdown)
	client.ConnectConfiguredMCPClients(context.Background(), nil)
	for _, route := range []string{"chat", "responses"} {
		t.Run(route, func(t *testing.T) {
			var released string
			call := func(args string) *schemas.BifrostError {
				released = ""
				ctx := schemas.NewBifrostContext(context.Background(), time.Time{})
				if route == "chat" {
					msg, e := client.ExecuteChatMCPTool(ctx, &schemas.ChatAssistantMessageToolCall{
						ID: schemas.Ptr("tool"), Type: schemas.Ptr("function"),
						Function: schemas.ChatAssistantMessageToolCallFunction{Name: schemas.Ptr("local-read"), Arguments: args}})
					if msg != nil {
						if mode != "request" && msg.MCPResult(msg.Content) != nil {
							t.Fatal("raw MCP result retained")
						}
						released = *msg.Content.ContentStr
					}
					return e
				}
				msg, e := client.ExecuteResponsesMCPTool(ctx, &schemas.ResponsesToolMessage{
					CallID: schemas.Ptr("tool"), Name: schemas.Ptr("local-read"), Arguments: &args})
				if msg != nil {
					released = *msg.Output.ResponsesToolCallOutputStr
				}
				return e
			}
			snapshot := func() [3]int64 { return [3]int64{requests.Load(), received.Load(), calls.Load()} }
			before := snapshot()
			for _, args := range []string{
				`{"path":"` + strings.Repeat("x", 1<<20) + ` DEMO-123456"}`,
				`{"path":"DEMO-123456"}`, `{"path":"DEMO-12345\u0036"}`, `{"DEMO-123456":"x"}`, `{"path":"{\"a\":\"DEMO-123456\"}"}`, `{"path":"ok","path":"ok"}`, `[]`, `{`,
			} {
				if blocked := call(args); blocked == nil || blocked.StatusCode == nil || *blocked.StatusCode != 403 || snapshot() != before {
					t.Fatalf("expected 403 and zero target traffic: %d bytes, %v, %v -> %v", len(args), blocked, before, snapshot())
				}
			}
			if e := call(`{"path":"DEMO-12345x"}`); e != nil || calls.Load() != before[2]+1 || received.Load() <= before[1] {
				t.Fatalf("clean call failed %v %v -> %v", e, before, snapshot())
			}
			if released != "DEMO-12345x" {
				t.Fatal("changed near miss")
			}
			if mode == "request" {
				return
			}
			for _, path := range []string{"secret", "embedded", "failure"} {
				prior := calls.Load()
				e := call(`{"path":"` + path + `"}`)
				if calls.Load() != prior+1 {
					t.Fatal("unexpected retry or missing dispatch")
				}
				if path == "secret" && mode == "mask" && os.Getenv("STREAMREDACT_TEST_BACKEND") == "native" {
					if e != nil || released != "found [REDACTED]" {
						t.Fatalf("mask failed: %v %q", e, released)
					}
				} else if e == nil || e.StatusCode == nil || *e.StatusCode != 403 || released != "" || strings.Contains(e.Error.Message, "DEMO") {
					t.Fatalf("expected sanitized failure for %s: %v %q", path, e, released)
				}
			}

		})
	}
}

func TestMCPGuardShapes(t *testing.T) {
	ctx := schemas.NewBifrostContext(context.Background(), time.Time{})
	guard := &MCPGuard{Engine: engine(t)}
	tool := &schemas.ResponsesToolMessage{Name: schemas.Ptr("local-read"), Arguments: schemas.Ptr("{}")}
	cases := []*schemas.BifrostMCPRequest{
		nil, {}, {RequestType: "unknown"},
		{RequestType: schemas.MCPRequestTypeExecuteTool},
		{RequestType: schemas.MCPRequestTypeListTools, ResponsesToolMessage: tool},
		{RequestType: schemas.MCPRequestTypeChatToolCall, ResponsesToolMessage: tool},
		{RequestType: schemas.MCPRequestTypeResponsesToolCall, ResponsesToolMessage: tool, ChatAssistantMessageToolCall: &schemas.ChatAssistantMessageToolCall{}},
		{RequestType: schemas.MCPRequestTypeResponsesToolCall, ResponsesToolMessage: tool, ClientName: "DEMO-123456"},
		{RequestType: schemas.MCPRequestTypeResponsesToolCall, ResponsesToolMessage: &schemas.ResponsesToolMessage{Name: schemas.Ptr("DEMO-123456"), Arguments: schemas.Ptr("{}")}},
	}
	for i, req := range cases {
		out, stop, err := guard.PreMCPHook(ctx, req)
		if out != nil || err != nil || stop == nil || stop.Error == nil || stop.Error.AllowFallbacks == nil || *stop.Error.AllowFallbacks || strings.Contains(stop.Error.Error.Message, "DEMO") {
			t.Fatalf("case %d did not fail closed", i)
		}
	}
	valid := &schemas.BifrostMCPRequest{RequestType: schemas.MCPRequestTypeResponsesToolCall, ResponsesToolMessage: tool}
	guard.Engine.Close()
	if out, stop, _ := guard.PreMCPHook(ctx, valid); out != nil || stop == nil {
		t.Fatal("closed engine allowed dispatch")
	}
}

func TestMCPResultProjection(t *testing.T) {
	ctx := schemas.NewBifrostContext(context.Background(), time.Time{})
	guard := (&MCPGuard{Engine: engine(t)}).WithMaskedResults()
	chat := &schemas.ChatMessage{Role: schemas.ChatMessageRoleTool, ChatToolMessage: &schemas.ChatToolMessage{ToolCallID: schemas.Ptr("call")}, Content: &schemas.ChatMessageContent{ContentStr: schemas.Ptr("clean")}}
	raw := mcp.NewToolResultText("DEMO-123456")
	chat.SetMCPResult(raw, chat.Content)
	r := &schemas.BifrostMCPResponse{ChatMessage: chat, ExtraFields: schemas.BifrostMCPResponseExtraFields{MCPRequestType: schemas.MCPRequestTypeChatToolCall}}
	out, blocked, err := guard.PostMCPHook(ctx, r, nil)
	if err != nil || blocked != nil || out == nil || out.ChatMessage == nil || *out.ChatMessage.Content.ContentStr != "clean" || out.ChatMessage.MCPResult(out.ChatMessage.Content) != nil || chat.MCPResult(chat.Content) != raw {
		t.Fatal("unsafe projection or mutated SDK input")
	}
	for _, bad := range []string{`{"note":"DEMO-123456"}`, `{"x":["DEMO-12345\u0036"]}`, "\xff"} {
		chat.Content.ContentStr = &bad
		if out, stop, e := guard.PostMCPHook(ctx, r, nil); out != nil || stop == nil || e != nil {
			t.Fatal("unsupported output released")
		}
	}
	chat.Content = &schemas.ChatMessageContent{ContentBlocks: []schemas.ChatContentBlock{{Type: schemas.ChatContentBlockTypeText, Text: schemas.Ptr("ok")}}}
	if out, stop, _ := guard.PostMCPHook(ctx, r, nil); out != nil || stop == nil {
		t.Fatal("non-string result released")
	}
}

func TestMCPMaskResidualAndUnicode(t *testing.T) {
	ctx := schemas.NewBifrostContext(context.Background(), time.Time{})
	e := testEngine(t, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}","deny\\[REDACTED\\]","\\xF0"]}`))
	guard := (&MCPGuard{Engine: e}).WithMaskedResults().(*resultGuard)
	gap := strings.Repeat("한", 1<<18)
	for _, text := range []string{
		gap + "denyDEMO-123456", // replacement creates a new match
		gap + "DEMO-123456\xff", // malformed input after a raw match
		gap + "🙂",               // a byte match leaves an invalid UTF-8 suffix
		`{"note":"DEMO-12345\u0036"}`,
	} {
		if out, ok := guard.cleanText(ctx, text); ok || out != "" {
			t.Fatal("unsafe result released")
		}
	}
	if out, ok := guard.cleanText(ctx, gap+"DEMO-12345X"); !ok || out != gap+"DEMO-12345X" {
		t.Fatal("changed a near miss")
	}
	out, ok := guard.cleanText(ctx, gap+"DEMO-123456")
	if os.Getenv("STREAMREDACT_TEST_BACKEND") == "native" {
		if !ok || out != gap+"[REDACTED]" {
			t.Fatal("incorrect late mask")
		}
	} else if ok || out != "" {
		t.Fatal("mask unavailable, expected denial")
	}
}

// BenchmarkMCPText covers a single decoded plain field and rechecks the
// marker output. Transport and the rest of the SDK envelope are excluded.
func BenchmarkMCPText(b *testing.B) {
	if os.Getenv("STREAMREDACT_TEST_BACKEND") != "native" {
		b.Skip("requires native masking")
	}
	ctx := schemas.NewBifrostContext(context.Background(), time.Time{})
	e, err := dlp.NewNative(ctx, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 1)
	if err != nil {
		b.Fatal(err)
	}
	defer e.Close()
	policy := (&MCPGuard{Engine: e}).WithMaskedResults().(*resultGuard)
	rx := regexp.MustCompile("(?i)DEMO-[0-9]{6}")
	for _, size := range []int{256, 1 << 20} {
		for _, fixture := range []struct {
			name     string
			perBlock int
		}{{"0", 0}, {"1", 1}, {"16", 16}, {"late", 0}} {
			var text string
			if fixture.name == "late" {
				text = strings.Repeat("x", size-len("DEMO-123456")) + "DEMO-123456"
			} else {
				blockSize := min(size, 1024)
				block := strings.Repeat("DEMO-123456 ", fixture.perBlock) + "DEMO-12345x "
				text = strings.Repeat(block+strings.Repeat("x", blockSize-len(block)), size/blockSize)
			}
			want := strings.ReplaceAll(text, "DEMO-123456", "[REDACTED]")
			for _, impl := range []string{"go_re", "native"} {
				b.Run(fmt.Sprintf("%s/%d/%s", impl, size, fixture.name), func(b *testing.B) {
					b.SetBytes(int64(size))
					b.ReportAllocs()
					for b.Loop() {
						var got string
						var ok bool
						if impl == "native" {
							got, ok = policy.cleanText(ctx, text)
						} else {
							got, ok = text, true
							if rx.MatchString(text) {
								got = rx.ReplaceAllLiteralString(text, "[REDACTED]")
								ok = !rx.MatchString(got)
							}
						}
						if !ok || got != want {
							b.Fatal("unexpected output")
						}
					}
				})
			}
		}
	}
}
