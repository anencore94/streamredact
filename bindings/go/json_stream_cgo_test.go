//go:build streamredact_native && cgo && (linux || darwin)

package streamredact

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"testing"
	"testing/iotest"
)

func jsonEngine(t *testing.T) *Engine {
	t.Helper()
	e, err := NewNative(context.Background(), []byte(`{"dlp_patterns":["DEMO-[0-9]{6}\\b"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	return e
}

func TestJSONStream(t *testing.T) {
	e := jsonEngine(t)
	input := `{"messages":[{"content":"DEMO\u002d123456","name":"DEMO-234567","role":"user"},{"role":"assistant","content":"DEMO-123456"}]}`
	want := `{"messages":[{"content":"\"","name":"\"","role":"user"},{"role":"assistant","content":"DEMO-123456"}]}`
	options := JSONOptions{Paths: []string{"$.messages[*].content", "$.messages[*].name"}, Replacement: `"`, When: &SiblingCondition{"role", "user", 128}}
	for _, r := range []io.Reader{iotest.OneByteReader(strings.NewReader(input)), iotest.DataErrReader(strings.NewReader(input))} {
		var output bytes.Buffer
		counts, err := e.RedactJSON(context.Background(), r, &output, options)
		if err != nil || output.String() != want || counts != (JSONReport{2, 2}) {
			t.Fatal(output.String(), counts, err)
		}
	}
	for _, bad := range []string{input[:len(input)-1], strings.Replace(input, "role", "other", 1), strings.Replace(input, `"role":"user"`, `"role":"user","role":"admin"`, 1)} {
		if _, err := e.RedactJSON(context.Background(), strings.NewReader(bad), io.Discard, options); !errors.Is(err, ErrInvalid) {
			t.Fatal(err)
		}
	}
	options.When.MaxObjectBytes = 20
	if _, err := e.RedactJSON(context.Background(), strings.NewReader(input), io.Discard, options); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
}

type jsonWriter func([]byte) (int, error)

func (f jsonWriter) Write(buf []byte) (int, error) { return f(buf) }

func TestJSONStreamFailure(t *testing.T) {
	e := jsonEngine(t)
	options := JSONOptions{Paths: []string{"$"}}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	run := func(w io.Writer) error {
		_, err := e.RedactJSON(ctx, strings.NewReader(`"DEMO-123456"`), w, options)
		return err
	}
	calls := 0
	if err := run(jsonWriter(func(b []byte) (int, error) { calls++; return 0, io.ErrClosedPipe })); err != io.ErrClosedPipe || calls != 1 {
		t.Fatal(err, calls)
	}
	if err := run(jsonWriter(func(b []byte) (int, error) { return 0, nil })); err != io.ErrShortWrite {
		t.Fatal(err)
	}
	if _, err := e.RedactJSON(ctx, iotest.ErrReader(io.ErrUnexpectedEOF), io.Discard, options); err != io.ErrUnexpectedEOF {
		t.Fatal(err)
	}
	if err := run(io.Discard); err != nil {
		t.Fatal(err)
	}
	cancel()
	if err := run(io.Discard); err != context.Canceled {
		t.Fatal(err)
	}
}

func TestJSONStreamEarlyOutputAndClose(t *testing.T) {
	e := jsonEngine(t)
	input := strings.NewReader(`"` + strings.Repeat("a", 65536) + `"`)
	first := true
	_, err := e.RedactJSON(context.Background(), input, jsonWriter(func(b []byte) (int, error) {
		if first {
			first = false
			if input.Len() == 0 {
				return 0, io.ErrUnexpectedEOF
			}
			e.Close()
		}
		return len(b), nil
	}), JSONOptions{Paths: []string{"$"}})
	if first || err != ErrUnavailable {
		t.Fatal(err)
	}
}

func TestJSONStreamRejectsUnsupportedPolicy(t *testing.T) {
	e, err := NewNative(context.Background(), []byte(policy), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	var out bytes.Buffer
	if _, err = e.RedactJSON(context.Background(), strings.NewReader(`"DEMO-123456"`), &out, JSONOptions{Paths: []string{"$"}}); err != ErrInvalid || out.Len() != 0 {
		t.Fatal(err)
	}
}

func TestMaskTextBorrowedSpans(t *testing.T) {
	ctx := context.Background()
	e, err := NewNative(ctx, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	gap := strings.Repeat("한🙂", 1<<16)
	for _, input := range []string{gap + "DEMO-123456", "DEMO-123456" + gap, gap + "DEMO-123456" + gap + "DEMO-123456" + gap} {
		got, count, err := e.MaskText(ctx, input)
		if err != nil || count != uint64(strings.Count(input, "DEMO-123456")) || got != strings.ReplaceAll(input, "DEMO-123456", "[REDACTED]") {
			t.Fatalf("incorrect borrowed span replacement: count=%d, err=%v", count, err)
		}
	}
}

func TestMaskText(t *testing.T) {
	ctx := context.Background()
	e, err := NewNative(ctx, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}\\b","abc","bcdef"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	opts := JSONOptions{Paths: []string{"$"}, Replacement: "[REDACTED]"}
	for _, size := range []int{0, 1, 16380, 65531, 1048576} {
		for _, tail := range []string{"", "DEMO-1234567", "abcdef", "DEMO-123456\n한글🙂\"\\<>", strings.Repeat("abc ", 1000)} {
			input := strings.Repeat(" ", size) + tail
			doc, _ := json.Marshal(input)
			var out bytes.Buffer
			report, err := e.RedactJSON(ctx, bytes.NewReader(doc), &out, opts)
			var expected string
			if err != nil || json.Unmarshal(out.Bytes(), &expected) != nil {
				t.Fatal("invalid oracle", err)
			}
			got, count, err := e.MaskText(ctx, input)
			if err != nil || got != expected || count != report.Replacements {
				t.Fatalf("size=%d, tail bytes=%d, got count=%d want=%d err=%v", size, len(tail), count, report.Replacements, err)
			}
		}
	}
	canceled, cancel := context.WithCancel(ctx)
	cancel()
	if out, n, err := e.MaskText(canceled, "abc"); err != context.Canceled || out != "" || n != 0 {
		t.Fatal("cancellation")
	}
	for _, bad := range []string{"abc\xff", strings.Repeat("abc", MaxFieldBytes/10+1)} {
		if out, n, err := e.MaskText(ctx, bad); err != ErrInvalid || out != "" || n != 0 {
			t.Fatal("invalid input or expanded result not withheld", err)
		}
	}
	e.Close()
	if out, n, err := e.MaskText(ctx, "abc"); err != ErrUnavailable || out != "" || n != 0 {
		t.Fatal("closed engine")
	}
}
