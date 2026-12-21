package bifrostdlp

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	bifrost "github.com/maximhq/bifrost/core"
	"github.com/maximhq/bifrost/core/schemas"
)

type account struct{ url string }

func (a account) GetConfiguredProviders() ([]schemas.ModelProvider, error) {
	return []schemas.ModelProvider{schemas.OpenAI}, nil
}
func (a account) GetConfigForProvider(schemas.ModelProvider) (*schemas.ProviderConfig, error) {
	return &schemas.ProviderConfig{
		NetworkConfig:            schemas.NetworkConfig{BaseURL: a.url, AllowPrivateNetwork: true, DefaultRequestTimeoutInSeconds: 5},
		ConcurrencyAndBufferSize: schemas.ConcurrencyAndBufferSize{Concurrency: 1, BufferSize: 4},
	}, nil
}
func (a account) GetKeysForProvider(context.Context, schemas.ModelProvider) ([]schemas.Key, error) {
	return []schemas.Key{{ID: "local", Value: *schemas.NewSecretVar("local-test"), Models: schemas.WhiteList{"*"}, Weight: 1}}, nil
}

func engine(t *testing.T) *dlp.Engine {
	t.Helper()
	return testEngine(t, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`))
}

func testEngine(t *testing.T, policy []byte) *dlp.Engine {
	t.Helper()
	var e *dlp.Engine
	var err error
	if os.Getenv("STREAMREDACT_TEST_BACKEND") == "native" {
		e, err = dlp.NewNative(context.Background(), policy, 1)
	} else {
		var wasm []byte
		wasm, err = os.ReadFile(os.Getenv("STREAMREDACT_WASM"))
		if err == nil {
			e, err = dlp.New(context.Background(), wasm, policy, 1)
		}
	}
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	return e
}

func chat(text string) *schemas.BifrostChatRequest {
	return &schemas.BifrostChatRequest{Provider: schemas.OpenAI, Model: "gpt-4o-mini",
		Fallbacks: []schemas.Fallback{{Provider: schemas.OpenAI, Model: "backup"}},
		Input:     []schemas.ChatMessage{{Role: schemas.ChatMessageRoleUser, Content: &schemas.ChatMessageContent{ContentStr: &text}}}}
}

// Check the actual request at the SDK hook boundary, after any SDK rewrites.
type livePlugin struct {
	*Plugin
	direct atomic.Int64
}

func (p *livePlugin) PreLLMHook(ctx *schemas.BifrostContext, r *schemas.BifrostRequest) (*schemas.BifrostRequest, *schemas.LLMPluginShortCircuit, error) {
	if inspectable(ctx, r) && project(r.ChatRequest, &sdk.View{}) {
		p.direct.Add(1)
	}
	return p.Plugin.PreLLMHook(ctx, r)
}

func TestLiveCore(t *testing.T) {
	var calls, received atomic.Int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(r.Body)
		if err != nil {
			t.Error(err)
		}
		calls.Add(1)
		received.Add(int64(len(body)))
		if !strings.Contains(string(body), "public") {
			t.Error("unexpected provider payload")
		}
		var request struct{ Stream bool }
		if err := json.Unmarshal(body, &request); err != nil {
			t.Error(err)
		}
		if request.Stream {
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, `data: {"id":"test","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini","choices":[{"index":0,"delta":{"role":"assistant","content":"ok"},"finish_reason":null}]}

data: {"id":"test","object":"chat.completion.chunk","created":1,"model":"gpt-4o-mini","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]

`)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"id":"test","object":"chat.completion","created":1,"model":"gpt-4o-mini","choices":[{"index":0,"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}`)
	}))
	defer srv.Close()
	plugin := &livePlugin{Plugin: &Plugin{Engine: engine(t)}}
	client, err := bifrost.Init(context.Background(), schemas.BifrostConfig{
		Account: account{srv.URL}, Logger: bifrost.NewNoOpLogger(), LLMPlugins: []schemas.LLMPlugin{plugin},
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Shutdown()
	ctx, cancel := schemas.NewBifrostContextWithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if _, failure := client.ChatCompletionRequest(ctx, chat("public")); failure != nil {
		t.Fatalf("allow failed: %v", failure.Error)
	}
	first := received.Load()
	if first == 0 || calls.Load() != 1 {
		t.Fatal("regular allow did not reach provider once")
	}
	streamCtx, stopStream := schemas.NewBifrostContextWithTimeout(context.Background(), 20*time.Second)
	defer stopStream()
	chunks, failure := client.ChatCompletionStreamRequest(streamCtx, chat("public"))
	if failure != nil || chunks == nil {
		t.Fatalf("stream allow failed: %+v", failure)
	}
	sawResponse := false
	for chunk := range chunks {
		if chunk.BifrostError != nil {
			t.Fatal("unexpected stream error")
		}
		if chunk.BifrostChatResponse != nil {
			sawResponse = true
		}
	}
	before := received.Load()
	if !sawResponse || before <= first || calls.Load() != 2 {
		t.Fatalf("unexpected allow count %d", calls.Load())
	}
	for _, text := range []string{
		strings.Repeat("x", 65535) + " DEMO-123456",
		strings.Repeat("x", (1<<20)-11) + "DEMO-123456",
		`{"path":"DEMO-\u003123456"}`,
	} {
		for _, stream := range []bool{false, true} {
			req := chat(text)
			c, stop := schemas.NewBifrostContextWithCancel(context.Background())
			var failure *schemas.BifrostError
			if stream {
				_, failure = client.ChatCompletionStreamRequest(c, req)
			} else {
				_, failure = client.ChatCompletionRequest(c, req)
			}
			stop()
			if failure == nil || failure.StatusCode == nil || *failure.StatusCode != 403 {
				t.Fatalf("expected DLP denial, stream=%v: %+v", stream, failure)
			}
			if received.Load() != before || calls.Load() != 2 {
				t.Fatal("provider received a denied request")
			}
		}
	}
	if n := plugin.direct.Load(); n != 8 {
		t.Fatalf("direct SDK cases %d, want 8", n)
	}
	t.Log("Bifrost core: regular and stream allows each reached provider once, 6 denials added 0 calls and 0 bytes")
}

func TestEscapedToolArgumentsAndFailClosed(t *testing.T) {
	e := engine(t)
	p := Plugin{Engine: e}
	ctx, cancel := schemas.NewBifrostContextWithCancel(context.Background())
	defer cancel()
	for _, kind := range []string{"arguments", "raw", "unsupported", "closed"} {
		req := &schemas.BifrostRequest{RequestType: schemas.ChatCompletionRequest, ChatRequest: chat("public")}
		switch kind {
		case "arguments":
			name := "lookup"
			req.ChatRequest.Input = append(req.ChatRequest.Input, schemas.ChatMessage{Role: schemas.ChatMessageRoleAssistant,
				ChatAssistantMessage: &schemas.ChatAssistantMessage{ToolCalls: []schemas.ChatAssistantMessageToolCall{{
					Function: schemas.ChatAssistantMessageToolCallFunction{Name: &name, Arguments: `{"query":"DEMO-\u003123456"}`},
				}}}})
		case "raw":
			req.ChatRequest.RawRequestBody = []byte("{}")
		case "unsupported":
			req.RequestType = schemas.ResponsesRequest
		case "closed":
			e.Close()
		}
		_, short, err := p.PreLLMHook(ctx, req)
		if err != nil || short == nil || short.Error == nil || short.Error.AllowFallbacks == nil || *short.Error.AllowFallbacks {
			t.Fatalf("unsafe denial for %s", kind)
		}
	}
}
