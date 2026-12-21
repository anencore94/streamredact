// Package streamredact runs the Rust scanner locally. New uses isolated WASM
// instances. NewNative opts into a statically linked Rust engine via cgo.
package streamredact

import (
	"context"
	"errors"
	"sync"

	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
	"github.com/tetratelabs/wazero"
	"github.com/tetratelabs/wazero/api"
)

var (
	ErrBlocked     = errors.New("blocked by DLP policy")
	ErrInvalid     = inspect.ErrInvalid
	ErrUnavailable = errors.New("DLP scanner unavailable")
)

const (
	chunkSize     = 65536
	MaxFieldBytes = inspect.MaxBytes
)

// Hit refers to the original field's byte offsets. End is exclusive.
// Family is 0 for regex/proximity, 1 for code and 2 for consistent renames.
type Hit struct{ Family, Rule, Start, End int }

// Engine gives each active field an exclusive worker. Construct once at
// startup with a trusted policy. Close the engine when the application stops.
type Engine struct {
	runtime  wazero.Runtime
	compiled wazero.CompiledModule
	policy   []byte
	pool     chan *worker
	done     chan struct{}
	once     sync.Once
	native   []nativeWorker
}

// Implemented only by the optional tagged build. Never choose a backend
// from request data or retry a failed scan on the other backend.
type nativeWorker interface {
	single([]byte) (*Hit, error)
	begin() error
	push(context.Context, []byte) error
	finish() (*Hit, error)
	reset()
	close()
}

type worker struct {
	native                      nativeWorker
	module                      api.Module
	offset                      uint32
	begin, push, finish, result api.Function
}

func call(ctx context.Context, fn api.Function, args ...uint64) (int, error) {
	if fn == nil {
		return 0, ErrUnavailable
	}
	out, err := fn.Call(ctx, args...)
	if err != nil || len(out) != 1 {
		if ctx.Err() != nil {
			return 0, ctx.Err()
		}
		return 0, ErrUnavailable
	}
	return int(int32(out[0])), nil
}

// New validates policy and eagerly initializes workers. Each worker is capped
// at 64 MiB of WASM linear memory. Limit concurrency according to the host budget.
func New(ctx context.Context, wasm, policy []byte, workers int) (*Engine, error) {
	if workers < 1 || workers > 32 || len(policy) == 0 || len(policy) > chunkSize {
		return nil, ErrInvalid
	}
	r := wazero.NewRuntimeWithConfig(ctx, wazero.NewRuntimeConfig().WithMemoryLimitPages(1024).WithCloseOnContextDone(true))
	compiled, err := r.CompileModule(ctx, wasm)
	if err != nil {
		r.Close(context.Background())
		return nil, ErrUnavailable
	}
	e := &Engine{runtime: r, compiled: compiled, policy: append([]byte(nil), policy...), pool: make(chan *worker, workers), done: make(chan struct{})}
	for i := 0; i < workers; i++ {
		w, err := e.worker(ctx)
		if err != nil {
			e.Close()
			return nil, err
		}
		e.pool <- w
	}
	return e, nil
}

func (e *Engine) worker(ctx context.Context) (*worker, error) {
	m, err := e.runtime.InstantiateModule(ctx, e.compiled, wazero.NewModuleConfig().WithName(""))
	if err != nil {
		return nil, ErrUnavailable
	}
	ok := false
	defer func() {
		if !ok {
			m.Close(context.Background())
		}
	}()
	v, err := call(ctx, m.ExportedFunction("dlp_version"))
	if err != nil || v != 1 || m.ExportedMemory("memory") == nil {
		return nil, ErrUnavailable
	}
	ptr, err := call(ctx, m.ExportedFunction("dlp_buffer"))
	if err != nil || ptr < 0 || !m.Memory().Write(uint32(ptr), e.policy) {
		return nil, ErrUnavailable
	}
	status, err := call(ctx, m.ExportedFunction("dlp_configure"), uint64(len(e.policy)))
	if err != nil {
		return nil, err
	}
	if status != 0 {
		return nil, ErrInvalid
	}
	w := &worker{module: m, offset: uint32(ptr), begin: m.ExportedFunction("dlp_begin"), push: m.ExportedFunction("dlp_push"), finish: m.ExportedFunction("dlp_finish"), result: m.ExportedFunction("dlp_result")}
	if w.begin == nil || w.push == nil || w.finish == nil || w.result == nil {
		return nil, ErrUnavailable
	}
	ok = true
	return w, nil
}

// Close stops new work. Call after all callers have finished.
func (e *Engine) Close() error {
	var err error
	e.once.Do(func() {
		close(e.done)
		if e.runtime != nil {
			err = e.runtime.Close(context.Background())
		}
		for _, w := range e.native {
			w.close()
		}
	})
	return err
}

// Field belongs to one goroutine. Always defer Close immediately after Begin.
type Field struct{ *fieldState }

// Copies of a Field share its lease, so a stale copy cannot return a
// previously released worker to the pool a second time.
type fieldState struct {
	ctx     context.Context
	engine  *Engine
	worker  *worker
	length  int
	pending int
}

// Begin waits for a worker until the context expires or the engine is closed.
func (e *Engine) Begin(ctx context.Context) (*Field, error) {
	if e == nil || e.pool == nil {
		return nil, ErrUnavailable
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	var w *worker
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-e.done:
		return nil, ErrUnavailable
	case w = <-e.pool:
	}
	if w == nil {
		var err error
		w, err = e.worker(ctx)
		if err != nil {
			e.pool <- nil
			return nil, err
		}
	}
	f := &Field{&fieldState{ctx: ctx, engine: e, worker: w}}
	if w.native != nil {
		if err := w.native.begin(); err != nil {
			return nil, f.discard(err)
		}
		if err := ctx.Err(); err != nil {
			return nil, f.discard(err)
		}
		return f, nil
	}
	v, err := call(ctx, w.begin)
	if err != nil || v != 0 {
		return nil, f.discard(err)
	}
	return f, nil
}

func (f *Field) discard(err error) error {
	if f.worker != nil {
		w := f.worker
		f.worker = nil
		if w.native != nil {
			w.native.reset()
			f.engine.pool <- w
		} else {
			w.module.Close(context.Background())
			f.engine.pool <- nil // replace a trapped or cancelled instance on the next borrow
		}
	}
	if err != nil {
		return err
	}
	return ErrUnavailable
}

// Push stages bytes. Only a successful Finish can authorize release.
func (f *Field) Push(data []byte) error {
	if f == nil || f.fieldState == nil || f.worker == nil {
		return ErrUnavailable
	}
	if len(data) > MaxFieldBytes-f.length {
		return f.discard(ErrInvalid)
	}
	if f.ctx.Err() != nil {
		return f.discard(f.ctx.Err())
	}
	f.length += len(data)
	if f.worker.native != nil {
		if err := f.worker.native.push(f.ctx, data); err != nil {
			return f.discard(err)
		}
		return nil
	}
	for len(data) > 0 {
		// Copy immediately into the exclusive module's staging area. Coalesce
		// small reads without retaining the caller's slice or a second buffer.
		size := min(len(data), chunkSize-f.pending)
		if !f.worker.module.Memory().Write(f.worker.offset+uint32(f.pending), data[:size]) {
			return f.discard(nil)
		}
		f.pending += size
		data = data[size:]
		if f.pending == chunkSize {
			if err := f.flush(); err != nil {
				return err
			}
		}
	}
	return nil
}

func (f *Field) flush() error {
	v, err := call(f.ctx, f.worker.push, uint64(f.pending))
	if err != nil || v != 0 {
		return f.discard(err)
	}
	f.pending = 0
	return nil
}

// Finish ends a field and releases its worker. A nil hit and nil error allow the field.
func (f *Field) Finish() (*Hit, error) {
	if f == nil || f.fieldState == nil || f.worker == nil {
		return nil, ErrUnavailable
	}
	if f.ctx.Err() != nil {
		return nil, f.discard(f.ctx.Err())
	}
	if w := f.worker; w.native != nil {
		hit, err := w.native.finish()
		if err != nil {
			return nil, f.discard(err)
		}
		if err := f.ctx.Err(); err != nil {
			return nil, f.discard(err)
		}
		if invalidHit(hit, f.length) {
			return nil, f.discard(nil)
		}
		f.worker = nil
		f.engine.pool <- w
		return hit, nil
	}
	if f.pending != 0 {
		if err := f.flush(); err != nil {
			return nil, err
		}
	}
	w := f.worker
	v, err := call(f.ctx, w.finish)
	if err != nil || (v != 0 && v != 1) {
		return nil, f.discard(err)
	}
	var hit *Hit
	if v == 1 {
		var m [4]int
		for i := range m {
			m[i], err = call(f.ctx, w.result, uint64(i))
			if err != nil || m[i] < 0 {
				return nil, f.discard(err)
			}
		}
		if m[0] > 2 || m[2] >= m[3] || m[3] > f.length {
			return nil, f.discard(nil)
		}
		hit = &Hit{m[0], m[1], m[2], m[3]}
	}
	f.worker = nil
	f.engine.pool <- w
	return hit, nil
}

// Close abandons an incomplete field without authorizing it. Safe after Finish.
func (f *Field) Close() error {
	if f == nil || f.fieldState == nil || f.worker == nil {
		return nil
	}
	_, err := f.Finish()
	return err
}

func invalidHit(hit *Hit, length int) bool {
	return hit != nil && (hit.Family < 0 || hit.Family > 2 || hit.Rule < 0 || hit.Start < 0 || hit.Start >= hit.End || hit.End > length)
}

func (e *Engine) single(ctx context.Context, data []byte) (*Hit, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	var w *worker
	select {
	case <-ctx.Done():
		return nil, ctx.Err()
	case <-e.done:
		return nil, ErrUnavailable
	case w = <-e.pool:
	}
	defer func() { e.pool <- w }()
	hit, err := w.native.single(data)
	if err != nil {
		return nil, err
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if invalidHit(hit, len(data)) {
		return nil, ErrUnavailable
	}
	return hit, nil
}

// ScanChunks treats all chunks as one logical field.
func (e *Engine) ScanChunks(ctx context.Context, chunks ...[]byte) (*Hit, error) {
	// Large cancelable fields retain the 64 KiB cancellation checkpoints.
	// Without a Done channel the caller can lend the whole field at once.
	if e != nil && len(e.native) > 0 && len(chunks) == 1 && len(chunks[0]) <= MaxFieldBytes &&
		(len(chunks[0]) <= chunkSize || ctx.Done() == nil) {
		return e.single(ctx, chunks[0])
	}
	f, err := e.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	for _, chunk := range chunks {
		if err := f.Push(chunk); err != nil {
			return nil, err
		}
	}
	return f.Finish()
}
