// Package main implements an Envoy ext_proc service backed by the native
// StreamRedact Go engine.
package main

import (
	"context"
	"errors"
	"io"
	"mime"
	"strconv"
	"strings"
	"unicode/utf8"

	corev3 "github.com/envoyproxy/go-control-plane/envoy/config/core/v3"
	extprocpb "github.com/envoyproxy/go-control-plane/envoy/service/ext_proc/v3"
	typev3 "github.com/envoyproxy/go-control-plane/envoy/type/v3"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	sr "github.com/anencore94/streamredact/bindings/go"
)

// DefaultMaxBodyBytes bounds both request and response bodies. It remains
// below StreamRedact's 16 MiB single-field limit.
const DefaultMaxBodyBytes = 4 * 1024 * 1024

// Options controls one Processor. MaxRequestBytes and MaxResponseBytes must be
// positive and no larger than streamredact.MaxFieldBytes.
type Options struct {
	MaxRequestBytes  int
	MaxResponseBytes int
	MaskResponses    bool
}

// Processor implements envoy.service.ext_proc.v3.ExternalProcessor.
//
// Envoy must be configured with buffered request and response body modes and
// failure_mode_allow=false. Request bodies are inspected completely before the
// body is allowed onward. Safe UTF-8 text/plain and JSON responses are masked
// with a residual scan; unsafe or oversized responses are withheld.
type Processor struct {
	extprocpb.UnimplementedExternalProcessorServer

	engine           *sr.Engine
	maxRequestBytes  int
	maxResponseBytes int
	maskResponses    bool
}

// NewProcessor validates options and returns a fail-closed processor.
func NewProcessor(engine *sr.Engine, opts Options) (*Processor, error) {
	if engine == nil {
		return nil, errors.New("streamredact engine is required")
	}
	if opts.MaxRequestBytes == 0 {
		opts.MaxRequestBytes = DefaultMaxBodyBytes
	}
	if opts.MaxResponseBytes == 0 {
		opts.MaxResponseBytes = DefaultMaxBodyBytes
	}
	if opts.MaxRequestBytes < 1 || opts.MaxRequestBytes > sr.MaxFieldBytes ||
		opts.MaxResponseBytes < 1 || opts.MaxResponseBytes > sr.MaxFieldBytes {
		return nil, errors.New("body limits must be between 1 and streamredact.MaxFieldBytes")
	}
	return &Processor{
		engine:           engine,
		maxRequestBytes:  opts.MaxRequestBytes,
		maxResponseBytes: opts.MaxResponseBytes,
		maskResponses:    opts.MaskResponses,
	}, nil
}

type streamState struct {
	reqBodySeen    bool
	reqHeadersSeen bool
	reqHeadersEnd  bool
	reqMethod      string
	reqJSON        bool
	reqDeclared    int64
	reqHasDeclared bool

	respHeadersSeen bool
	respBodySeen    bool
	respNoBody      bool
	respExpectEmpty bool
	respBlocked     bool
	respMedia       string // "text", "json", or empty when no body is permitted
}

const (
	blockedRequestBody = "request blocked by DLP policy\n"
	blockedPlainBody   = "response blocked by DLP policy\n"
	blockedJSONBody    = `{"error":"response blocked by DLP policy"}`
	blockedHeadersBody = "blocked response body\n"
)

var (
	errMalformedHeaders   = errors.New("malformed headers")
	errInvalidContentType = errors.New("invalid content type")
)

// Process handles one HTTP exchange. Messages are processed in Envoy's order:
// request headers, complete request body, response headers, complete response
// body (and optional trailers). Any unexpected message or failed verdict closes
// the stream without forwarding unapproved bytes.
func (p *Processor) Process(stream extprocpb.ExternalProcessor_ProcessServer) error {
	ctx := stream.Context()
	state := &streamState{}
	for {
		req, err := stream.Recv()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
		resp, done, err := p.handle(ctx, state, req)
		if err != nil {
			return err
		}
		if resp == nil {
			return status.Error(codes.Internal, "no processing response")
		}
		if err := stream.Send(resp); err != nil {
			return err
		}
		if done {
			return nil
		}
	}
}

func (p *Processor) handle(ctx context.Context, st *streamState, req *extprocpb.ProcessingRequest) (*extprocpb.ProcessingResponse, bool, error) {
	if req == nil {
		return nil, false, status.Error(codes.InvalidArgument, "nil processing request")
	}
	switch r := req.GetRequest().(type) {
	case *extprocpb.ProcessingRequest_RequestHeaders:
		return p.onRequestHeaders(st, r.RequestHeaders)
	case *extprocpb.ProcessingRequest_RequestBody:
		return p.onRequestBody(ctx, st, r.RequestBody)
	case *extprocpb.ProcessingRequest_ResponseHeaders:
		return p.onResponseHeaders(st, r.ResponseHeaders)
	case *extprocpb.ProcessingRequest_ResponseBody:
		return p.onResponseBody(ctx, st, r.ResponseBody)
	case *extprocpb.ProcessingRequest_RequestTrailers:
		if !st.reqHeadersSeen {
			return nil, false, status.Error(codes.InvalidArgument, "request trailers before headers")
		}
		return requestTrailersContinue(), false, nil
	case *extprocpb.ProcessingRequest_ResponseTrailers:
		if !st.respHeadersSeen {
			return nil, false, status.Error(codes.InvalidArgument, "response trailers before headers")
		}
		return responseTrailersContinue(), false, nil
	default:
		return nil, false, status.Error(codes.InvalidArgument, "unsupported processing request")
	}
}

func (p *Processor) onRequestHeaders(st *streamState, msg *extprocpb.HttpHeaders) (*extprocpb.ProcessingResponse, bool, error) {
	if st.reqHeadersSeen {
		return immediateResponse(400, "duplicate request headers"), true, nil
	}
	st.reqHeadersSeen = true
	if msg == nil {
		return immediateResponse(400, "missing request headers"), true, nil
	}
	headers, err := parseHeaderMap(msg.GetHeaders())
	if err != nil {
		return immediateResponse(400, "invalid request headers"), true, nil
	}
	if values := headers[":method"]; len(values) > 0 {
		st.reqMethod = strings.ToUpper(values[0])
	}
	if len(headers["range"]) != 0 || len(headers["if-range"]) != 0 || len(headers["trailer"]) != 0 {
		return immediateResponse(400, "range and trailers are unsupported"), true, nil
	}
	if !identityEncoding(headers) {
		return immediateResponse(415, "unsupported content encoding"), true, nil
	}
	declared, hasDeclared, err := contentLength(headers)
	if err != nil {
		return immediateResponse(400, "invalid content-length"), true, nil
	}
	if hasDeclared && declared > int64(p.maxRequestBytes) {
		return immediateResponse(413, "request body too large"), true, nil
	}
	media, hasMedia, err := parseContentType(headers)
	if err != nil {
		return immediateResponse(415, "unsupported content type"), true, nil
	}
	st.reqJSON = hasMedia && isJSONMedia(media)
	if !msg.GetEndOfStream() && !st.reqJSON && media != "text/plain" {
		return immediateResponse(415, "expected JSON or text/plain"), true, nil
	}
	st.reqHeadersEnd = msg.GetEndOfStream()
	st.reqDeclared = declared
	st.reqHasDeclared = hasDeclared

	// Ask the upstream for identity encoding so a normal response remains
	// maskable. The upstream is still checked independently below.
	mutation := &extprocpb.HeaderMutation{
		SetHeaders: []*corev3.HeaderValueOption{setHeader("accept-encoding", "identity")},
	}
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_RequestHeaders{
			RequestHeaders: &extprocpb.HeadersResponse{
				Response: &extprocpb.CommonResponse{HeaderMutation: mutation},
			},
		},
	}, false, nil
}

func (p *Processor) onRequestBody(ctx context.Context, st *streamState, msg *extprocpb.HttpBody) (*extprocpb.ProcessingResponse, bool, error) {
	if !st.reqHeadersSeen {
		return immediateResponse(400, "request body before headers"), true, nil
	}
	if st.reqHeadersEnd || st.reqBodySeen {
		return immediateResponse(400, "unexpected request body"), true, nil
	}
	if msg == nil {
		return immediateResponse(400, "missing request body"), true, nil
	}
	if !msg.GetEndOfStream() {
		// BUFFERED mode must deliver one complete body. Never allow partial
		// bodies to continue if Envoy or a direct client sends chunks.
		return immediateResponse(400, "streamed request body is not supported"), true, nil
	}
	body := msg.GetBody()
	if len(body) > p.maxRequestBytes {
		return immediateResponse(413, "request body too large"), true, nil
	}
	if st.reqHasDeclared && int64(len(body)) != st.reqDeclared {
		return immediateResponse(400, "request body length mismatch"), true, nil
	}
	st.reqBodySeen = true
	if code, message := p.inspectRequest(ctx, st.reqJSON, body); code != 0 {
		return immediateResponse(code, message), true, nil
	}
	return requestBodyContinue(), false, nil
}

func (p *Processor) inspectRequest(ctx context.Context, isJSON bool, body []byte) (int, string) {
	if isJSON {
		err := p.engine.InspectJSON(ctx, body)
		switch {
		case err == nil:
			return 0, ""
		case errors.Is(err, sr.ErrBlocked):
			return 403, blockedRequestBody
		case errors.Is(err, sr.ErrInvalid):
			return 400, "invalid JSON request body\n"
		default:
			return 503, "scanner unavailable\n"
		}
	}
	if !utf8.Valid(body) {
		return 400, "invalid UTF-8"
	}
	hit, err := p.engine.ScanChunks(ctx, body)
	switch {
	case err == nil:
		if hit != nil {
			return 403, blockedRequestBody
		}
		return 0, ""
	case errors.Is(err, sr.ErrInvalid):
		return 400, "invalid request body\n"
	default:
		return 503, "scanner unavailable\n"
	}
}

func (p *Processor) onResponseHeaders(st *streamState, msg *extprocpb.HttpHeaders) (*extprocpb.ProcessingResponse, bool, error) {
	if st.respHeadersSeen {
		return nil, false, status.Error(codes.InvalidArgument, "duplicate response headers")
	}
	st.respHeadersSeen = true
	if msg == nil {
		return p.blockResponseHeaders(st), false, nil
	}
	headers, err := parseHeaderMap(msg.GetHeaders())
	if err != nil {
		return p.blockResponseHeaders(st), false, nil
	}
	statusCode, err := responseStatus(headers)
	if err != nil {
		return p.blockResponseHeaders(st), false, nil
	}
	if statusCode == 206 || len(headers["content-range"]) != 0 || len(headers["trailer"]) != 0 {
		return p.blockResponseHeaders(st), false, nil
	}
	if isNoBodyStatus(statusCode) || st.reqMethod == "HEAD" || msg.GetEndOfStream() {
		st.respNoBody = true
		return responseHeadersContinue(nil), false, nil
	}
	if !identityEncoding(headers) {
		return p.blockResponseHeaders(st), false, nil
	}
	declared, hasDeclared, err := contentLength(headers)
	if err != nil || (hasDeclared && declared > int64(p.maxResponseBytes)) {
		return p.blockResponseHeaders(st), false, nil
	}
	if hasDeclared && declared == 0 {
		st.respExpectEmpty = true
		return responseHeadersContinue(nil), false, nil
	}
	media, hasMedia, err := parseContentType(headers)
	if err != nil || !hasMedia {
		return p.blockResponseHeaders(st), false, nil
	}
	switch {
	case media == "text/plain":
		st.respMedia = "text"
	case isJSONMedia(media):
		st.respMedia = "json"
	default:
		// Includes text/event-stream, binary payloads and unknown media types.
		return p.blockResponseHeaders(st), false, nil
	}
	return responseHeadersContinue(nil), false, nil
}

func (p *Processor) blockResponseHeaders(st *streamState) *extprocpb.ProcessingResponse {
	st.respBlocked = true
	return responseHeadersContinue(&extprocpb.HeaderMutation{
		RemoveHeaders: []string{"content-encoding", "content-length", "transfer-encoding", "content-range", "accept-ranges", "etag", "content-md5", "digest", "content-digest", "repr-digest"},
		SetHeaders: []*corev3.HeaderValueOption{
			setHeader(":status", "502"),
			setHeader("content-type", "text/plain; charset=utf-8"),
			setHeader("cache-control", "no-store"),
		},
	})
}

func (p *Processor) onResponseBody(ctx context.Context, st *streamState, msg *extprocpb.HttpBody) (*extprocpb.ProcessingResponse, bool, error) {
	if !st.respHeadersSeen {
		return nil, false, status.Error(codes.InvalidArgument, "response body before headers")
	}
	if st.respBodySeen {
		return nil, false, status.Error(codes.InvalidArgument, "duplicate response body")
	}
	st.respBodySeen = true
	if msg == nil || !msg.GetEndOfStream() {
		return p.blockResponseBody(st), false, nil
	}
	body := msg.GetBody()
	if st.respNoBody {
		if len(body) == 0 {
			return responseBodyContinue(), false, nil
		}
		return p.blockResponseBody(st), false, nil
	}
	if len(body) > p.maxResponseBytes {
		return p.blockResponseBody(st), false, nil
	}
	if st.respExpectEmpty {
		if len(body) == 0 {
			return responseBodyContinue(), false, nil
		}
		return p.blockResponseBody(st), false, nil
	}
	if st.respBlocked {
		return p.blockResponseBody(st), false, nil
	}
	if len(body) == 0 {
		return responseBodyContinue(), false, nil
	}
	var (
		out     []byte
		changed bool
		ok      bool
	)
	switch st.respMedia {
	case "text":
		out, changed, ok = p.maskText(ctx, body)
	case "json":
		out, changed, ok = p.maskJSON(ctx, body)
	default:
		ok = false
	}
	if !ok {
		return p.blockResponseBody(st), false, nil
	}
	if !changed {
		return responseBodyContinue(), false, nil
	}
	return responseBodyMutation(out), false, nil
}

func (p *Processor) maskText(ctx context.Context, body []byte) ([]byte, bool, bool) {
	if !utf8.Valid(body) {
		return nil, false, false
	}
	hit, err := p.engine.ScanChunks(ctx, body)
	if err != nil {
		return nil, false, false
	}
	if hit == nil {
		return body, false, true
	}
	if !p.maskResponses {
		return nil, false, false
	}
	masked, count, err := p.engine.MaskText(ctx, string(body))
	if err != nil || count == 0 || len(masked) > p.maxResponseBytes || len(masked) > sr.MaxFieldBytes {
		return nil, false, false
	}
	if !utf8.ValidString(masked) {
		return nil, false, false
	}
	residual, err := p.engine.ScanChunks(ctx, []byte(masked))
	if err != nil || residual != nil {
		return nil, false, false
	}
	return []byte(masked), true, true
}

func (p *Processor) maskJSON(ctx context.Context, body []byte) ([]byte, bool, bool) {
	err := p.engine.InspectJSON(ctx, body)
	if err == nil {
		return body, false, true
	}
	if !errors.Is(err, sr.ErrBlocked) || !p.maskResponses {
		return nil, false, false
	}
	limit := p.maxResponseBytes
	if limit > sr.MaxFieldBytes {
		limit = sr.MaxFieldBytes
	}
	out, count, err := maskJSONDocument(ctx, p.engine, body, limit)
	if err != nil || count == 0 || len(out) > p.maxResponseBytes || len(out) > sr.MaxFieldBytes {
		return nil, false, false
	}
	if err := p.engine.InspectJSON(ctx, out); err != nil {
		return nil, false, false
	}
	return out, true, true
}

func (p *Processor) blockResponseBody(st *streamState) *extprocpb.ProcessingResponse {
	body := []byte(blockedPlainBody)
	contentType := "text/plain; charset=utf-8"
	if st.respMedia == "json" && !st.respBlocked {
		body = []byte(blockedJSONBody)
		contentType = "application/json; charset=utf-8"
	} else if st.respBlocked {
		body = []byte(blockedHeadersBody)
	}
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_ResponseBody{
			ResponseBody: &extprocpb.BodyResponse{
				Response: &extprocpb.CommonResponse{
					HeaderMutation: &extprocpb.HeaderMutation{
						RemoveHeaders: []string{"content-encoding", "transfer-encoding", "content-range", "accept-ranges", "etag", "content-md5", "digest", "content-digest", "repr-digest"},
						SetHeaders: []*corev3.HeaderValueOption{
							setHeader("content-type", contentType),
							setHeader("content-length", strconv.Itoa(len(body))),
							setHeader("cache-control", "no-store"),
						},
					},
					BodyMutation: &extprocpb.BodyMutation{
						Mutation: &extprocpb.BodyMutation_Body{Body: body},
					},
				},
			},
		},
	}
}

func immediateResponse(code int, message string) *extprocpb.ProcessingResponse {
	headers := &extprocpb.HeaderMutation{
		RemoveHeaders: []string{"content-encoding", "content-length"},
		SetHeaders: []*corev3.HeaderValueOption{
			setHeader("content-type", "text/plain; charset=utf-8"),
			setHeader("cache-control", "no-store"),
		},
	}
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_ImmediateResponse{
			ImmediateResponse: &extprocpb.ImmediateResponse{
				Status:  &typev3.HttpStatus{Code: typev3.StatusCode(code)},
				Headers: headers,
				Body:    []byte(message),
			},
		},
	}
}

func requestBodyContinue() *extprocpb.ProcessingResponse {
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_RequestBody{
			RequestBody: &extprocpb.BodyResponse{Response: &extprocpb.CommonResponse{}},
		},
	}
}

func responseHeadersContinue(mutation *extprocpb.HeaderMutation) *extprocpb.ProcessingResponse {
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_ResponseHeaders{
			ResponseHeaders: &extprocpb.HeadersResponse{
				Response: &extprocpb.CommonResponse{HeaderMutation: mutation},
			},
		},
	}
}

func responseBodyContinue() *extprocpb.ProcessingResponse {
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_ResponseBody{
			ResponseBody: &extprocpb.BodyResponse{Response: &extprocpb.CommonResponse{}},
		},
	}
}

func responseBodyMutation(body []byte) *extprocpb.ProcessingResponse {
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_ResponseBody{
			ResponseBody: &extprocpb.BodyResponse{
				Response: &extprocpb.CommonResponse{
					HeaderMutation: &extprocpb.HeaderMutation{
						RemoveHeaders: []string{"transfer-encoding", "content-range", "accept-ranges", "etag", "content-md5", "digest", "content-digest", "repr-digest"},
						SetHeaders: []*corev3.HeaderValueOption{
							setHeader("content-length", strconv.Itoa(len(body))),
						},
					},
					BodyMutation: &extprocpb.BodyMutation{
						Mutation: &extprocpb.BodyMutation_Body{Body: body},
					},
				},
			},
		},
	}
}

func requestTrailersContinue() *extprocpb.ProcessingResponse {
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_RequestTrailers{
			RequestTrailers: &extprocpb.TrailersResponse{},
		},
	}
}

func responseTrailersContinue() *extprocpb.ProcessingResponse {
	return &extprocpb.ProcessingResponse{
		Response: &extprocpb.ProcessingResponse_ResponseTrailers{
			ResponseTrailers: &extprocpb.TrailersResponse{},
		},
	}
}

func setHeader(key, value string) *corev3.HeaderValueOption {
	return &corev3.HeaderValueOption{
		Header:       &corev3.HeaderValue{Key: key, RawValue: []byte(value)},
		AppendAction: corev3.HeaderValueOption_OVERWRITE_IF_EXISTS_OR_ADD,
	}
}

func parseHeaderMap(headers *corev3.HeaderMap) (map[string][]string, error) {
	result := make(map[string][]string)
	if headers == nil {
		return result, nil
	}
	seenPseudo := make(map[string]bool)
	for _, header := range headers.GetHeaders() {
		if header == nil {
			return nil, errMalformedHeaders
		}
		key := header.GetKey()
		if key == "" || strings.ContainsAny(key, "\r\n\x00") {
			return nil, errMalformedHeaders
		}
		value := header.GetValue()
		raw := header.GetRawValue()
		if len(raw) > 0 && value != "" {
			return nil, errMalformedHeaders
		}
		if len(raw) > 0 {
			if !utf8.Valid(raw) {
				return nil, errMalformedHeaders
			}
			value = string(raw)
		}
		if strings.ContainsAny(value, "\r\n\x00") {
			return nil, errMalformedHeaders
		}
		lower := strings.ToLower(key)
		if strings.HasPrefix(lower, ":") {
			if seenPseudo[lower] {
				return nil, errMalformedHeaders
			}
			seenPseudo[lower] = true
		}
		result[lower] = append(result[lower], value)
	}
	return result, nil
}

func identityEncoding(headers map[string][]string) bool {
	for _, value := range headers["content-encoding"] {
		for _, part := range strings.Split(value, ",") {
			token := strings.ToLower(strings.TrimSpace(part))
			if token != "" && token != "identity" {
				return false
			}
		}
	}
	return true
}

func contentLength(headers map[string][]string) (int64, bool, error) {
	values := headers["content-length"]
	if len(values) == 0 {
		return 0, false, nil
	}
	var result int64
	for i, value := range values {
		value = strings.TrimSpace(value)
		if value == "" || strings.Contains(value, ",") {
			return 0, false, errMalformedHeaders
		}
		n, err := strconv.ParseInt(value, 10, 64)
		if err != nil || n < 0 {
			return 0, false, errMalformedHeaders
		}
		if i == 0 {
			result = n
		} else if result != n {
			return 0, false, errMalformedHeaders
		}
	}
	return result, true, nil
}

func responseStatus(headers map[string][]string) (int, error) {
	values := headers[":status"]
	if len(values) != 1 {
		return 0, errMalformedHeaders
	}
	code, err := strconv.Atoi(strings.TrimSpace(values[0]))
	if err != nil || code < 100 || code > 599 {
		return 0, errMalformedHeaders
	}
	return code, nil
}

func isNoBodyStatus(code int) bool {
	return (code >= 100 && code < 200) || code == 204 || code == 304
}

func parseContentType(headers map[string][]string) (string, bool, error) {
	values := headers["content-type"]
	if len(values) == 0 {
		return "", false, nil
	}
	if len(values) != 1 {
		return "", true, errInvalidContentType
	}
	media, params, err := mime.ParseMediaType(values[0])
	if err != nil || media == "" {
		return "", true, errInvalidContentType
	}
	if charset, ok := params["charset"]; ok && !strings.EqualFold(charset, "utf-8") {
		return "", true, errInvalidContentType
	}
	return strings.ToLower(media), true, nil
}

func isJSONMedia(media string) bool {
	return media == "application/json" || strings.HasSuffix(media, "+json")
}
