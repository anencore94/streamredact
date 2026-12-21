package bifrostdlp

import (
	"bytes"
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/mark3labs/mcp-go/mcp"
	"github.com/mark3labs/mcp-go/server"
	bifrost "github.com/maximhq/bifrost/core"
	"github.com/maximhq/bifrost/core/schemas"
)

func TestMCPDispatch(t *testing.T) {
	var requests, received, calls atomic.Int64
	svc := server.NewMCPServer("local", "1", server.WithToolCapabilities(true))
	svc.AddTool(mcp.NewTool("read", mcp.WithString("path", mcp.Required())), func(_ context.Context, req mcp.CallToolRequest) (*mcp.CallToolResult, error) {
		calls.Add(1)
		path, _ := req.GetArguments()["path"].(string)
		if path != "DEMO-12345x" {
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
	client, err := bifrost.Init(context.Background(), schemas.BifrostConfig{
		Account: account{target.URL}, Logger: bifrost.NewNoOpLogger(),
		MCPPlugins: []schemas.MCPPlugin{guard},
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
			call := func(args string) *schemas.BifrostError {
				ctx := schemas.NewBifrostContext(context.Background(), time.Time{})
				if route == "chat" {
					_, e := client.ExecuteChatMCPTool(ctx, &schemas.ChatAssistantMessageToolCall{
						ID: schemas.Ptr("tool"), Type: schemas.Ptr("function"),
						Function: schemas.ChatAssistantMessageToolCallFunction{Name: schemas.Ptr("local-read"), Arguments: args}})
					return e
				}
				_, e := client.ExecuteResponsesMCPTool(ctx, &schemas.ResponsesToolMessage{
					CallID: schemas.Ptr("tool"), Name: schemas.Ptr("local-read"), Arguments: &args})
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
