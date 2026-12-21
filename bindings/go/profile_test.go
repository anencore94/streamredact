package streamredact

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"testing"

	"github.com/anencore94/streamredact/bindings/go/internal/loadtest"
)

// Only tests choose the backend from the environment. Applications select
// an explicit constructor once at startup.
func fixtureEngine(ctx context.Context, config []byte, n int) (*Engine, error) {
	switch os.Getenv("STREAMREDACT_TEST_BACKEND") {
	case "native":
		return NewNative(ctx, config, n)
	case "", "wasm":
		wasm, err := os.ReadFile(os.Getenv("STREAMREDACT_WASM"))
		if err != nil {
			return nil, err
		}
		return New(ctx, wasm, config, n)
	default:
		return nil, ErrInvalid
	}
}

// Each family sees the same allowed 1 MiB fields. Include a less repetitive
// code fixture with identifiers, punctuation, numbers and near misses.
func BenchmarkFamilies(b *testing.B) {
	ctx := context.Background()
	var expanded map[string]any
	if err := json.Unmarshal([]byte(policy), &expanded); err != nil {
		b.Fatal(err)
	}
	var files []string
	for i := 0; i < 128; i++ {
		files = append(files, fmt.Sprintf("from pathlib import Path\nfrom typing import Iterable, Optional\ndef reserve_%03d(units, available, pending):\n    reserve = max(pending + %d, units * %d)\n    return min(available - reserve, units + %d)\n", i, 101+i, 3+i, 800+i))
	}
	expanded["dlp_code_sources"] = files
	expanded["dlp_code_width"] = 64
	expanded["dlp_rename_tokens"] = 24
	corpus, err := json.Marshal(expanded)
	if err != nil {
		b.Fatal(err)
	}
	for _, cfg := range []struct{ name, json string }{
		{"rules", `{"dlp_patterns":["DEMO-[0-9]{6}","4[0-9]{15}"],"dlp_luhn":[1],"dlp_proximity":[["account","transfer",4]]}`},
		{"exact", `{"dlp_code_sources":["def estimate_quota(units): return units * 137 + 1234567"],"dlp_code_width":48}`},
		{"code", `{"dlp_code_sources":["def estimate_quota(units): return units * 137 + 1234567"],"dlp_code_width":48,"dlp_rename_tokens":12}`},
		{"mixed", policy},
		{"corpus", string(corpus)},
	} {
		e, err := fixtureEngine(ctx, []byte(cfg.json), 1)
		if err != nil {
			b.Fatal(err)
		}
		for _, fixture := range []struct{ name, seed string }{
			{"log", "Logs OK."},
			{"prose", "Agent reviewed the public README and summarized changes in the previous release. Next, check the public status page.\n"},
			{"source", "def compute(value): return value * 137 + 1234568\nif ready: print(compute(counter))\n# DEMO-12345x 4111111111111119\n"},
		} {
			data := bytes.Repeat([]byte(fixture.seed), (1<<20)/len(fixture.seed)+1)[:1<<20]
			b.Run(cfg.name+"/"+fixture.name, func(b *testing.B) {
				b.SetBytes(int64(len(data)))
				b.ReportAllocs()
				for i := 0; i < b.N; i++ {
					if hit, err := e.ScanChunks(ctx, data); err != nil || hit != nil {
						b.Fatal(hit, err)
					}
				}
			})
		}
		e.Close()
	}
}

// Include decoding of Chat keys, tool arguments and a large tool result.
// Keep serialization and provider I/O outside the timer.
func BenchmarkInspect(b *testing.B) {
	ctx := context.Background()
	e := newEngine(b, 1)
	for _, size := range []int{1024, 65536, 1 << 20} {
		for _, label := range []string{"allow", "deny", "escaped"} {
			blocked := label == "deny"
			text := bytes.Repeat([]byte("Logs OK."), size/8)
			if label == "escaped" {
				// Same decoded size, with a line break every eight bytes.
				text = bytes.Repeat([]byte(`Logs OK\n`), size/8)
			}
			if blocked {
				copy(text[len(text)-11:], "DEMO-123456")
			}
			doc := []byte(fmt.Sprintf(`{"model":"demo","messages":[{"role":"user","content":"read the file"},{"role":"assistant","tool_calls":[{"function":{"name":"read_file","arguments":"{\"path\":\"README.md\"}"}}]},{"role":"tool","content":"%s"}]}`, text))
			b.Run(fmt.Sprintf("%s/%dB", label, size), func(b *testing.B) {
				b.SetBytes(int64(len(doc)))
				b.ReportAllocs()
				for i := 0; i < b.N; i++ {
					err := e.InspectJSON(ctx, doc)
					if (blocked && !errors.Is(err, ErrBlocked)) || (!blocked && err != nil) {
						b.Fatal("wrong verdict", err)
					}
				}
			})
		}
	}
}

// Match the native load driver's ready line and CSV result. The sampler uses
// an isolated process for each arm, excluding startup and policy compilation.
func TestFieldLoad(t *testing.T) {
	loadtest.Run(t, func(n int) func() {
		data, err := io.ReadAll(os.Stdin)
		if err != nil || len(data) == 0 {
			t.Fatal("bad input")
		}
		e := newEngine(t, n)
		var scan func()
		if os.Getenv("STREAMREDACT_LOAD_JSON") == "1" {
			scan = func() {
				if err := e.InspectJSON(context.Background(), data); err != nil {
					panic("unexpected Chat verdict")
				}
			}
		} else {
			var chunks [][]byte
			for len(data) > 0 {
				k := min(len(data), 4096)
				chunks = append(chunks, data[:k])
				data = data[k:]
			}
			scan = func() {
				if hit, err := e.ScanChunks(context.Background(), chunks...); err != nil || hit != nil {
					panic("unexpected verdict")
				}
			}
		}
		return scan
	})
}

// BenchmarkLongFields separates the cost of a final hit from the cost of
// tokenizing a long undelimited identifier in the same decoded tool result.
func BenchmarkLongFields(b *testing.B) {
	ctx := context.Background()
	for _, cfg := range []struct{ name, config string }{
		{"mixed", policy},
		{"withoutRename", bytesToPolicyWithoutRename(b)},
	} {
		e, err := fixtureEngine(ctx, []byte(cfg.config), 1)
		if err != nil {
			b.Fatal(err)
		}
		for _, f := range []struct{ name, seed string }{
			{"logs", "Logs OK."}, {"word", "x"}, {"opaque", "Ab_9k2zm"}, {"spaced", "Ab9_-8Y."},
		} {
			for _, outcome := range []string{"near", "head", "tail"} {
				data := bytes.Repeat([]byte(f.seed), (1<<20)/len(f.seed))
				pos := len(data) - 11
				if outcome == "head" {
					pos = 0
				}
				if outcome == "near" {
					copy(data[pos:], "DEMO-12345x")
				} else {
					copy(data[pos:], "DEMO-123456")
				}
				b.Run(cfg.name+"/"+f.name+"/"+outcome, func(b *testing.B) {
					b.SetBytes(int64(len(data)))
					for b.Loop() {
						hit, err := e.ScanChunks(ctx, data)
						if err != nil || (hit == nil) != (outcome == "near") || (hit != nil && (int(hit.Start) != pos || int(hit.End) != pos+11)) {
							b.Fatal(hit, err)
						}
					}
				})
			}
		}
		e.Close()
	}
}

func bytesToPolicyWithoutRename(b *testing.B) string {
	b.Helper()
	var settings map[string]any
	if err := json.Unmarshal([]byte(policy), &settings); err != nil {
		b.Fatal(err)
	}
	delete(settings, "dlp_rename_tokens")
	raw, err := json.Marshal(settings)
	if err != nil {
		b.Fatal(err)
	}
	return string(raw)
}
