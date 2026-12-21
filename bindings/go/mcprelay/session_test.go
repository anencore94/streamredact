//go:build streamredact_native && cgo && (linux || darwin)

package mcprelay

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	sr "github.com/anencore94/streamredact/bindings/go"
)

const initCall = `{"jsonrpc":"2.0","method":"initialize","id":1,"params":{}}`

func sessionRelay(t *testing.T, limit int, up http.HandlerFunc) *relay {
	t.Helper()
	server := httptest.NewServer(up)
	t.Cleanup(server.Close)
	engine, err := sr.NewNative(context.Background(), []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 4)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { engine.Close() })
	h, err := NewSessionHandler(engine, server.URL, []string{"$.result.content[*].text", "$.result.structuredContent.email"}, limit, time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	return h.(*relay)
}

func send(h http.Handler, alias, body string) *httptest.ResponseRecorder {
	method := "POST"
	if body == "" {
		method = "DELETE"
	}
	r := httptest.NewRequest(method, "/mcp", strings.NewReader(body))
	if alias != "" {
		r.Header.Set(sessionHeader, alias)
	}
	r.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	return w
}

func TestLifecycle(t *testing.T) {
	var calls, received atomic.Int64
	h := sessionRelay(t, 1, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		data, _ := io.ReadAll(r.Body)
		received.Add(int64(len(data)))
		w.Header().Set("Content-Type", "application/json")
		if string(data) == initCall {
			w.Header().Set(sessionHeader, "private")
			io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{}}`)
			return
		}
		if r.Header.Get(sessionHeader) != "private" {
			t.Error("wrong session")
		}
		if r.Method == "DELETE" {
			w.WriteHeader(204)
			return
		}
		io.WriteString(w, reply)
	})
	a := send(h, "", initCall).Header().Get(sessionHeader)
	if len(a) != 64 || send(h, "", initCall).Code != 503 || send(h, a, initCall).Code != 400 || send(h, "", call).Code != 400 || send(h, strings.Repeat("x", 64), call).Code != 404 || send(h, a, strings.Replace(call, "ok", "DEMO-123456", 1)).Code != 403 {
		t.Fatal("invalid session gate")
	}
	if calls.Load() != 1 || received.Load() != int64(len(initCall)) {
		t.Fatal("unexpected upstream bytes")
	}
	if send(h, a, call).Code != 200 || send(h, a, "").Code != 204 || send(h, a, call).Code != 404 {
		t.Fatal("delete")
	}
	b := send(h, "", initCall).Header().Get(sessionHeader)
	h.sessions.live[b].expires = time.Now().Add(-time.Second)
	if a == b || send(h, b, call).Code != 404 || calls.Load() != 4 {
		t.Fatal("expiry")
	}
}

func TestConcurrentSessions(t *testing.T) {
	var seq, count atomic.Int64
	h := sessionRelay(t, 8, func(w http.ResponseWriter, r *http.Request) {
		data, _ := io.ReadAll(r.Body)
		if string(data) == initCall {
			w.Header().Set(sessionHeader, fmt.Sprint(seq.Add(1)))
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{}}`)
			return
		}
		count.Add(1)
		id := r.Header.Get(sessionHeader)
		if !strings.Contains(string(data), `"q":"client-`+id+`"`) {
			t.Error("cross-session call")
		}
		result := strings.Replace(reply, "한글", "client-"+id, 1)
		if id == "2" || id == "4" || id == "6" || id == "8" {
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, "data: "+result+"\n\n")
		} else {
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, result)
		}
	})
	const n = 100
	var wg sync.WaitGroup
	times := make([]time.Duration, 8*n)
	for i := range 8 {
		a := send(h, "", initCall).Header().Get(sessionHeader)
		if len(a) != 64 {
			t.Fatal("initialize")
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			name := fmt.Sprintf("client-%d", i+1)
			body := strings.Replace(call, "ok", name, 1)
			for j := range n {
				start := time.Now()
				if j%5 == 0 {
					if w := send(h, a, strings.Replace(call, "ok", "DEMO-123456", 1)); w.Code != 403 || w.Body.Len() != 0 {
						t.Error("denial")
					}
				} else {
					w := send(h, a, body)
					if w.Code != 200 || !strings.Contains(w.Body.String(), name) || strings.Count(w.Body.String(), "[REDACTED]") != 2 || strings.Contains(w.Body.String(), "DEMO-") {
						t.Errorf("response %d", w.Code)
						return
					}
				}
				times[i*n+j] = time.Since(start)
			}
		}()
	}
	wg.Wait()
	if count.Load() != 640 {
		t.Fatal(count.Load())
	}
	sort.Slice(times, func(i, j int) bool { return times[i] < times[j] })
	t.Logf("8 sessions 640 allowed 160 denied p50=%v p95=%v p99=%v", times[399], times[759], times[791])
}

func TestReplyShape(t *testing.T) {
	for _, bad := range []string{
		strings.Replace(reply, `"type":"text",`, "", 1),
		strings.Replace(reply, `"type":"text"`, `"type":"text","type":"text"`, 1),
		strings.Replace(reply, `"content":[`, `"content":[{},`, 1),
		strings.Replace(reply, `"id":1`, `"id":"1"`, 1),
		strings.Replace(reply, `"id":1`, `"id":1,"other":true`, 1),
	} {
		h := handler(t, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, bad)
		})
		if w := post(h, call); w.Code != 502 || w.Body.Len() != 0 {
			t.Fatal("invalid reply released")
		}
	}
}

func TestBusyAndLostSession(t *testing.T) {
	start, release := make(chan struct{}), make(chan struct{})
	h := sessionRelay(t, 1, func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get(sessionHeader) == "" {
			w.Header().Set(sessionHeader, "example")
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{}}`)
			return
		}
		close(start)
		<-release
		w.WriteHeader(404)
	})
	alias := send(h, "", initCall).Header().Get(sessionHeader)
	done := make(chan int, 1)
	go func() { done <- send(h, alias, call).Code }()
	select {
	case <-start:
	case <-time.After(3 * time.Second):
		close(release)
		t.Fatal("upstream timeout")
	}
	busy := send(h, alias, "").Code
	close(release)
	if busy != 409 || <-done != 404 || send(h, alias, call).Code != 404 {
		t.Fatal("lost session reused")
	}
}

func TestRequestShape(t *testing.T) {
	h := handler(t, func(w http.ResponseWriter, r *http.Request) { t.Error("unexpected dispatch") })
	for _, body := range []string{
		strings.Replace(call, "1,", "1.2,", 1), strings.Replace(call, "1,", "null,", 1),
		strings.Replace(call, `"arguments":`, `"arguments":false,"extra":`, 1),
		strings.Replace(call, `"name":"logs"`, `"name":" "`, 1),
		strings.Replace(call, `"id":1`, `"ID":1`, 1),
		`{"jsonrpc":"2.0","method":"notifications/progress"}`,
	} {
		if post(h, body).Code != 400 {
			t.Fatal("unexpected status")
		}
	}
}

func TestFailedInitializeReleasesCapacity(t *testing.T) {
	var n atomic.Int64
	h := sessionRelay(t, 1, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		i := n.Add(1)
		if i != 1 {
			w.Header().Set(sessionHeader, "upstream")
		}
		if i == 2 {
			io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{"message":"DEMO-123456"}}`)
			return
		}
		io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{}}`)
	})
	for range 2 {
		w := send(h, "", initCall)
		if w.Code != 502 || w.Header().Get(sessionHeader) != "" || w.Body.Len() != 0 {
			t.Fatal("failed initialize exposed data")
		}
	}
	if send(h, "", initCall).Code != 200 {
		t.Fatal("capacity not released")
	}
}

func TestOverload(t *testing.T) {
	h := sessionRelay(t, 1, func(w http.ResponseWriter, r *http.Request) { t.Error("overload reached upstream") })
	for range cap(h.slots) {
		h.slots <- struct{}{}
	}
	if w := send(h, "", initCall); w.Code != 503 || w.Body.Len() != 0 {
		t.Fatal("expected load shedding")
	}
}
