// Command extauthz serves an Envoy v3 authorization filter on loopback.
package main

import (
	"context"
	"flag"
	"log"
	"net"
	"os"
	"strconv"
	"strings"

	sr "github.com/anencore94/streamredact/bindings/go"
	auth "github.com/envoyproxy/go-control-plane/envoy/service/auth/v3"
	statuspb "google.golang.org/genproto/googleapis/rpc/status"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
)

type guard struct {
	auth.UnimplementedAuthorizationServer
	engine *sr.Engine
}

func (g *guard) Check(ctx context.Context, req *auth.CheckRequest) (*auth.CheckResponse, error) {
	h := req.GetAttributes().GetRequest().GetHttp()
	headers := h.GetHeaders()
	body := h.GetRawBody()
	deny := &auth.CheckResponse{Status: &statuspb.Status{Code: int32(codes.PermissionDenied)}}
	if h.GetMethod() != "POST" || h.GetPath() != "/v1/chat/completions" ||
		!strings.EqualFold(headers["content-type"], "application/json") ||
		headers["content-encoding"] != "" || len(body) == 0 || len(body) > 1<<20 ||
		h.GetBody() != "" || headers["content-length"] != strconv.Itoa(len(body)) {
		return deny, nil
	}
	if partial, ok := headers["x-envoy-auth-partial-body"]; ok && partial != "false" {
		return deny, nil
	}
	if g.engine == nil || g.engine.InspectJSON(ctx, body) != nil {
		return deny, nil
	}
	return &auth.CheckResponse{Status: &statuspb.Status{Code: int32(codes.OK)}}, nil
}

func main() {
	path := flag.String("policy", "", "trusted policy JSON")
	flag.Parse()
	data, err := os.ReadFile(*path)
	if err != nil {
		log.Fatal("cannot read policy")
	}
	engine, err := sr.NewNative(context.Background(), data, 4)
	if err != nil {
		log.Fatal("cannot initialize native policy")
	}
	defer engine.Close()
	socket, err := net.Listen("tcp", "127.0.0.1:19091")
	if err != nil {
		log.Fatal("cannot bind authorization listener")
	}
	server := grpc.NewServer(grpc.MaxRecvMsgSize(2<<20), grpc.MaxConcurrentStreams(64))
	auth.RegisterAuthorizationServer(server, &guard{engine: engine})
	if server.Serve(socket) != nil {
		log.Fatal("authorization server stopped")
	}
}
