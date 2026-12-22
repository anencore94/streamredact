// Package grpcdlp provides fail-closed gRPC client interceptors backed by the
// local StreamRedact Go SDK. It inspects unary requests before the invoker runs
// and checks each client-streaming SendMsg before that message is forwarded.
// It never logs message contents. See docs/grpc.md for limits and mapping rules.
package grpcdlp

import (
	"context"
	"errors"
	"reflect"
	"sync"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"
)

var (
	errExtract     = errors.New("extract failed")
	errBlocked     = status.Error(codes.PermissionDenied, "blocked by DLP policy")
	errUnavailable = status.Error(codes.Unavailable, "DLP scanner unavailable")
)

// Field is one logical text field. Each Field is inspected independently, so
// separate fields never form one match. Set JSON when Text is one complete JSON
// document whose decoded keys and escaped strings must be inspected.
type Field struct {
	Text string
	JSON bool
}

// ExtractFunc maps one message to every text field that must be inspected.
// Returning a partial mapping weakens the check. Errors and panics fail closed
// and their text is not copied into the gRPC status.
type ExtractFunc func(msg any) ([]Field, error)

// Guard inspects requests and replies on a gRPC ClientConn. Register its
// interceptors when constructing the connection. Engine is owned by the caller
// and must outlive the connection. If Extract is nil, protoFields reflects every
// populated protobuf string and bytes field; provide Extract to cover JSON
// decoding, bytes semantics or message shapes outside that mapping.
type Guard struct {
	Engine  *dlp.Engine
	Extract ExtractFunc
}

// UnaryClientInterceptor returns a grpc.UnaryClientInterceptor. A denied or
// uninspectable request returns before the invoker, adding zero server calls.
// A permitted request is invoked once. A denied reply is reset when it is a
// proto.Message, then PermissionDenied is returned.
func (g *Guard) UnaryClientInterceptor() grpc.UnaryClientInterceptor {
	return g.unary
}

// StreamClientInterceptor returns a grpc.StreamClientInterceptor. It wraps the
// client stream and checks each SendMsg before forwarding that message. A
// denied message is not sent and cancels the stream context. Earlier accepted
// messages were already delivered; whole-stream buffering is not performed.
// Successful receives are checked before returning to the application.
func (g *Guard) StreamClientInterceptor() grpc.StreamClientInterceptor {
	return g.stream
}

func (g *Guard) unary(ctx context.Context, method string, req, reply any, cc *grpc.ClientConn, invoker grpc.UnaryInvoker, opts ...grpc.CallOption) error {
	if err := g.check(ctx, req); err != nil {
		return err
	}
	if err := invoker(ctx, method, req, reply, cc, opts...); err != nil {
		return err
	}
	if err := g.check(ctx, reply); err != nil {
		clearReply(reply)
		return err
	}
	return nil
}

func (g *Guard) stream(ctx context.Context, desc *grpc.StreamDesc, cc *grpc.ClientConn, method string, streamer grpc.Streamer, opts ...grpc.CallOption) (grpc.ClientStream, error) {
	if g == nil || g.Engine == nil {
		return nil, errUnavailable
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if err := ctx.Err(); err != nil {
		return nil, contextError(err)
	}
	streamCtx, cancel := context.WithCancel(ctx)
	stream, err := streamer(streamCtx, desc, cc, method, opts...)
	if err != nil {
		cancel()
		return nil, err
	}
	return &guardedStream{ClientStream: stream, guard: g, cancel: cancel, inspection: streamCtx}, nil
}

type guardedStream struct {
	grpc.ClientStream
	guard      *Guard
	inspection context.Context
	cancel     context.CancelFunc
	mu         sync.Mutex
	denied     error
}

func (s *guardedStream) SendMsg(m any) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.denied != nil {
		return s.denied
	}
	ctx := s.inspection
	if err := s.guard.check(ctx, m); err != nil {
		s.denied = err
		s.cancel()
		return err
	}
	return s.ClientStream.SendMsg(m)
}

func (s *guardedStream) RecvMsg(m any) error {
	if err := s.ClientStream.RecvMsg(m); err != nil {
		s.cancel()
		clearReply(m)
		return err
	}
	if err := s.guard.check(s.inspection, m); err != nil {
		clearReply(m)
		s.cancel()
		return err
	}
	return nil
}

func (g *Guard) check(ctx context.Context, msg any) error {
	if g == nil || g.Engine == nil {
		return errUnavailable
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if err := ctx.Err(); err != nil {
		return contextError(err)
	}
	fields, err := extractFields(g.Extract, msg)
	if err != nil {
		return errUnavailable
	}
	if len(fields) > 65536 {
		return errUnavailable
	}
	remaining := dlp.MaxFieldBytes
	for _, field := range fields {
		remaining -= len(field.Text)
		if remaining < 0 {
			return errUnavailable
		}
		if field.JSON {
			if err := g.Engine.InspectJSON(ctx, []byte(field.Text)); err != nil {
				return scanError(ctx, err)
			}
			continue
		}
		hit, err := g.Engine.ScanChunks(ctx, []byte(field.Text))
		if err != nil {
			return scanError(ctx, err)
		}
		if hit != nil {
			return errBlocked
		}
	}
	return contextError(ctx.Err())
}

func extractFields(fn ExtractFunc, msg any) (fields []Field, err error) {
	defer func() {
		if recover() != nil {
			fields, err = nil, errExtract
		}
	}()
	if fn == nil {
		return protoFields(msg)
	}
	fields, err = fn(msg)
	if err != nil {
		return nil, errExtract
	}
	return fields, nil
}

func scanError(ctx context.Context, err error) error {
	if ctx != nil {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return contextError(ctxErr)
		}
	}
	if errors.Is(err, dlp.ErrBlocked) {
		return errBlocked
	}
	return errUnavailable
}

func contextError(err error) error {
	if err == nil {
		return nil
	}
	return status.FromContextError(err).Err()
}

func clearReply(reply any) {
	defer func() {
		_ = recover()
	}()
	if m, ok := reply.(proto.Message); ok && !isNil(m) {
		proto.Reset(m)
	}
}

func isNil(v any) bool {
	if v == nil {
		return true
	}
	rv := reflect.ValueOf(v)
	switch rv.Kind() {
	case reflect.Chan, reflect.Func, reflect.Interface, reflect.Map, reflect.Pointer, reflect.Slice:
		return rv.IsNil()
	}
	return false
}
