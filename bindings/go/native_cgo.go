//go:build streamredact_native && cgo && (linux || darwin)

package streamredact

/*
#cgo LDFLAGS: ${SRCDIR}/lib/libstreamredact_go.a
#cgo darwin LDFLAGS: -lm
#cgo linux LDFLAGS: -ldl -lpthread -lm -lrt -lutil
#include <stdint.h>
#include <stddef.h>
typedef struct sdlp_worker sdlp_worker;
typedef struct {
    int32_t status;
    uint32_t family, rule, start, end;
} sdlp_verdict;
sdlp_worker *sdlp_v1_new(const uint8_t *, size_t);
sdlp_worker *sdlp_v1_clone(const sdlp_worker *);
int32_t sdlp_v1_begin(sdlp_worker *);
int32_t sdlp_v1_push(sdlp_worker *, const uint8_t *, size_t);
sdlp_verdict sdlp_v1_complete(const sdlp_worker *, const uint8_t *, size_t);
sdlp_verdict sdlp_v1_finish(sdlp_worker *);
void sdlp_v1_reset(sdlp_worker *);
void sdlp_v1_free(sdlp_worker *);
*/
import "C"

import (
	"context"
	"sync"
	"unsafe"
)

// NewNative compiles one trusted policy shared by 1–32 independent workers.
// The application must Close the engine. The native library executes in the
// host process without the WASM sandbox or its linear memory cap.
func NewNative(ctx context.Context, policy []byte, workers int) (*Engine, error) {
	if workers < 1 || workers > 32 || len(policy) == 0 || len(policy) > chunkSize {
		return nil, ErrInvalid
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	e := &Engine{pool: make(chan *worker, workers), done: make(chan struct{})}
	var first *C.sdlp_worker
	for i := 0; i < workers; i++ {
		var handle *C.sdlp_worker
		if i == 0 {
			first = C.sdlp_v1_new((*C.uint8_t)(unsafe.Pointer(unsafe.SliceData(policy))), C.size_t(len(policy)))
			if first == nil {
				return nil, ErrInvalid
			}
			handle = first
		} else {
			handle = C.sdlp_v1_clone(first)
			if handle == nil {
				e.Close()
				return nil, ErrUnavailable
			}
		}
		w := &rustWorker{handle: handle}
		e.native = append(e.native, w)
		e.pool <- &worker{native: w}
		if err := ctx.Err(); err != nil {
			e.Close()
			return nil, err
		}
	}
	return e, nil
}

// A field owns the worker until Finish or cancellation. A per-worker lock
// protects its Rust allocation if the application shuts down during a call.
type rustWorker struct {
	mu      sync.Mutex
	handle  *C.sdlp_worker
	scratch []byte
}

func (w *rustWorker) begin() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.handle == nil || C.sdlp_v1_begin(w.handle) != 0 {
		return ErrUnavailable
	}
	return nil
}

// lend passes only pointer-free bytes. The Rust call consumes this slice
// synchronously and keeps no Go pointer after it returns.
func (w *rustWorker) lend(data []byte) error {
	if C.sdlp_v1_push(w.handle, (*C.uint8_t)(unsafe.Pointer(unsafe.SliceData(data))), C.size_t(len(data))) != 0 {
		return ErrUnavailable
	}
	return nil
}

func (w *rustWorker) flush() error {
	if len(w.scratch) == 0 {
		return nil
	}
	err := w.lend(w.scratch)
	clear(w.scratch)
	w.scratch = w.scratch[:0]
	return err
}

func (w *rustWorker) push(ctx context.Context, data []byte) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.handle == nil {
		return ErrUnavailable
	}
	for len(data) > 0 {
		if err := ctx.Err(); err != nil {
			return err
		}
		// Large reads go directly to Rust. Batch short reads in one bounded
		// reusable buffer to amortize cgo calls without retaining caller data.
		if len(w.scratch) == 0 && len(data) >= chunkSize {
			if err := w.lend(data[:chunkSize]); err != nil {
				return err
			}
			data = data[chunkSize:]
			continue
		}
		if w.scratch == nil {
			w.scratch = make([]byte, 0, chunkSize)
		}
		n := min(len(data), chunkSize-len(w.scratch))
		w.scratch = append(w.scratch, data[:n]...)
		data = data[n:]
		if len(w.scratch) == chunkSize {
			if err := w.flush(); err != nil {
				return err
			}
		}
	}
	return ctx.Err()
}

func (w *rustWorker) finish() (*Hit, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.handle == nil {
		return nil, ErrUnavailable
	}
	if err := w.flush(); err != nil {
		return nil, err
	}
	return unpack(C.sdlp_v1_finish(w.handle))
}

func (w *rustWorker) single(data []byte) (*Hit, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.handle == nil || len(w.scratch) != 0 {
		return nil, ErrUnavailable
	}
	return unpack(C.sdlp_v1_complete(w.handle, (*C.uint8_t)(unsafe.Pointer(unsafe.SliceData(data))), C.size_t(len(data))))
}

func unpack(v C.sdlp_verdict) (*Hit, error) {
	switch v.status {
	case 0:
		return nil, nil
	case 1:
		return &Hit{int(v.family), int(v.rule), int(v.start), int(v.end)}, nil
	default:
		return nil, ErrUnavailable
	}
}

func (w *rustWorker) reset() {
	w.mu.Lock()
	defer w.mu.Unlock()
	clear(w.scratch)
	w.scratch = w.scratch[:0]
	if w.handle != nil {
		C.sdlp_v1_reset(w.handle)
	}
}

func (w *rustWorker) close() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.handle != nil {
		clear(w.scratch)
		w.scratch = nil
		C.sdlp_v1_free(w.handle)
		w.handle = nil
	}
}
