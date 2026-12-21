package bifrostdlp

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/anencore94/streamredact/bindings/go/internal/sdktest"
	bifrost "github.com/maximhq/bifrost/core"
	"github.com/maximhq/bifrost/core/schemas"
)

func history(arguments, result string) *schemas.BifrostResponsesRequest {
	user, text := schemas.ResponsesInputMessageRoleUser, "read public file"
	call, output := schemas.ResponsesMessageTypeFunctionCall, schemas.ResponsesMessageTypeFunctionCallOutput
	id, name, store := "call_1", "lookup", false
	return &schemas.BifrostResponsesRequest{
		Provider: schemas.OpenAI, Model: "gpt-4o-mini",
		Params:    &schemas.ResponsesParameters{Store: &store},
		Fallbacks: []schemas.Fallback{{Provider: schemas.OpenAI, Model: "backup"}},
		Input: []schemas.ResponsesMessage{
			{Role: &user, Content: &schemas.ResponsesMessageContent{ContentStr: &text}},
			{Type: &call, ResponsesToolMessage: &schemas.ResponsesToolMessage{CallID: &id, Name: &name, Arguments: &arguments}},
			{Type: &output, ResponsesToolMessage: &schemas.ResponsesToolMessage{CallID: &id, Output: &schemas.ResponsesToolMessageOutputStruct{ResponsesToolCallOutputStr: &result}}},
		},
	}
}

func TestResponsesCore(t *testing.T) {
	var calls, received atomic.Int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		body, err := io.ReadAll(r.Body)
		received.Add(int64(len(body)))
		var request struct {
			Stream bool
			Store  *bool
			Input  []struct{ Arguments, Output string }
		}
		if err != nil || json.Unmarshal(body, &request) != nil || len(request.Input) != 3 || request.Store == nil || *request.Store ||
			request.Input[1].Arguments != `{"path":"README"}` || request.Input[2].Output != "public" || !strings.HasSuffix(r.URL.Path, "/responses") {
			t.Error("unexpected Responses provider request")
		}
		reply := `{"id":"resp_1","object":"response","status":"completed","model":"gpt-4o-mini","output":[]}`
		if request.Stream {
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, "event: response.completed\ndata: {\"type\":\"response.completed\",\"sequence_number\":0,\"response\":"+reply+"}\n\n")
		} else {
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, reply)
		}
	}))
	defer srv.Close()
	plugin := &Plugin{Engine: engine(t)}
	client, err := bifrost.Init(context.Background(), schemas.BifrostConfig{
		Account: account{srv.URL}, Logger: bifrost.NewNoOpLogger(), LLMPlugins: []schemas.LLMPlugin{plugin.WithResponses()},
	})
	if err != nil {
		t.Fatal(err)
	}
	defer client.Shutdown()
	clean := `{"path":"README"}`
	for _, stream := range []bool{false, true} {
		for i, req := range []*schemas.BifrostResponsesRequest{
			history(clean, "public"),
			history(`{"path":"DEMO-\u003123456"}`, "public"),
			history(clean, strings.Repeat("x", 1<<20)+"DEMO-123456"),
			history("{", "public"),
			history(clean, `{"nested":{"DEMO-123456":1}}`),
		} {
			before, count := received.Load(), calls.Load()
			ctx, cancel := schemas.NewBifrostContextWithTimeout(context.Background(), 10*time.Second)
			var failure *schemas.BifrostError
			if stream {
				var chunks chan *schemas.BifrostStreamChunk
				chunks, failure = client.ResponsesStreamRequest(ctx, req)
				if failure == nil {
					if chunks == nil {
						t.Fatal("nil stream")
					}
					seen := false
					for chunk := range chunks {
						if chunk.BifrostError != nil {
							t.Fatal("stream error")
						}
						if chunk.BifrostResponsesStreamResponse != nil {
							seen = true
						}
					}
					if !seen {
						t.Fatal("no response event")
					}
				}
			} else {
				_, failure = client.ResponsesRequest(ctx, req)
			}
			cancel()
			if i == 0 {
				if failure != nil || calls.Load() != count+1 || received.Load() <= before {
					t.Fatalf("clean stream=%v failed: %+v", stream, failure)
				}
			} else if failure == nil || failure.StatusCode == nil || *failure.StatusCode != 403 || received.Load() != before || calls.Load() != count {
				t.Fatalf("case %d stream=%v did not block before provider", i, stream)
			}
		}
	}
}

func TestResponsesOptIn(t *testing.T) {
	plugin := &Plugin{Engine: engine(t)}
	ctx, cancel := schemas.NewBifrostContextWithCancel(context.Background())
	defer cancel()
	makeReq := func() *schemas.BifrostRequest {
		return &schemas.BifrostRequest{RequestType: schemas.ResponsesRequest, ResponsesRequest: history("{}", "ok")}
	}
	assertDenied := func(p schemas.LLMPlugin, req *schemas.BifrostRequest) {
		t.Helper()
		forwarded, short, err := p.PreLLMHook(ctx, req)
		if forwarded != nil || err != nil || short == nil || short.Error == nil || short.Error.AllowFallbacks == nil || *short.Error.AllowFallbacks {
			t.Fatal("expected denial without fallback")
		}
	}
	assertDenied(plugin, makeReq())
	both := plugin.WithResponses()
	chatReq := &schemas.BifrostRequest{RequestType: schemas.ChatCompletionRequest, ChatRequest: chat("public")}
	for _, req := range []*schemas.BifrostRequest{makeReq(), chatReq} {
		before, _ := json.Marshal(req)
		forwarded, short, err := both.PreLLMHook(ctx, req)
		after, _ := json.Marshal(req)
		if forwarded != req || short != nil || err != nil || string(before) != string(after) {
			t.Fatal("clean request changed")
		}
	}
	for _, alter := range []func(*schemas.BifrostResponsesRequest){
		func(r *schemas.BifrostResponsesRequest) { r.RawRequestBody = []byte("{}") },
		func(r *schemas.BifrostResponsesRequest) { r.Params.ExtraParams = map[string]any{"x": "ok"} },
		func(r *schemas.BifrostResponsesRequest) { r.Input[0].ProviderNativeParts = json.RawMessage("{}") },
		func(r *schemas.BifrostResponsesRequest) {
			r.Input[0].Content.ContentBlocks = []schemas.ResponsesMessageContentBlock{{}}
		},
		func(r *schemas.BifrostResponsesRequest) { r.Input[1].Arguments = nil },
		func(r *schemas.BifrostResponsesRequest) { s := "DEMO-123456"; r.Params.Instructions = &s },
		func(r *schemas.BifrostResponsesRequest) { r.Fallbacks[0].Model = "DEMO-123456" },
	} {
		req := makeReq()
		alter(req.ResponsesRequest)
		assertDenied(both, req)
	}
}

func TestResponsesFieldParity(t *testing.T) {
	e := sdktest.Engine(t, 1)
	ctx := context.Background()
	for _, text := range []string{"", "한글\n<&>", "DEMO-123456", `{"a":"DEMO-\u003123456"}`, `{"x":1,"\u0078":2}`} {
		r := history(`{"k":"value"}`, text)
		for i := 0; i < 3; i++ {
			switch i {
			case 1:
				kind := schemas.ResponsesMessageTypeMessage
				r.Input[0].Type = &kind
				for j := range r.Input {
					r.Input[j].ID = &text
					r.Input[j].Status = &text
				}
				n := 123
				r.Params.MaxOutputTokens = &n
				r.Params.Instructions = &text
				r.Fallbacks[0].KeyID = "local"
			case 2:
				r.Params = nil
				r.Fallbacks = nil
				r.Input = r.Input[:1]
			}
			var fields sdk.View
			if !supportedResponses(r) || !projectResponses(r, &fields) {
				t.Fatal("unexpected fallback")
			}
			sdktest.Match(t, r, &fields)
			if got, want := inspectResponses(ctx, e, r), sdk.Serialized(ctx, e, r); !errors.Is(got, want) {
				t.Fatalf("direct %v, serialized %v", got, want)
			}
		}
	}
	// An ambiguous upper bound must fall back to the exact serialized size.
	r := history("{}", strings.Repeat("x", 3<<20)+"DEMO-123456")
	if projectResponses(r, &sdk.View{}) || !errors.Is(inspectResponses(ctx, e, r), dlp.ErrBlocked) {
		t.Fatal("large result skipped inspection")
	}
	cancelled, cancel := context.WithCancel(ctx)
	cancel()
	if !errors.Is(inspectResponses(cancelled, e, history("{}", "ok")), context.Canceled) {
		t.Fatal("lost cancellation")
	}
}

func responseFixture(e *dlp.Engine, text string) sdktest.Paths {
	r := history(`{"path":"README"}`, text)
	ctx := context.Background()
	if !supportedResponses(r) || !projectResponses(r, &sdk.View{}) {
		panic("unexpected benchmark fallback")
	}
	return sdktest.Paths{
		Serialized: func() error {
			if !supportedResponses(r) {
				return dlp.ErrInvalid
			}
			return sdk.Serialized(ctx, e, r)
		},
		Direct: func() error { return inspectResponses(ctx, e, r) },
	}
}

func BenchmarkResponses(b *testing.B) { sdktest.Benchmark(b, responseFixture) }
func TestResponsesLoad(t *testing.T)  { sdktest.Load(t, responseFixture) }
