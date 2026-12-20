//go:build streamredact_native && cgo && (linux || darwin)

package mcprelay

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"testing/iotest"

	sr "github.com/anencore94/streamredact/bindings/go"
)

const call = `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"logs","arguments":{"q":"ok"}}}`
const reply = `{"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"한글 DEMO-12345\u0036"}],"structuredContent":{"email":"DEMO-123456"}}}`

func handler(t testing.TB, up http.HandlerFunc) http.Handler {
	t.Helper()
	s := httptest.NewServer(up)
	t.Cleanup(s.Close)
	e, err := sr.NewNative(context.Background(), []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 2)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	h, err := New(e, s.URL, []string{"$.result.content[*].text", "$.result.structuredContent.email"})
	if err != nil {
		t.Fatal(err)
	}
	return h
}
func post(h http.Handler, body string) *httptest.ResponseRecorder {
	r := httptest.NewRequest("POST", "/mcp", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	return w
}

func TestDeniedBeforeDispatch(t *testing.T) {
	var count, received atomic.Int64
	h := handler(t, func(w http.ResponseWriter, r *http.Request) {
		count.Add(1)
		n, _ := io.Copy(io.Discard, r.Body)
		received.Add(n)
	})
	for _, body := range []string{
		strings.Replace(call, "ok", `DEMO-12345\u0036`, 1),
		strings.Replace(call, "ok", `{\"token\":\"DEMO-12345\\u0036\"}`, 1),
		strings.Replace(call, `"id":1`, `"id":2,"id":1`, 1), call + "!", strings.Replace(call, "ok", strings.Repeat("x", sr.MaxFieldBytes), 1),
	} {
		if w := post(h, body); w.Code < 400 || w.Body.Len() != 0 {
			t.Fatal(w.Code)
		}
	}
	if count.Load() != 0 || received.Load() != 0 {
		t.Fatal("denied request reached server")
	}
}

func TestResponses(t *testing.T) {
	event := ": heartbeat\r\n\r\ndata: " + `{"jsonrpc":"2.0","method":"notifications/progress","params":{"message":"DEMO-123456"}}` + "\r\n\r\nevent: message\r\ndata: " + strings.Replace(reply, ",", ",\r\ndata: ", 1) + "\r\n\r\n"
	if !strings.Contains(string(terminal(iotest.OneByteReader(strings.NewReader(event)))), "한글") {
		t.Fatal("fragmentation")
	}
	for _, tc := range []struct {
		mime, data string
		status     int
	}{
		{"application/json", reply, 200}, {"text/event-stream", event, 200},
		{"text/event-stream", strings.TrimRight(event, "\r\n"), 502},
		{"application/json", reply + "!", 502}, {"application/json", strings.Replace(reply, `"id":1`, `"id":2`, 1), 502},
		{"application/json", strings.Replace(reply, "email", "other", 1), 502},
		{"application/json", strings.Replace(reply, "text", "image", 1), 502},
		{"text/plain", reply, 502},
	} {
		h := handler(t, func(w http.ResponseWriter, r *http.Request) {
			raw, _ := io.ReadAll(r.Body)
			if string(raw) != call {
				t.Error("request changed")
			}
			w.Header().Set("Content-Type", tc.mime)
			io.WriteString(w, tc.data)
		})
		w := post(h, call)
		if w.Code != tc.status || (w.Code != 200 && w.Body.Len() != 0) || strings.Contains(w.Body.String(), "DEMO-") || (w.Code == 200 && strings.Count(w.Body.String(), "[REDACTED]") != 2) {
			t.Fatalf("%s got %d expected %d", tc.mime, w.Code, tc.status)
		}
	}
}

func TestHandshake(t *testing.T) {
	for _, method := range []string{"initialize", "notifications/initialized", "ping", "tools/list"} {
		body := `{"jsonrpc":"2.0","method":"` + method + `","id":1}`
		status := 200
		if method == "notifications/initialized" {
			body = strings.Replace(body, `,"id":1`, "", 1)
			status = 202
		}
		h := handler(t, func(w http.ResponseWriter, r *http.Request) {
			if status == 202 {
				w.WriteHeader(202)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{}}`)
		})
		if post(h, body).Code != status {
			t.Fatal(method)
		}
	}
}

func BenchmarkRelay(b *testing.B) {
	for _, tc := range []struct {
		name string
		size int
	}{{"1KiB", 1024}, {"64KiB", 65536}, {"1MiB", 1 << 20}, {"10MiB", 10 << 20}} {
		for _, mime := range []string{"application/json", "text/event-stream"} {
			b.Run(tc.name+"/"+mime, func(b *testing.B) {
				payload := strings.Replace(reply, "한글", strings.Repeat("x", tc.size), 1)
				if mime == "text/event-stream" {
					payload = "data: " + payload + "\n\n"
				}
				h := handler(b, func(w http.ResponseWriter, r *http.Request) {
					w.Header().Set("Content-Type", mime)
					io.WriteString(w, payload)
				})
				b.ReportAllocs()
				b.SetBytes(int64(tc.size))
				for b.Loop() {
					w := post(h, call)
					if w.Code != 200 {
						b.Fatal(w.Code)
					}
				}
			})
		}
	}
}

func TestNoDownstreamPrefix(t *testing.T) {
	for _, tc := range []struct {
		header, value string
		status        int
	}{
		{"Mcp-Session-Id", "private", 200}, {"Content-Encoding", "gzip", 200}, {"Location", "http://127.0.0.1/", 307},
	} {
		h := handler(t, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "application/json")
			w.Header().Set(tc.header, tc.value)
			w.WriteHeader(tc.status)
			io.WriteString(w, reply)
		})
		w := post(h, call)
		if w.Code != 502 || w.Body.Len() != 0 || w.Header().Get(tc.header) != "" {
			t.Fatal(tc.header)
		}
	}
}
