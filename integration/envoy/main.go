package main

import (
	"context"
	"errors"
	"flag"
	"log"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"

	extprocpb "github.com/envoyproxy/go-control-plane/envoy/service/ext_proc/v3"
	"google.golang.org/grpc"

	sr "github.com/anencore94/streamredact/bindings/go"
)

const maxPolicyBytes = 65536

func main() {
	listen := flag.String("listen", "127.0.0.1:50051", "loopback or cluster address for the ext_proc gRPC server")
	policyPath := flag.String("policy", "policy.json", "path to the trusted StreamRedact JSON policy")
	workers := flag.Int("workers", 4, "native StreamRedact workers (1-32)")
	maxRequest := flag.Int("max-request-bytes", DefaultMaxBodyBytes, "maximum buffered request body bytes")
	maxResponse := flag.Int("max-response-bytes", DefaultMaxBodyBytes, "maximum buffered response body bytes")
	maskResponses := flag.Bool("mask-responses", true, "mask safe text/plain and JSON response matches; false withholds them")
	flag.Parse()

	policy, err := os.ReadFile(*policyPath)
	if err != nil {
		log.Fatal("unable to read policy")
	}
	if len(policy) == 0 || len(policy) > maxPolicyBytes {
		log.Fatalf("policy must be between 1 and %d bytes", maxPolicyBytes)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	engine, err := sr.NewNative(ctx, policy, *workers)
	if err != nil {
		log.Fatalf("initialize native StreamRedact engine (run ./scripts/build-go-native.sh and build with -tags streamredact_native)")
	}
	defer engine.Close()

	processor, err := NewProcessor(engine, Options{
		MaxRequestBytes:  *maxRequest,
		MaxResponseBytes: *maxResponse,
		MaskResponses:    *maskResponses,
	})
	if err != nil {
		log.Fatal(err)
	}

	listener, err := net.Listen("tcp", *listen)
	if err != nil {
		log.Fatalf("listen: %v", err)
	}
	messageLimit := max(*maxRequest, *maxResponse) + (1 << 20)
	if messageLimit < 4<<20 {
		messageLimit = 4 << 20
	}
	server := grpc.NewServer(
		grpc.MaxRecvMsgSize(messageLimit),
		grpc.MaxSendMsgSize(messageLimit),
	)
	extprocpb.RegisterExternalProcessorServer(server, processor)

	log.Printf("streamredact ext_proc listening on %s", listener.Addr())
	serveErr := make(chan error, 1)
	go func() { serveErr <- server.Serve(listener) }()

	select {
	case <-ctx.Done():
		done := make(chan struct{})
		go func() {
			server.GracefulStop()
			close(done)
		}()
		select {
		case <-done:
		case <-time.After(5 * time.Second):
			server.Stop()
		}
	case err := <-serveErr:
		if err != nil && !errors.Is(err, grpc.ErrServerStopped) {
			log.Fatalf("serve: %v", err)
		}
	}
}
