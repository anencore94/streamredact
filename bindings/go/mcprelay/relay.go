// Package mcprelay provides a stateless MCP POST handler for trusted local clients.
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

	sr "github.com/anencore94/streamredact/bindings/go"
)

type relay struct {
	engine  *sr.Engine
	target  string
	options sr.JSONOptions
	client  http.Client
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
		http.Client{Timeout: 30 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}, nil
}

func media(h http.Header) string {
	if len(h.Values("Content-Type")) != 1 || h.Values("Content-Encoding") != nil || h.Values("Mcp-Session-Id") != nil {
		return ""
	}
	m, p, err := mime.ParseMediaType(h.Get("Content-Type"))
	if err != nil || (p["charset"] != "" && !strings.EqualFold(p["charset"], "utf-8")) {
		return ""
	}
	return m
}

type object = map[string]any

func decode(data []byte) object {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	var o object
	if d.Decode(&o) != nil || o["jsonrpc"] != "2.0" {
		return nil
	}
	return o
}

func request(o object) (string, any) {
	method, _ := o["method"].(string)
	id, hasID := o["id"]
	for k := range o {
		switch k {
		case "method", "params", "id", "jsonrpc":
		default:
			return "", nil
		}
	}
	params, ok := o["params"].(object)
	if _, exists := o["params"]; exists && !ok {
		return "", nil
	}
	if method == "notifications/initialized" && !hasID {
		return method, nil
	}
	switch v := id.(type) {
	case string:
	case json.Number:
		if _, err := strconv.ParseInt(v.String(), 10, 64); err != nil {
			return "", nil
		}
	default:
		return "", nil
	}
	switch method {
	case "tools/call":
		name, _ := params["name"].(string)
		if strings.TrimSpace(name) == "" {
			return "", nil
		}
		if a, has := params["arguments"]; has {
			if _, ok := a.(object); !ok {
				return "", nil
			}
		}
	case "initialize", "tools/list", "ping":
	default:
		return "", nil
	}
	return method, id
}

type limitedBuffer struct{ bytes.Buffer }

func (b *limitedBuffer) Write(p []byte) (int, error) {
	if len(p) > sr.MaxFieldBytes-b.Len() {
		return 0, sr.ErrInvalid
	}
	return b.Buffer.Write(p)
}

func (g *relay) clean(ctx context.Context, raw []byte, method string, id any) []byte {
	if method == "tools/call" {
		var out limitedBuffer
		out.Grow(len(raw))
		if _, err := g.engine.RedactJSON(ctx, bytes.NewReader(raw), &out, g.options); err != nil {
			return nil
		}
		raw = out.Bytes()
	}
	if g.engine.InspectJSON(ctx, raw) != nil {
		return nil
	}
	o := decode(raw)
	result, ok := o["result"].(object)
	if !ok || len(o) != 3 || o["id"] != id {
		return nil
	}
	if method == "tools/call" {
		content, ok := result["content"].([]any)
		if !ok {
			return nil
		}
		for _, v := range content {
			item, _ := v.(object)
			if _, ok := item["text"].(string); !ok || item["type"] != "text" {
				return nil
			}
		}
	}
	return raw
}

// terminal reads a single complete reply, discarding progress, never forwarding
// upstream event metadata. Return at the event boundary even if SSE stays open.
func terminal(body io.Reader) []byte {
	s := bufio.NewScanner(body)
	s.Buffer(make([]byte, 4096), sr.MaxFieldBytes)
	var data bytes.Buffer
	for s.Scan() {
		line := s.Bytes()
		if len(line) == 0 {
			if data.Len() == 0 {
				continue
			}
			raw := data.Bytes()
			// Only progress needs special handling. The terminal envelope is
			// validated in clean, so avoid building a second full result tree.
			var event struct{ Method string }
			if json.Unmarshal(raw, &event) != nil {
				return nil
			}
			if event.Method == "notifications/progress" {
				o := decode(raw)
				if o == nil || o["id"] != nil || o["result"] != nil || o["method"] != event.Method {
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
	return nil
}

func (g *relay) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	if r.Method != "POST" || r.URL.Path != "/mcp" || r.URL.RawQuery != "" || media(r.Header) != "application/json" || r.Header.Values("Origin") != nil {
		w.WriteHeader(400)
		return
	}
	ctx := r.Context()
	raw, err := io.ReadAll(io.LimitReader(r.Body, sr.MaxFieldBytes+1))
	if err != nil || g.engine.InspectJSON(ctx, raw) != nil {
		w.WriteHeader(403)
		return
	}
	method, id := request(decode(raw))
	if method == "" {
		w.WriteHeader(400)
		return
	}
	req, err := http.NewRequestWithContext(ctx, "POST", g.target, bytes.NewReader(raw))
	if err != nil {
		w.WriteHeader(500)
		return
	}
	req.Header.Set("Content-Type", "application/json")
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
	if id == nil && res.StatusCode == 202 && res.Header.Values("Mcp-Session-Id") == nil {
		w.WriteHeader(202)
		return
	}
	if res.StatusCode != 200 || id == nil {
		w.WriteHeader(502)
		return
	}
	body := io.LimitReader(res.Body, sr.MaxFieldBytes+1)
	var data []byte
	switch media(res.Header) {
	case "application/json":
		if res.ContentLength > sr.MaxFieldBytes {
			w.WriteHeader(502)
			return
		}
		if res.ContentLength > 0 {
			data = make([]byte, res.ContentLength)
			_, err = io.ReadFull(body, data)
		} else {
			data, err = io.ReadAll(body)
		}
	case "text/event-stream":
		data = terminal(body)
	}
	if err != nil || len(data) == 0 || len(data) > sr.MaxFieldBytes {
		w.WriteHeader(502)
		return
	}
	safe := g.clean(ctx, data, method, id)
	if safe == nil {
		w.WriteHeader(502)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Write(safe)
}
