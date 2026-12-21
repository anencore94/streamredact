//go:build streamredact_native && cgo && (linux || darwin)

package streamredact

/*
#include <stdint.h>
#include <stddef.h>
typedef struct sdlp_worker sdlp_worker;
typedef struct { int32_t status; uint64_t fields, replacements; } sdlp_json_report;
sdlp_worker *sdlp_v1_clone(const sdlp_worker *);
void sdlp_v1_free(sdlp_worker *);
extern intptr_t sdlpGoTransfer(uintptr_t,uint8_t *,size_t,int32_t);
sdlp_json_report sdlp_v1_json(const sdlp_worker *,const uint8_t *,size_t,uintptr_t,
    intptr_t (*)(uintptr_t,uint8_t *,size_t,int32_t));
sdlp_json_report sdlp_v1_mask_text(const sdlp_worker *,const uint8_t *,size_t,uintptr_t,
    intptr_t (*)(uintptr_t,uint8_t *,size_t,int32_t));
static inline sdlp_json_report runMask(sdlp_worker *w, const uint8_t *text, size_t len, uintptr_t h) {
    return sdlp_v1_mask_text(w,text,len,h,sdlpGoTransfer);
}
static inline sdlp_json_report runJSON(sdlp_worker *w, uint8_t *config, size_t len, uintptr_t h) {
    return sdlp_v1_json(w,config,len,h,sdlpGoTransfer);
}
*/
import "C"

import (
	"context"
	"encoding/json"
	"io"
	"runtime/cgo"
	"strings"
	"unicode/utf8"
	"unsafe"
)

type transfer struct {
	ctx  context.Context
	done <-chan struct{}
	src  io.Reader
	dst  io.Writer
	err  error
	eof  bool
}

func (t *transfer) check() error {
	if t.err != nil {
		return t.err
	}
	select {
	case <-t.done:
		return ErrUnavailable
	default:
		return t.ctx.Err()
	}
}

//export sdlpGoTransfer
func sdlpGoTransfer(h C.uintptr_t, p *C.uint8_t, length C.size_t, writing C.int32_t) (result C.intptr_t) {
	// Never unwind a Go callback through Rust. Neither endpoint may retain p.
	defer func() {
		if recover() != nil {
			result = -1
		}
	}()
	t := cgo.Handle(h).Value().(*transfer)
	if t.err = t.check(); t.err != nil {
		return -1
	}
	buf := unsafe.Slice((*byte)(unsafe.Pointer(p)), int(length))
	var n int
	if writing != 0 {
		n, t.err = t.dst.Write(buf)
		if t.err == nil && n != len(buf) {
			t.err = io.ErrShortWrite
		}
	} else {
		if t.eof {
			return 0
		}
		for retries := 0; retries < 100; retries++ {
			n, t.err = t.src.Read(buf)
			if n != 0 || t.err != nil {
				break
			}
			if t.err = t.check(); t.err != nil {
				break
			}
		}
		if t.err == io.EOF {
			t.eof = true
			t.err = nil
		} else if n == 0 && t.err == nil {
			t.err = io.ErrNoProgress
		}
		if n < 0 || n > len(buf) {
			t.err = ErrInvalid
		}
	}
	if t.err != nil {
		return -1
	}
	return C.intptr_t(n)
}

func (e *Engine) redactNativeJSON(ctx context.Context, src io.Reader, dst io.Writer, o JSONOptions) (JSONReport, error) {
	if len(o.Paths) == 0 || len(o.Paths) > 128 || !utf8.ValidString(o.Replacement) {
		return JSONReport{}, ErrInvalid
	}
	for _, path := range o.Paths {
		if !utf8.ValidString(path) {
			return JSONReport{}, ErrInvalid
		}
	}
	var when []any
	if c := o.When; c != nil {
		if c.MaxObjectBytes <= 0 || !utf8.ValidString(c.Key) || !utf8.ValidString(c.Value) {
			return JSONReport{}, ErrInvalid
		}
		when = []any{c.Key, c.Value, c.MaxObjectBytes}
	}
	config, err := json.Marshal(map[string]any{"paths": o.Paths, "replacement": o.Replacement, "when": when})
	if err != nil || len(config) > chunkSize {
		return JSONReport{}, ErrInvalid
	}
	return e.runTransfer(ctx, src, dst, config, "")
}

// MaskText replaces matching spans of a decoded UTF-8 field with [REDACTED].
// Only native pattern policies are supported. No partial output is returned.
// This method does not inspect embedded JSON or authorize a release.
func (e *Engine) MaskText(ctx context.Context, text string) (string, uint64, error) {
	if err := ctx.Err(); err != nil {
		return "", 0, err
	}
	if e == nil || len(e.native) == 0 {
		return "", 0, ErrUnavailable
	}
	if len(text) > MaxFieldBytes || !utf8.ValidString(text) {
		return "", 0, ErrInvalid
	}
	dst := &textSink{hint: len(text)}
	report, err := e.runTransfer(ctx, nil, dst, nil, text)
	if err != nil {
		return "", 0, err
	}
	if report.Replacements == 0 {
		return text, 0, nil
	}
	result := dst.String()
	if !utf8.ValidString(result) {
		return "", 0, ErrInvalid
	}
	return result, report.Replacements, nil
}

type textSink struct {
	strings.Builder
	hint int
}

func (s *textSink) Write(data []byte) (int, error) {
	if len(data) > MaxFieldBytes-s.Len() {
		return 0, ErrInvalid
	}
	if s.Len() == 0 {
		s.Grow(s.hint)
	}
	return s.Builder.Write(data)
}

func (e *Engine) runTransfer(ctx context.Context, src io.Reader, dst io.Writer, config []byte, text string) (JSONReport, error) {
	// Lease a slot, but never hold its mutex while calling user code. The clone
	// keeps the policy alive if Close runs during a read or write.
	var slot *worker
	select {
	case <-ctx.Done():
		return JSONReport{}, ctx.Err()
	case <-e.done:
		return JSONReport{}, ErrUnavailable
	case slot = <-e.pool:
	}
	defer func() { e.pool <- slot }()
	w, ok := slot.native.(*rustWorker)
	if !ok {
		return JSONReport{}, ErrUnavailable
	}
	w.mu.Lock()
	clone := C.sdlp_v1_clone(w.handle)
	w.mu.Unlock()
	if clone == nil {
		return JSONReport{}, ErrUnavailable
	}
	defer C.sdlp_v1_free(clone)
	t := &transfer{ctx: ctx, done: e.done, src: src, dst: dst}
	h := cgo.NewHandle(t)
	defer h.Delete()
	var report C.sdlp_json_report
	if config == nil {
		report = C.runMask(clone, (*C.uint8_t)(unsafe.Pointer(unsafe.StringData(text))), C.size_t(len(text)), C.uintptr_t(h))
	} else {
		report = C.runJSON(clone, (*C.uint8_t)(unsafe.Pointer(&config[0])), C.size_t(len(config)), C.uintptr_t(h))
	}
	if err := t.check(); err != nil {
		return JSONReport{}, err
	}
	if report.status == 1 {
		return JSONReport{}, ErrInvalid
	}
	if report.status != 0 {
		return JSONReport{}, ErrUnavailable
	}
	return JSONReport{uint64(report.fields), uint64(report.replacements)}, nil
}
