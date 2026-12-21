package inspect

import (
	"bytes"
	"context"
	"encoding/json"
	"testing"
)

func checkContainer(t *testing.T, b []byte) {
	t.Helper()
	data := b
	b = bytes.TrimSpace(b)
	want := len(b) > 0 && (b[0] == '{' || b[0] == '[') && json.Valid(b)
	got := Container(data)
	if (got != nil) != want || (want && !bytes.Equal(got, b)) {
		t.Fatalf("len=%d prefix=%q: got %t want %t", len(b), b[:min(24, len(b))], got != nil, want)
	}
}

func TestValidContainer(t *testing.T) {
	for _, n := range []int{0, 1, 4087, 4088, 4095, 4096, 8192} {
		body := bytes.Repeat([]byte("x"), n)
		for _, pair := range [][2]string{
			{`{"a":"`, `"}`}, {`["`, `"]`}, {`{"":"`, `"}`}, {`{"a":"`, `"} trailing`},
			{`{"a":"`, `"]`}, {`{"a":"`, `","a":0}`}, {`{"a":"`, `","b":"\\u0036"}`},
			{`{"a":"`, `\\u00"}`}, {`{"a":"`, `\\""}`}, {`{"a":"`, `\u0061"}`},
			{`{"a":"`, `"} `}, {`{"a": "`, `"}`}, {`{"\\":"`, `"}`}, {`"`, `"`},
		} {
			checkContainer(t, []byte(pair[0]+string(body)+pair[1]))
		}
	}
	doc := []byte(`{"a":"` + string(bytes.Repeat([]byte(" "), 4097)) + `"}`)
	for _, pos := range []int{0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, len(doc) - 3, len(doc) - 2, len(doc) - 1} {
		old := doc[pos]
		for c := 0; c < 256; c++ {
			doc[pos] = byte(c)
			checkContainer(t, doc)
		}
		doc[pos] = old
	}
}

func FuzzValidContainer(f *testing.F) {
	for _, s := range []string{"", "한글", "\x00", "\\\"", "\n", `","b":"`, `\ud800`, "\xff"} {
		f.Add([]byte(s))
	}
	padding := bytes.Repeat([]byte("a"), 4096)
	f.Fuzz(func(t *testing.T, data []byte) {
		if len(data) > 8192 {
			return
		}
		checkContainer(t, data)
		for _, p := range []string{`["`, `{"k":"`, `{"` + string(data) + `":"`} {
			end := `"}`
			if p[0] == '[' {
				end = `"]`
			}
			checkContainer(t, []byte(p+string(padding)+string(data)+end))
		}
	})
}

func TestPlainContainerScansEveryField(t *testing.T) {
	payload := bytes.Repeat([]byte("x"), 65536)
	for _, key := range []string{"", "field"} {
		raw := []byte(`{"` + key + `":"` + string(payload) + `"}`)
		expected := [][]byte{raw, []byte(key), payload}
		s := State{Context: context.Background(), Decode: NewTokens, Bytes: len(raw), Values: 2, Scan: func(b []byte) error {
			if len(expected) == 0 || !bytes.Equal(b, expected[0]) {
				t.Fatalf("unexpected scan of %d bytes", len(b))
			}
			expected = expected[1:]
			return nil
		}}
		if err := s.String(raw, 0); err != nil || len(expected) != 0 || s.Bytes != 0 || s.Values != 0 {
			t.Fatalf("unexpected error %v, remaining %d scans, %d bytes, %d values", err, len(expected), s.Bytes, s.Values)
		}
	}
}
