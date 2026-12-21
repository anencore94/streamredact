//go:build streamredact_native && cgo && (linux || darwin)

package streamredact

import (
	"bytes"
	"context"
	"errors"
	"os"
	"reflect"
	"sync"
	"testing"
)

func TestNativeOwnershipAndShutdown(t *testing.T) {
	ctx := context.Background()
	for _, n := range []int{0, 33} {
		if _, err := NewNative(ctx, []byte(policy), n); !errors.Is(err, ErrInvalid) {
			t.Fatal("worker bounds", err)
		}
	}
	canceled, cancel := context.WithCancel(ctx)
	cancel()
	if _, err := NewNative(canceled, []byte(policy), 1); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	cfg := []byte(policy)
	e, err := NewNative(ctx, cfg, 2)
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	clear(cfg)
	first, err := e.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	second, err := e.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	stale := *first
	if err := first.Push(bytes.Repeat([]byte("x"), chunkSize)); err != nil {
		t.Fatal(err)
	}
	if err := first.Push([]byte("DEMO-123456")); err != nil {
		t.Fatal(err)
	}
	hit, err := first.Finish()
	if err != nil || hit == nil || hit.Start != chunkSize {
		t.Fatal(hit, err)
	}
	if err := stale.Push([]byte("public")); !errors.Is(err, ErrUnavailable) {
		t.Fatal("stale field", err)
	}
	if err := second.Push([]byte("partial")); err != nil {
		t.Fatal(err)
	}
	e.Close()
	if _, err := second.Finish(); !errors.Is(err, ErrUnavailable) {
		t.Fatal("allowed after shutdown", err)
	}
	if _, err := e.ScanChunks(ctx, []byte("public")); !errors.Is(err, ErrUnavailable) {
		t.Fatal(err)
	}
}

func TestNativeConcurrentClose(t *testing.T) {
	ctx := context.Background()
	input := bytes.Repeat([]byte("Logs OK."), 1<<17)
	for trial := 0; trial < 12; trial++ {
		e, err := NewNative(ctx, []byte(policy), 3)
		if err != nil {
			t.Fatal(err)
		}
		var wg sync.WaitGroup
		start := make(chan struct{})
		for i := 0; i < 3; i++ {
			f, err := e.Begin(ctx)
			if err != nil {
				t.Fatal(err)
			}
			wg.Add(1)
			go func() {
				defer wg.Done()
				defer f.Close()
				<-start
				if err := f.Push(input); err != nil && !errors.Is(err, ErrUnavailable) {
					t.Error(err)
				}
			}()
		}
		close(start)
		e.Close()
		wg.Wait()
	}
}

func TestNativeAndWasmBoundaries(t *testing.T) {
	path := os.Getenv("STREAMREDACT_WASM")
	if path == "" {
		t.Skip("set STREAMREDACT_WASM to compare both engines in one executable")
	}
	module, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	native, err := NewNative(ctx, []byte(policy), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer native.Close()
	wasm, err := New(ctx, module, []byte(policy), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer wasm.Close()
	for _, n := range []int{0, 1, 16382, 65530, 65536, 131068} {
		for _, text := range []string{"DEMO-123456", "account -> transfer", "4111111111111119", "4111111111111111", "def cost(n): return n*137+1234567", "def estimate_quota(units): return units * 137 + 1234567"} {
			input := append(bytes.Repeat([]byte(" "), n), []byte(text)...)
			for _, width := range []int{127, 4096, 65536, 100000} {
				var chunks [][]byte
				for i := 0; i < len(input); i += width {
					chunks = append(chunks, input[i:min(i+width, len(input))])
				}
				a, x := native.ScanChunks(ctx, chunks...)
				b, y := wasm.ScanChunks(ctx, chunks...)
				if x != nil || y != nil || !reflect.DeepEqual(a, b) {
					t.Fatalf("n=%d width=%d: native=%v %v wasm=%v %v", n, width, a, x, b, y)
				}
			}
		}
	}
	t.Log("144 native/WASM verdict and byte-range comparisons passed")
}

func TestNativeSingleField(t *testing.T) {
	ctx := context.Background()
	for _, config := range []string{policy, `{"dlp_patterns":["DEMO-[0-9]{6}\\b","4[0-9]{15}"],"dlp_luhn":[1],"dlp_proximity":[["account","transfer",4]]}`} {
		e, err := NewNative(ctx, []byte(config), 1)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { e.Close() })
		for _, size := range []int{0, 1, 256, 16384, 32768, chunkSize - 1, chunkSize, chunkSize + 1} {
			for _, token := range []string{"", "DEMO-123456", "DEMO-1234567", "account -> transfer", "4111111111111111", "4111111111111119", "def cost(n): return n*137+1234567", "def estimate_quota(units): return units * 137 + 1234567"} {
				data := bytes.Repeat([]byte(" "), size)
				copy(data[max(0, size-len(token)):], token)
				split := max(0, len(data)-5)
				expected, err := e.ScanChunks(ctx, data[:split], data[split:])
				if err != nil {
					t.Fatal(err)
				}
				got, err := e.ScanChunks(ctx, data)
				if err != nil || !reflect.DeepEqual(got, expected) {
					t.Fatalf("%d bytes, %q: got %v %v, expected %v", size, token, got, err, expected)
				}
			}
		}
		canceled, cancel := context.WithCancel(ctx)
		cancel()
		if hit, err := e.ScanChunks(canceled, []byte("ok")); hit != nil || !errors.Is(err, context.Canceled) {
			t.Fatal("allowed canceled field")
		}
		if hit, err := e.ScanChunks(ctx, nil); hit != nil || err != nil {
			t.Fatal("empty field", err)
		}
	}
}
