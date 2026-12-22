//go:build streamredact_native && cgo && (linux || darwin)

package main

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"strconv"
	"strings"
	"testing"
	"time"

	corev3 "github.com/envoyproxy/go-control-plane/envoy/config/core/v3"
	extprocpb "github.com/envoyproxy/go-control-plane/envoy/service/ext_proc/v3"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"

	sr "github.com/anencore94/streamredact/bindings/go"
)

func startTestProcessor(t *testing.T, opts Options) extprocpb.ExternalProcessorClient {
	t.Helper()
	engine, err := sr.NewNative(context.Background(), []byte(`{"dlp_patterns":["DEMO-[0-9]{6}\\b"]}`), 4)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = engine.Close() })
	processor, err := NewProcessor(engine, opts)
	if err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer(grpc.MaxRecvMsgSize(32<<20), grpc.MaxSendMsgSize(32<<20))
	extprocpb.RegisterExternalProcessorServer(server, processor)
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(server.Stop)
	conn, err := grpc.NewClient(listener.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return extprocpb.NewExternalProcessorClient(conn)
}

func runStream(t *testing.T, client extprocpb.ExternalProcessorClient, requests ...*extprocpb.ProcessingRequest) ([]*extprocpb.ProcessingResponse, error) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	stream, err := client.Process(ctx)
	if err != nil {
		return nil, err
	}
	for _, req := range requests {
		if err := stream.Send(req); err != nil {
			return nil, err
		}
	}
	if err := stream.CloseSend(); err != nil {
		return nil, err
	}
	var responses []*extprocpb.ProcessingResponse
	for {
		resp, err := stream.Recv()
		if err == io.EOF {
			return responses, nil
		}
		if err != nil {
			return responses, err
		}
		responses = append(responses, resp)
	}
}

func header(key, value string) *corev3.HeaderValue {
	return &corev3.HeaderValue{Key: key, Value: value}
}

func rawHeader(key, value string) *corev3.HeaderValue {
	return &corev3.HeaderValue{Key: key, RawValue: []byte(value)}
}

func requestHeadersReq(eos bool, headers ...*corev3.HeaderValue) *extprocpb.ProcessingRequest {
	return &extprocpb.ProcessingRequest{
		Request: &extprocpb.ProcessingRequest_RequestHeaders{
			RequestHeaders: &extprocpb.HttpHeaders{
				Headers:     &corev3.HeaderMap{Headers: headers},
				EndOfStream: eos,
			},
		},
	}
}

func requestBodyReq(body string, eos bool) *extprocpb.ProcessingRequest {
	return &extprocpb.ProcessingRequest{
		Request: &extprocpb.ProcessingRequest_RequestBody{
			RequestBody: &extprocpb.HttpBody{Body: []byte(body), EndOfStream: eos},
		},
	}
}

func responseHeadersReq(eos bool, headers ...*corev3.HeaderValue) *extprocpb.ProcessingRequest {
	return &extprocpb.ProcessingRequest{
		Request: &extprocpb.ProcessingRequest_ResponseHeaders{
			ResponseHeaders: &extprocpb.HttpHeaders{
				Headers:     &corev3.HeaderMap{Headers: headers},
				EndOfStream: eos,
			},
		},
	}
}

func responseBodyReq(body string, eos bool) *extprocpb.ProcessingRequest {
	return &extprocpb.ProcessingRequest{
		Request: &extprocpb.ProcessingRequest_ResponseBody{
			ResponseBody: &extprocpb.HttpBody{Body: []byte(body), EndOfStream: eos},
		},
	}
}

func requireImmediate(t *testing.T, resp *extprocpb.ProcessingResponse, code int) *extprocpb.ImmediateResponse {
	t.Helper()
	immediate := resp.GetImmediateResponse()
	if immediate == nil {
		t.Fatalf("expected immediate response %d, got %T", code, resp.GetResponse())
	}
	if got := int(immediate.GetStatus().GetCode()); got != code {
		t.Fatalf("immediate status = %d, want %d", got, code)
	}
	return immediate
}

func requireHeader(t *testing.T, mutation *extprocpb.HeaderMutation, key, value string) {
	t.Helper()
	if mutation == nil {
		t.Fatalf("missing header mutation for %s", key)
	}
	for _, option := range mutation.GetSetHeaders() {
		if option.GetHeader().GetKey() == key {
			if got := string(option.GetHeader().GetRawValue()); got != value {
				t.Fatalf("header %s = %q, want %q", key, got, value)
			}
			return
		}
	}
	t.Fatalf("header mutation does not set %s", key)
}

func TestRequestAllowAndResponseMasking(t *testing.T) {
	client := startTestProcessor(t, Options{MaxRequestBytes: 1 << 20, MaxResponseBytes: 1 << 20, MaskResponses: true})
	responseText := "ticket DEMO-123456 closed"
	maskedText := "ticket [REDACTED] closed"
	responses, err := runStream(t, client,
		requestHeadersReq(false,
			rawHeader(":method", "POST"),
			rawHeader(":path", "/v1/chat"),
			header("content-type", "text/plain; charset=utf-8"),
		),
		requestBodyReq("public request", true),
		responseHeadersReq(false,
			rawHeader(":status", "200"),
			header("content-type", "text/plain"),
			header("content-length", strconv.Itoa(len(responseText))),
		),
		responseBodyReq(responseText, true),
	)
	if err != nil {
		t.Fatal(err)
	}
	if len(responses) != 4 {
		t.Fatalf("got %d responses, want 4", len(responses))
	}
	reqHeaders := responses[0].GetRequestHeaders()
	if reqHeaders == nil || reqHeaders.GetResponse() == nil {
		t.Fatalf("missing request headers response: %T", responses[0].GetResponse())
	}
	requireHeader(t, reqHeaders.GetResponse().GetHeaderMutation(), "accept-encoding", "identity")
	reqBody := responses[1].GetRequestBody()
	if reqBody == nil || reqBody.GetResponse() == nil || reqBody.GetResponse().GetBodyMutation() != nil {
		t.Fatalf("unexpected request body response: %T", responses[1].GetResponse())
	}
	respHeaders := responses[2].GetResponseHeaders()
	if respHeaders == nil || respHeaders.GetResponse() == nil || respHeaders.GetResponse().GetHeaderMutation() != nil {
		t.Fatalf("unexpected response headers response: %T", responses[2].GetResponse())
	}
	respBody := responses[3].GetResponseBody()
	if respBody == nil || respBody.GetResponse() == nil || respBody.GetResponse().GetBodyMutation() == nil {
		t.Fatalf("missing masked response body: %T", responses[3].GetResponse())
	}
	if got := string(respBody.GetResponse().GetBodyMutation().GetBody()); got != maskedText {
		t.Fatalf("masked body = %q, want %q", got, maskedText)
	}
	requireHeader(t, respBody.GetResponse().GetHeaderMutation(), "content-length", strconv.Itoa(len(maskedText)))
}

func TestRequestBlockedOrRejected(t *testing.T) {
	client := startTestProcessor(t, Options{MaxRequestBytes: 64, MaxResponseBytes: 64, MaskResponses: true})
	cases := []struct {
		name       string
		headers    []*corev3.HeaderValue
		body       string
		wantStatus int
		wantHeader bool
	}{
		{
			name:       "plain split body",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "text/plain")},
			body:       "split DEMO-123456 tail",
			wantStatus: 403,
		},
		{
			name:       "escaped json",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "application/json")},
			body:       `{"ticket":"DEMO\u002d123456"}`,
			wantStatus: 403,
		},
		{
			name:       "malformed json",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "application/json")},
			body:       `{"ticket":`,
			wantStatus: 400,
		},
		{
			name:       "streamed body",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "text/plain")},
			body:       "public",
			wantStatus: 400,
		},
		{
			name:       "oversized actual body",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "text/plain")},
			body:       strings.Repeat("a", 65),
			wantStatus: 413,
		},
		{
			name:       "unsupported content encoding",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "text/plain"), header("content-encoding", "gzip")},
			wantStatus: 415,
			wantHeader: true,
		},
		{
			name:       "declared oversized",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "text/plain"), header("content-length", "65")},
			wantStatus: 413,
			wantHeader: true,
		},
		{
			name:       "unsupported charset",
			headers:    []*corev3.HeaderValue{rawHeader(":method", "POST"), header("content-type", "application/json; charset=latin1")},
			wantStatus: 415,
			wantHeader: true,
		},
		{
			name:       "conflicting header encodings",
			headers:    []*corev3.HeaderValue{{Key: "content-type", Value: "text/plain", RawValue: []byte("text/plain")}},
			wantStatus: 400,
			wantHeader: true,
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			requests := []*extprocpb.ProcessingRequest{requestHeadersReq(false, tc.headers...)}
			if !tc.wantHeader {
				requests = append(requests, requestBodyReq(tc.body, tc.name != "streamed body"))
			}
			responses, err := runStream(t, client, requests...)
			if err != nil {
				t.Fatal(err)
			}
			wantCount := 2
			if tc.wantHeader {
				wantCount = 1
			}
			if len(responses) != wantCount {
				t.Fatalf("got %d responses, want %d", len(responses), wantCount)
			}
			immediate := requireImmediate(t, responses[len(responses)-1], tc.wantStatus)
			if strings.Contains(string(immediate.GetBody()), "DEMO-123456") {
				t.Fatal("immediate response leaked request data")
			}
		})
	}
}

func TestResponseMaskingAndSafeRejections(t *testing.T) {
	client := startTestProcessor(t, Options{MaxRequestBytes: 1 << 20, MaxResponseBytes: 256, MaskResponses: true})

	t.Run("clean json passes unchanged", func(t *testing.T) {
		doc := `{"answer":"public","count":1}`
		responses, err := runStream(t, client,
			responseHeadersReq(false, rawHeader(":status", "200"), header("content-type", "application/json"), header("content-length", strconv.Itoa(len(doc)))),
			responseBodyReq(doc, true),
		)
		if err != nil {
			t.Fatal(err)
		}
		if len(responses) != 2 {
			t.Fatalf("got %d responses, want 2", len(responses))
		}
		common := responses[1].GetResponseBody().GetResponse()
		if common == nil || common.GetBodyMutation() != nil {
			t.Fatal("clean JSON response was modified")
		}
	})

	t.Run("blocked json is masked with residual scan", func(t *testing.T) {
		doc := `{"answer":"DEMO-123456","nested":{"count":1}}`
		responses, err := runStream(t, client,
			responseHeadersReq(false, rawHeader(":status", "200"), header("content-type", "application/json"), header("content-length", strconv.Itoa(len(doc)))),
			responseBodyReq(doc, true),
		)
		if err != nil {
			t.Fatal(err)
		}
		if len(responses) != 2 {
			t.Fatalf("got %d responses, want 2", len(responses))
		}
		common := responses[1].GetResponseBody().GetResponse()
		if common == nil || common.GetBodyMutation() == nil {
			t.Fatal("masked JSON response missing body mutation")
		}
		masked := common.GetBodyMutation().GetBody()
		var decoded map[string]any
		if err := json.Unmarshal(masked, &decoded); err != nil {
			t.Fatalf("masked response is invalid JSON: %v", err)
		}
		if decoded["answer"] != "[REDACTED]" {
			t.Fatalf("masked answer = %#v", decoded["answer"])
		}
		requireHeader(t, common.GetHeaderMutation(), "content-length", strconv.Itoa(len(masked)))
	})

	t.Run("blocked json key is withheld", func(t *testing.T) {
		doc := `{"DEMO-123456":"public"}`
		responses, err := runStream(t, client,
			responseHeadersReq(false, rawHeader(":status", "200"), header("content-type", "application/json")),
			responseBodyReq(doc, true),
		)
		if err != nil {
			t.Fatal(err)
		}
		if len(responses) != 2 {
			t.Fatalf("got %d responses, want 2", len(responses))
		}
		body := responses[1].GetResponseBody().GetResponse().GetBodyMutation().GetBody()
		if strings.Contains(string(body), "DEMO-123456") || string(body) != blockedJSONBody {
			t.Fatalf("blocked JSON key response = %q", body)
		}
	})

	t.Run("compressed response is blocked", func(t *testing.T) {
		secret := "DEMO-123456 compressed"
		responses, err := runStream(t, client,
			responseHeadersReq(false,
				rawHeader(":status", "200"),
				header("content-type", "text/plain"),
				header("content-encoding", "gzip"),
			),
			responseBodyReq(secret, true),
		)
		if err != nil {
			t.Fatal(err)
		}
		if len(responses) != 2 {
			t.Fatalf("got %d responses, want 2", len(responses))
		}
		headers := responses[0].GetResponseHeaders().GetResponse()
		requireHeader(t, headers.GetHeaderMutation(), ":status", "502")
		requireHeader(t, headers.GetHeaderMutation(), "content-type", "text/plain; charset=utf-8")
		common := responses[1].GetResponseBody().GetResponse()
		if common == nil || common.GetBodyMutation() == nil {
			t.Fatal("missing blocked body mutation")
		}
		body := common.GetBodyMutation().GetBody()
		if strings.Contains(string(body), "DEMO-123456") || string(body) != blockedHeadersBody {
			t.Fatalf("blocked response body = %q", body)
		}
		requireHeader(t, common.GetHeaderMutation(), "content-length", strconv.Itoa(len(blockedHeadersBody)))
	})

	t.Run("streaming media type is blocked", func(t *testing.T) {
		responses, err := runStream(t, client,
			responseHeadersReq(false,
				rawHeader(":status", "200"),
				header("content-type", "text/event-stream"),
			),
		)
		if err != nil {
			t.Fatal(err)
		}
		if len(responses) != 1 {
			t.Fatalf("got %d responses, want 1", len(responses))
		}
		headers := responses[0].GetResponseHeaders().GetResponse()
		requireHeader(t, headers.GetHeaderMutation(), ":status", "502")
	})

	t.Run("declared oversized response is blocked", func(t *testing.T) {
		responses, err := runStream(t, client,
			responseHeadersReq(false,
				rawHeader(":status", "200"),
				header("content-type", "text/plain"),
				header("content-length", "257"),
			),
		)
		if err != nil {
			t.Fatal(err)
		}
		if len(responses) != 1 {
			t.Fatalf("got %d responses, want 1", len(responses))
		}
		headers := responses[0].GetResponseHeaders().GetResponse()
		requireHeader(t, headers.GetHeaderMutation(), ":status", "502")
	})

	t.Run("invalid UTF-8 text is withheld", func(t *testing.T) {
		body := "DEMO-123456\xff"
		responses, err := runStream(t, client,
			responseHeadersReq(false, rawHeader(":status", "200"), header("content-type", "text/plain")),
			responseBodyReq(body, true),
		)
		if err != nil {
			t.Fatal(err)
		}
		common := responses[1].GetResponseBody().GetResponse()
		if common == nil || common.GetBodyMutation() == nil {
			t.Fatal("invalid UTF-8 response was not replaced")
		}
		got := common.GetBodyMutation().GetBody()
		if strings.Contains(string(got), "DEMO-123456") || string(got) != blockedPlainBody {
			t.Fatalf("invalid UTF-8 response body = %q", got)
		}
	})
}

func TestResponseMaskingDisabledBlocksMatches(t *testing.T) {
	client := startTestProcessor(t, Options{MaxRequestBytes: 1 << 20, MaxResponseBytes: 1 << 20, MaskResponses: false})
	body := "ticket DEMO-123456 closed"
	responses, err := runStream(t, client,
		responseHeadersReq(false, rawHeader(":status", "200"), header("content-type", "text/plain")),
		responseBodyReq(body, true),
	)
	if err != nil {
		t.Fatal(err)
	}
	if len(responses) != 2 {
		t.Fatalf("got %d responses, want 2", len(responses))
	}
	common := responses[1].GetResponseBody().GetResponse()
	if common == nil || common.GetBodyMutation() == nil {
		t.Fatal("match was not withheld when masking is disabled")
	}
	got := string(common.GetBodyMutation().GetBody())
	if got != blockedPlainBody || strings.Contains(got, "DEMO-123456") {
		t.Fatalf("blocked body = %q", got)
	}
}

func TestNoBodyFlow(t *testing.T) {
	client := startTestProcessor(t, Options{MaxRequestBytes: 1 << 20, MaxResponseBytes: 1 << 20, MaskResponses: true})
	responses, err := runStream(t, client,
		requestHeadersReq(true, rawHeader(":method", "GET"), rawHeader(":path", "/health")),
		responseHeadersReq(true, rawHeader(":status", "204")),
	)
	if err != nil {
		t.Fatal(err)
	}
	if len(responses) != 2 {
		t.Fatalf("got %d responses, want 2", len(responses))
	}
	if responses[0].GetRequestHeaders() == nil {
		t.Fatalf("missing request headers response: %T", responses[0].GetResponse())
	}
	if responses[1].GetResponseHeaders() == nil {
		t.Fatalf("missing response headers response: %T", responses[1].GetResponse())
	}
}

func TestPartialTransferRejected(t *testing.T) {
	c := startTestProcessor(t, Options{MaskResponses: true})
	for _, h := range []*corev3.HeaderValue{header("range", "bytes=0-3"), header("trailer", "x-extra")} {
		responses, err := runStream(t, c, requestHeadersReq(false, rawHeader(":method", "POST"), header("content-type", "text/plain"), h))
		if err != nil || len(responses) != 1 || responses[0].GetImmediateResponse().GetStatus().GetCode() != 400 {
			t.Fatal("partial request accepted", err)
		}
	}
	responses, err := runStream(t, c, responseHeadersReq(false, rawHeader(":status", "206"), header("content-type", "text/plain"), header("content-range", "bytes 0-3/20")), responseBodyReq("DEMO", true))
	if err != nil || len(responses) != 2 {
		t.Fatal("missing response", err)
	}
	mutation := responses[0].GetResponseHeaders().GetResponse().GetHeaderMutation()
	requireHeader(t, mutation, ":status", "502")
	if !strings.Contains(strings.Join(mutation.GetRemoveHeaders(), ","), "content-range") || string(responses[1].GetResponseBody().GetResponse().GetBodyMutation().GetBody()) != blockedHeadersBody {
		t.Fatal("partial representation released")
	}
}
