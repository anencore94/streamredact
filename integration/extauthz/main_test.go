package main

import (
	"context"
	"strconv"
	"testing"

	sr "github.com/anencore94/streamredact/bindings/go"
	auth "github.com/envoyproxy/go-control-plane/envoy/service/auth/v3"
	"google.golang.org/grpc/codes"
)

func TestAuthorization(t *testing.T) {
	ctx := context.Background()
	engine, err := sr.NewNative(ctx, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer engine.Close()
	g := guard{engine: engine}
	for _, tc := range []struct {
		body, encoding, partial string
		allow                   bool
	}{
		{`{"v":"public"}`, "", "false", true},
		{`{"v":"public"}`, "", "true", false},
		{`{"v":"public"}`, "gzip", "", false},
		{`{"v":"DEMO-12345\u0036"}`, "", "", false},
		{`{"v":"ok","v":"ok"}`, "", "", false},
		{`{"v":"ok"}-`, "", "", false},
	} {
		h := &auth.AttributeContext_HttpRequest{Method: "POST", Path: "/v1/chat/completions", RawBody: []byte(tc.body), Headers: map[string]string{
			"content-type": "application/json", "content-length": strconv.Itoa(len(tc.body)), "content-encoding": tc.encoding}}
		if tc.partial != "" {
			h.Headers["x-envoy-auth-partial-body"] = tc.partial
		}
		req := &auth.CheckRequest{Attributes: &auth.AttributeContext{Request: &auth.AttributeContext_Request{Http: h}}}
		result, err := g.Check(ctx, req)
		if err != nil || result.GetStatus() == nil || (result.Status.Code == int32(codes.OK)) != tc.allow {
			t.Fatal(tc, err, result)
		}
		h.Headers["content-length"] = "0"
		result, _ = g.Check(ctx, req)
		if result.Status.Code == 0 {
			t.Fatal("allowed incomplete body")
		}
	}
}
