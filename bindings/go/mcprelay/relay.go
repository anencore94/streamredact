// Package mcprelay provides an MCP HTTP handler for trusted local clients.
package mcprelay

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"mime"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	sr "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
)

type relay struct {
	engine   *sr.Engine
	target   string
	options  sr.JSONOptions
	client   http.Client
	sessions *sessions
	slots    chan struct{}
}

// New returns a handler for a fixed destination. Mount behind authentication.
// The caller owns engine. Paths are relative to the complete JSON-RPC envelope.
func New(engine *sr.Engine, target string, paths []string) (http.Handler, error) {
	u, err := url.Parse(target)
	if err != nil || u.Hostname() == "" || (u.Scheme != "https" && u.Scheme != "http") || u.User != nil || u.Fragment != "" || engine == nil || len(paths) == 0 {
		return nil, sr.ErrInvalid
	}
	opts := sr.JSONOptions{Paths: append([]string(nil), paths...), Replacement: "[REDACTED]"}
	if _, err := engine.RedactJSON(context.Background(), strings.NewReader("{}"), io.Discard, opts); err != nil {
		return nil, err
	}
	return &relay{engine, target, opts,
		http.Client{Timeout: 30 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, nil, make(chan struct{}, 8)}, nil
}

func media(h http.Header) string {
	if len(h.Values("Content-Type")) != 1 || h.Values("Content-Encoding") != nil {
		return ""
	}
	m, p, err := mime.ParseMediaType(h.Get("Content-Type"))
	if err != nil || (p["charset"] != "" && !strings.EqualFold(p["charset"], "utf-8")) {
		return ""
	}
	return m
}

// requestCheck retains only the method and ID. Validate params regardless
// of field order. Only params can contain nested values in this envelope.
type requestCheck struct {
	method                          string
	id                              any
	version, name, badArgs, invalid bool
}

func (c *requestCheck) observe(depth int, key string, kind byte, data []byte) error {
	switch depth {
	case 0:
		c.invalid = kind != '{'
	case 1:
		switch key {
		case "jsonrpc":
			c.version = kind == '"' && string(data) == "2.0"
		case "params":
			if kind != '{' {
				c.invalid = true
			}
		case "method":
			if kind == '"' {
				c.method = string(data)
			}
		case "id":
			switch kind {
			case '"':
				c.id = string(data)
			case '0':
				n := string(data)
				if _, err := strconv.ParseInt(n, 10, 64); err != nil {
					c.invalid = true
				}
				c.id = json.Number(n)
			default:
				c.invalid = true
			}
		default:
			c.invalid = true
		}
	case 2:
		switch key {
		case "name":
			c.name = kind == '"' && len(bytes.TrimSpace(data)) > 0
		case "arguments":
			c.badArgs = kind != '{'
		}
	}
	return nil
}

func (c *requestCheck) valid() bool {
	if c.invalid || !c.version {
		return false
	}
	switch c.method {
	case "notifications/initialized", "notifications/progress":
		return c.id == nil
	case "tools/call":
		return c.id != nil && c.name && !c.badArgs
	case "initialize", "tools/list", "ping":
		return c.id != nil
	}
	return false
}

type limitedBuffer struct{ bytes.Buffer }

func (b *limitedBuffer) Write(p []byte) (int, error) {
	if len(p) > sr.MaxFieldBytes-b.Len() {
		return 0, sr.ErrInvalid
	}
	return b.Buffer.Write(p)
}

func (g *relay) clean(ctx context.Context, src io.Reader, size int, method string, id any) []byte {
	var raw []byte
	if method == "tools/call" {
		var out limitedBuffer
		out.Grow(size)
		if _, err := g.engine.RedactJSON(ctx, src, &out, g.options); err != nil {
			return nil
		}
		raw = out.Bytes()
	} else {
		var err error
		raw, err = io.ReadAll(src)
		if err != nil {
			return nil
		}
	}
	check := replyCheck{id: id, tool: method == "tools/call"}
	if !g.inspect(ctx, raw, check.observe) || !check.complete() {
		return nil
	}
	return raw
}

func (g *relay) inspect(ctx context.Context, raw []byte, observe func(int, string, byte, []byte) error) bool {
	if len(raw) == 0 || len(raw) > sr.MaxFieldBytes || !utf8.Valid(raw) {
		return false
	}
	scan := func(field []byte) error {
		hit, err := g.engine.ScanChunks(ctx, field)
		if err != nil || hit != nil {
			return sr.ErrBlocked
		}
		return nil
	}
	state := inspect.State{Context: ctx, Decode: inspect.NewTokens, Scan: scan, Observe: observe, Bytes: 2 * sr.MaxFieldBytes, Values: inspect.MaxValues}
	return state.Document(raw, 0) == nil
}

// Validate the envelope and content during the residual policy scan. Only
// booleans and the expected request ID survive each borrowed token.
type replyCheck struct {
	id                             any
	tool, version, matched, result bool
	inside, content, items         bool
	item, typed, text              bool
}

func (c *replyCheck) complete() bool {
	return c.version && c.matched && c.result && (!c.tool || (c.content && (!c.item || (c.typed && c.text))))
}

func (c *replyCheck) observe(depth int, key string, kind byte, data []byte) error {
	switch depth {
	case 0:
		if kind != '{' {
			return sr.ErrInvalid
		}
	case 1:
		c.inside = key == "result"
		switch key {
		case "jsonrpc":
			c.version = kind == '"' && string(data) == "2.0"
		case "id":
			switch want := c.id.(type) {
			case string:
				c.matched = kind == '"' && string(data) == want
			case json.Number:
				c.matched = kind == '0' && string(data) == want.String()
			}
		case "result":
			c.result = kind == '{'
		default:
			return sr.ErrInvalid
		}
	case 2:
		c.items = c.tool && c.inside && key == "content"
		if c.items {
			c.content = kind == '['
		}
	case 3:
		if c.items {
			if kind != '{' || (c.item && (!c.typed || !c.text)) {
				return sr.ErrInvalid
			}
			c.item, c.typed, c.text = true, false, false
		}
	case 4:
		if c.items {
			switch key {
			case "type":
				c.typed = kind == '"' && string(data) == "text"
			case "text":
				c.text = kind == '"'
			}
		}
	}
	return nil
}

// terminal reads a single complete reply, discarding progress, never forwarding
// upstream event metadata. Return at the event boundary even if SSE stays open.
func terminal(body io.Reader) []byte {
	s := bufio.NewReaderSize(body, 8192)
	var data bytes.Buffer
	for {
		start := data.Len()
		for {
			part, err := s.ReadSlice('\n')
			if err != nil && err != bufio.ErrBufferFull {
				return nil
			}
			data.Write(part)
			if err == nil {
				break
			}
		}
		// Compact each SSE line into the same event buffer, including lines
		// spanning many reads. Never hold a second line-sized allocation.
		line := bytes.TrimSuffix(bytes.TrimSuffix(data.Bytes()[start:], []byte("\n")), []byte("\r"))
		data.Truncate(start)
		if len(line) == 0 {
			if data.Len() == 0 || bytes.Equal(data.Bytes(), []byte("\n")) {
				data.Reset()
				continue
			}
			raw := data.Bytes()
			// Only progress needs special handling. The terminal envelope is
			// validated in clean, so avoid building a second full result tree.
			if mayBeProgress(raw) {
				var event requestCheck
				state := inspect.State{Context: context.Background(), Decode: inspect.NewTokens, Scan: func([]byte) error { return nil }, Observe: event.observe, Bytes: 2 * sr.MaxFieldBytes, Values: inspect.MaxValues}
				if !utf8.Valid(raw) || state.Document(raw, 0) != nil || !event.valid() || event.method != "notifications/progress" {
					return nil
				}
				data.Reset()
				continue
			}
			return raw
		}
		k, v, _ := bytes.Cut(line, []byte(":"))
		v = bytes.TrimPrefix(v, []byte(" "))
		switch string(k) {
		case "data":
			data.Write(v)
			data.WriteByte('\n')
		case "event":
			if string(v) != "message" && len(v) > 0 {
				return nil
			}
		case "", "id", "retry":
		default:
			return nil
		}
	}
}

// A terminal envelope will be fully checked by clean. Look only at its first
// keys to avoid parsing a large result twice. Decode progress before dropping it.
func mayBeProgress(raw []byte) bool {
	d := json.NewDecoder(bytes.NewReader(raw))
	if first, err := d.Token(); err != nil || first != json.Delim('{') {
		return false
	}
	for d.More() {
		key, err := d.Token()
		if err != nil {
			return false
		}
		switch key {
		case "id", "result", "error":
			return false
		case "jsonrpc":
			if v, err := d.Token(); err != nil || v != "2.0" {
				return false
			}
		default:
			return true
		}
	}
	return false
}

func (g *relay) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	if r.Method == "GET" && r.URL.Path == "/mcp" {
		allow := "POST"
		if g.sessions != nil {
			allow += ", DELETE"
		}
		w.Header().Set("Allow", allow)
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	deleting := r.Method == "DELETE" && g.sessions != nil
	if r.URL.Path != "/mcp" || r.URL.RawQuery != "" || r.Header.Values("Origin") != nil || len(r.Header.Values("MCP-Protocol-Version")) > 1 ||
		(!deleting && (r.Method != "POST" || media(r.Header) != "application/json")) ||
		(deleting && (r.ContentLength != 0 || len(r.TransferEncoding) != 0 || r.Header.Values("Content-Encoding") != nil)) {
		w.WriteHeader(400)
		return
	}
	select {
	case g.slots <- struct{}{}:
		defer func() { <-g.slots }()
	default:
		w.WriteHeader(503)
		return
	}
	ctx := r.Context()
	var raw []byte
	var method string
	var id any
	if !deleting {
		var err error
		raw, err = io.ReadAll(io.LimitReader(r.Body, sr.MaxFieldBytes+1))
		var check requestCheck
		if err != nil || !g.inspect(ctx, raw, check.observe) {
			w.WriteHeader(403)
			return
		}
		method, id = check.method, check.id
		if !check.valid() || method == "notifications/progress" {
			w.WriteHeader(400)
			return
		}
	}
	lease, status := g.sessions.begin(r.Header, method == "initialize")
	if status != 0 {
		w.WriteHeader(status)
		return
	}
	defer lease.finish()
	req, err := http.NewRequestWithContext(ctx, r.Method, g.target, bytes.NewReader(raw))
	if err != nil {
		w.WriteHeader(500)
		return
	}
	if lease.current != nil {
		req.Header.Set(sessionHeader, lease.current.upstream)
	}
	if !deleting {
		req.Header.Set("Content-Type", "application/json")
	}
	req.Header.Set("Accept", "application/json, text/event-stream")
	req.Header.Set("Accept-Encoding", "identity")
	if v := r.Header.Get("MCP-Protocol-Version"); v != "" {
		switch v {
		case "2025-03-26", "2025-06-18", "2025-11-25":
			req.Header.Set("MCP-Protocol-Version", v)
		default:
			w.WriteHeader(400)
			return
		}
	}
	res, err := g.client.Do(req)
	if err != nil {
		w.WriteHeader(502)
		return
	}
	defer res.Body.Close()
	if lease.current != nil && res.StatusCode == 404 {
		lease.remove = true
		w.WriteHeader(404)
		return
	}
	if !lease.accept(res.Header) {
		w.WriteHeader(502)
		return
	}
	if deleting {
		switch res.StatusCode {
		case 200, 202, 204:
			lease.remove = true
			w.WriteHeader(204)
		case 405:
			w.WriteHeader(405)
		default:
			w.WriteHeader(502)
		}
		return
	}
	if id == nil && res.StatusCode == 202 {
		w.WriteHeader(202)
		return
	}
	if res.StatusCode != 200 || id == nil {
		w.WriteHeader(502)
		return
	}
	body := &io.LimitedReader{R: res.Body, N: sr.MaxFieldBytes + 1}
	var safe []byte
	switch media(res.Header) {
	case "application/json":
		if res.ContentLength <= sr.MaxFieldBytes {
			safe = g.clean(ctx, body, max(0, int(res.ContentLength)), method, id)
		}
	case "text/event-stream":
		data := terminal(body)
		if len(data) > 0 && len(data) <= sr.MaxFieldBytes {
			safe = g.clean(ctx, bytes.NewReader(data), len(data), method, id)
		}
	}
	if body.N <= 0 || safe == nil || !lease.publish(w, res.Header.Get(sessionHeader)) {
		w.WriteHeader(502)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Write(safe)
}
