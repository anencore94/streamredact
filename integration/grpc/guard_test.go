package grpcdlp

import (
	"context"
	"errors"
	"io"
	"net"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
	"google.golang.org/protobuf/types/known/structpb"
	"google.golang.org/protobuf/types/known/wrapperspb"
)

const testPolicy = `{"dlp_patterns":["DEMO-[0-9]{6}"]}`

type echoServer struct {
	unaryCalls     atomic.Int64
	structCalls    atomic.Int64
	streamCalls    atomic.Int64
	streamMessages atomic.Int64
	streamDone     chan struct{}
	mu             sync.Mutex
	received       []string
}

func unaryEchoHandler(srv any, _ context.Context, dec func(any) error, _ grpc.UnaryServerInterceptor) (any, error) {
	s := srv.(*echoServer)
	s.unaryCalls.Add(1)
	in := new(wrapperspb.StringValue)
	if err := dec(in); err != nil {
		return nil, err
	}
	if in.Value == "leak" {
		return text("DEMO-123456"), nil
	}
	return text(in.Value), nil
}

func unaryStructHandler(srv any, _ context.Context, dec func(any) error, _ grpc.UnaryServerInterceptor) (any, error) {
	s := srv.(*echoServer)
	s.structCalls.Add(1)
	in := new(structpb.Struct)
	if err := dec(in); err != nil {
		return nil, err
	}
	return in, nil
}

func bidiEchoHandler(srv any, stream grpc.ServerStream) error {
	s := srv.(*echoServer)
	s.streamCalls.Add(1)
	defer func() { s.streamDone <- struct{}{} }()
	for {
		in := new(wrapperspb.StringValue)
		if err := stream.RecvMsg(in); err != nil {
			return nil
		}
		s.streamMessages.Add(1)
		s.mu.Lock()
		s.received = append(s.received, in.Value)
		s.mu.Unlock()
		if in.Value == "leak" {
			in.Value = "DEMO-123456"
		}
		if err := stream.SendMsg(text(in.Value)); err != nil {
			return nil
		}
	}
}

var echoServiceDesc = grpc.ServiceDesc{
	ServiceName: "dlp.test.Echo",
	HandlerType: (*interface{})(nil),
	Methods: []grpc.MethodDesc{
		{MethodName: "Echo", Handler: unaryEchoHandler},
		{MethodName: "EchoStruct", Handler: unaryStructHandler},
	},
	Streams: []grpc.StreamDesc{
		{StreamName: "Chat", Handler: bidiEchoHandler, ServerStreams: true, ClientStreams: true},
	},
	Metadata: "test.proto",
}

func text(s string) *wrapperspb.StringValue {
	return &wrapperspb.StringValue{Value: s}
}

func testEngine(t *testing.T) *dlp.Engine {
	t.Helper()
	ctx := context.Background()
	switch os.Getenv("STREAMREDACT_TEST_BACKEND") {
	case "native":
		e, err := dlp.NewNative(ctx, []byte(testPolicy), 1)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = e.Close() })
		return e
	case "", "wasm":
		path := os.Getenv("STREAMREDACT_WASM")
		if path == "" {
			path = "../../bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm"
		}
		wasm, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		e, err := dlp.New(ctx, wasm, []byte(testPolicy), 1)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = e.Close() })
		return e
	default:
		t.Fatalf("unknown STREAMREDACT_TEST_BACKEND %q", os.Getenv("STREAMREDACT_TEST_BACKEND"))
		return nil
	}
}

func newTestConn(t *testing.T, guard *Guard) (*grpc.ClientConn, *echoServer) {
	t.Helper()
	srv := &echoServer{streamDone: make(chan struct{}, 16)}
	lis := bufconn.Listen(1 << 20)
	server := grpc.NewServer()
	server.RegisterService(&echoServiceDesc, srv)
	go func() { _ = server.Serve(lis) }()
	t.Cleanup(func() {
		server.Stop()
		_ = lis.Close()
	})
	opts := []grpc.DialOption{
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) {
			return lis.DialContext(ctx)
		}),
		grpc.WithTransportCredentials(insecure.NewCredentials()),
	}
	if guard != nil {
		opts = append(opts,
			grpc.WithUnaryInterceptor(guard.UnaryClientInterceptor()),
			grpc.WithStreamInterceptor(guard.StreamClientInterceptor()),
		)
	}
	conn, err := grpc.NewClient("passthrough:///bufnet", opts...)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return conn, srv
}

func testContext(t *testing.T) context.Context {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	t.Cleanup(cancel)
	return ctx
}

func wantCode(t *testing.T, err error, want codes.Code) {
	t.Helper()
	if got := status.Code(err); got != want {
		t.Fatalf("status code = %v, want %v (err %v)", got, want, err)
	}
}

func openChat(ctx context.Context, conn *grpc.ClientConn) (grpc.ClientStream, error) {
	return conn.NewStream(ctx, &grpc.StreamDesc{ServerStreams: true, ClientStreams: true}, "/dlp.test.Echo/Chat")
}

func TestUnaryDenyAddsZeroServerCalls(t *testing.T) {
	engine := testEngine(t)
	conn, srv := newTestConn(t, &Guard{Engine: engine})
	ctx := testContext(t)

	reply := new(wrapperspb.StringValue)
	err := conn.Invoke(ctx, "/dlp.test.Echo/Echo", text("ticket DEMO-123456"), reply)
	wantCode(t, err, codes.PermissionDenied)
	if srv.unaryCalls.Load() != 0 {
		t.Fatalf("server calls = %d, want 0", srv.unaryCalls.Load())
	}
	if reply.Value != "" {
		t.Fatal("denied reply was filled")
	}
	if strings.Contains(status.Convert(err).Message(), "DEMO") {
		t.Fatal("status message leaked content")
	}

	reply = new(wrapperspb.StringValue)
	if err := conn.Invoke(ctx, "/dlp.test.Echo/Echo", text("ticket public"), reply); err != nil {
		t.Fatal(err)
	}
	if reply.Value != "ticket public" {
		t.Fatalf("reply = %q, want clean control", reply.Value)
	}
	if srv.unaryCalls.Load() != 1 {
		t.Fatalf("server calls = %d, want 1", srv.unaryCalls.Load())
	}
}

func TestUnaryResponseDeniedAndReset(t *testing.T) {
	engine := testEngine(t)
	conn, srv := newTestConn(t, &Guard{Engine: engine})
	ctx := testContext(t)
	reply := new(wrapperspb.StringValue)
	err := conn.Invoke(ctx, "/dlp.test.Echo/Echo", text("leak"), reply)
	wantCode(t, err, codes.PermissionDenied)
	if srv.unaryCalls.Load() != 1 {
		t.Fatalf("server calls = %d, want 1", srv.unaryCalls.Load())
	}
	if reply.Value != "" {
		t.Fatal("denied protobuf reply was not reset")
	}
	if strings.Contains(status.Convert(err).Message(), "DEMO") {
		t.Fatal("status message leaked content")
	}
}

func TestUnaryFailClosed(t *testing.T) {
	engine := testEngine(t)
	cases := []struct {
		name  string
		guard *Guard
	}{
		{name: "nil engine", guard: &Guard{}},
		{name: "extract error", guard: &Guard{Engine: engine, Extract: func(any) ([]Field, error) {
			return nil, errors.New("bad field DEMO-123456")
		}}},
		{name: "extract panic", guard: &Guard{Engine: engine, Extract: func(any) ([]Field, error) {
			panic("bad field DEMO-123456")
		}}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			conn, srv := newTestConn(t, tc.guard)
			ctx := testContext(t)
			reply := new(wrapperspb.StringValue)
			err := conn.Invoke(ctx, "/dlp.test.Echo/Echo", text("public"), reply)
			wantCode(t, err, codes.Unavailable)
			if srv.unaryCalls.Load() != 0 {
				t.Fatalf("server calls = %d, want 0", srv.unaryCalls.Load())
			}
			if strings.Contains(status.Convert(err).Message(), "DEMO") {
				t.Fatal("status message leaked content")
			}
		})
	}

	var nilGuard *Guard
	if err := nilGuard.check(context.Background(), text("public")); status.Code(err) != codes.Unavailable {
		t.Fatalf("nil guard code = %v, want Unavailable", status.Code(err))
	}
	if err := (&Guard{Engine: engine}).check(context.Background(), "not a protobuf message"); status.Code(err) != codes.Unavailable {
		t.Fatalf("non-protobuf reflection code = %v, want Unavailable", status.Code(err))
	}
}

func TestExplicitMappingAndJSON(t *testing.T) {
	engine := testEngine(t)
	extract := func(asJSON bool) ExtractFunc {
		return func(msg any) ([]Field, error) {
			v, ok := msg.(*wrapperspb.StringValue)
			if !ok {
				return nil, errors.New("unexpected message")
			}
			return []Field{{Text: v.Value, JSON: asJSON}}, nil
		}
	}

	jsonConn, jsonSrv := newTestConn(t, &Guard{Engine: engine, Extract: extract(true)})
	ctx := testContext(t)
	escaped := `{"token":"DEMO-\u0031\u0032\u0033\u0034\u0035\u0036"}`
	reply := new(wrapperspb.StringValue)
	err := jsonConn.Invoke(ctx, "/dlp.test.Echo/Echo", text(escaped), reply)
	wantCode(t, err, codes.PermissionDenied)
	if jsonSrv.unaryCalls.Load() != 0 {
		t.Fatalf("server calls = %d, want 0", jsonSrv.unaryCalls.Load())
	}

	reply = new(wrapperspb.StringValue)
	if err := jsonConn.Invoke(ctx, "/dlp.test.Echo/Echo", text(`{"token":"public"}`), reply); err != nil {
		t.Fatal(err)
	}
	if reply.Value != `{"token":"public"}` {
		t.Fatalf("reply = %q, want clean JSON", reply.Value)
	}
	if jsonSrv.unaryCalls.Load() != 1 {
		t.Fatalf("server calls = %d, want 1", jsonSrv.unaryCalls.Load())
	}

	textConn, textSrv := newTestConn(t, &Guard{Engine: engine, Extract: extract(false)})
	reply = new(wrapperspb.StringValue)
	if err := textConn.Invoke(ctx, "/dlp.test.Echo/Echo", text(escaped), reply); err != nil {
		t.Fatalf("raw text mapping returned %v", err)
	}
	if textSrv.unaryCalls.Load() != 1 {
		t.Fatalf("server calls = %d, want 1", textSrv.unaryCalls.Load())
	}
}

func TestReflectionCoversNestedStringsAndKeys(t *testing.T) {
	engine := testEngine(t)
	cases := []struct {
		name string
		req  *structpb.Struct
	}{
		{
			name: "nested list string",
			req: &structpb.Struct{Fields: map[string]*structpb.Value{
				"outer": structpb.NewStructValue(&structpb.Struct{Fields: map[string]*structpb.Value{
					"items": structpb.NewListValue(&structpb.ListValue{Values: []*structpb.Value{
						structpb.NewStringValue("public"),
						structpb.NewStringValue("DEMO-123456"),
					}}),
				}}),
			}},
		},
		{
			name: "map key",
			req: &structpb.Struct{Fields: map[string]*structpb.Value{
				"DEMO-654321": structpb.NewStringValue("public"),
			}},
		},
		{
			name: "map value",
			req: &structpb.Struct{Fields: map[string]*structpb.Value{
				"note": structpb.NewStringValue("DEMO-111111"),
			}},
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			conn, srv := newTestConn(t, &Guard{Engine: engine})
			ctx := testContext(t)
			reply := new(structpb.Struct)
			err := conn.Invoke(ctx, "/dlp.test.Echo/EchoStruct", tc.req, reply)
			wantCode(t, err, codes.PermissionDenied)
			if srv.structCalls.Load() != 0 {
				t.Fatalf("server calls = %d, want 0", srv.structCalls.Load())
			}
		})
	}

	conn, srv := newTestConn(t, &Guard{Engine: engine})
	ctx := testContext(t)
	clean := &structpb.Struct{Fields: map[string]*structpb.Value{
		"note": structpb.NewStringValue("public"),
	}}
	reply := new(structpb.Struct)
	if err := conn.Invoke(ctx, "/dlp.test.Echo/EchoStruct", clean, reply); err != nil {
		t.Fatal(err)
	}
	if srv.structCalls.Load() != 1 {
		t.Fatalf("server calls = %d, want 1", srv.structCalls.Load())
	}
	if got := reply.Fields["note"].GetStringValue(); got != "public" {
		t.Fatalf("reply note = %q, want public", got)
	}
}

func TestStreamSendDenyStopsMessage(t *testing.T) {
	engine := testEngine(t)
	conn, srv := newTestConn(t, &Guard{Engine: engine})
	ctx := testContext(t)
	stream, err := openChat(ctx, conn)
	if err != nil {
		t.Fatal(err)
	}
	if err := stream.SendMsg(text("hello")); err != nil {
		t.Fatal(err)
	}
	reply := new(wrapperspb.StringValue)
	if err := stream.RecvMsg(reply); err != nil {
		t.Fatal(err)
	}
	if reply.Value != "hello" {
		t.Fatalf("reply = %q, want hello", reply.Value)
	}

	err = stream.SendMsg(text("secret DEMO-123456"))
	wantCode(t, err, codes.PermissionDenied)
	if strings.Contains(status.Convert(err).Message(), "DEMO") {
		t.Fatal("status message leaked content")
	}
	if err := stream.SendMsg(text("later")); status.Code(err) != codes.PermissionDenied {
		t.Fatalf("post-denial SendMsg code = %v, want PermissionDenied", status.Code(err))
	}
	select {
	case <-srv.streamDone:
	case <-ctx.Done():
		t.Fatal("server stream did not end")
	}
	srv.mu.Lock()
	received := append([]string(nil), srv.received...)
	srv.mu.Unlock()
	if len(received) != 1 || received[0] != "hello" {
		t.Fatalf("server received %d messages, want only hello", len(received))
	}
	if srv.streamMessages.Load() != 1 {
		t.Fatalf("server messages = %d, want 1", srv.streamMessages.Load())
	}
}

func TestStreamChecksEachMessageIndependently(t *testing.T) {
	engine := testEngine(t)
	conn, srv := newTestConn(t, &Guard{Engine: engine})
	ctx := testContext(t)
	stream, err := openChat(ctx, conn)
	if err != nil {
		t.Fatal(err)
	}
	for _, part := range []string{"DEMO-", "123456"} {
		if err := stream.SendMsg(text(part)); err != nil {
			t.Fatal(err)
		}
		reply := new(wrapperspb.StringValue)
		if err := stream.RecvMsg(reply); err != nil {
			t.Fatal(err)
		}
		if reply.Value != part {
			t.Fatalf("reply = %q, want %q", reply.Value, part)
		}
	}
	if err := stream.CloseSend(); err != nil {
		t.Fatal(err)
	}
	for {
		reply := new(wrapperspb.StringValue)
		err := stream.RecvMsg(reply)
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
	}
	select {
	case <-srv.streamDone:
	case <-ctx.Done():
		t.Fatal("server stream did not end")
	}
	srv.mu.Lock()
	received := append([]string(nil), srv.received...)
	srv.mu.Unlock()
	if len(received) != 2 {
		t.Fatalf("server received %d messages, want 2", len(received))
	}
	if srv.streamMessages.Load() != 2 {
		t.Fatalf("server messages = %d, want 2", srv.streamMessages.Load())
	}
}

func TestStreamMisconfiguredGuardFailsBeforeServer(t *testing.T) {
	conn, srv := newTestConn(t, &Guard{})
	ctx := testContext(t)
	if _, err := openChat(ctx, conn); status.Code(err) != codes.Unavailable {
		t.Fatalf("NewStream code = %v, want Unavailable", status.Code(err))
	}
	if srv.streamCalls.Load() != 0 {
		t.Fatalf("server stream calls = %d, want 0", srv.streamCalls.Load())
	}
}

func TestStreamReplyDeniedAndReset(t *testing.T) {
	conn, _ := newTestConn(t, &Guard{Engine: testEngine(t)})
	stream, err := openChat(testContext(t), conn)
	if err != nil {
		t.Fatal(err)
	}
	if err = stream.SendMsg(text("leak")); err != nil {
		t.Fatal(err)
	}
	reply := text("previous")
	if err = stream.RecvMsg(reply); status.Code(err) != codes.PermissionDenied || reply.Value != "" {
		t.Fatal("reply not withheld", err)
	}
}

func TestUnknownFieldsFailClosed(t *testing.T) {
	msg := text("ok")
	msg.ProtoReflect().SetUnknown([]byte{0x10, 1})
	if _, err := protoFields(msg); err == nil {
		t.Fatal("accepted unknown fields")
	}
}

func TestRepeatedMessageDepth(t *testing.T) {
	v := structpb.NewStringValue("DEMO-123456")
	for range 32 {
		v = structpb.NewListValue(&structpb.ListValue{Values: []*structpb.Value{v}})
	}
	fields, err := protoFields(v)
	if err != nil || len(fields) != 1 || fields[0].Text != "DEMO-123456" {
		t.Fatal("depth 64 rejected", err)
	}
	if _, err := protoFields(&structpb.ListValue{Values: []*structpb.Value{v}}); err == nil {
		t.Fatal("depth 65 accepted")
	}
}
