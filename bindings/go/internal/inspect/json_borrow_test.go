//go:build go1.27 && goexperiment.jsonv2

package inspect

import (
	"bytes"
	"testing"
)

// This is a storage contract, independent of CPU speed or Go heap sampling.
// Decode two values back to back without retaining either token across reads.
func TestJSONBorrowedStorage(t *testing.T) {
	doc := []byte(`["` + string(bytes.Repeat([]byte("x"), 1<<20)) + `",-12.30e+5,"a\nb","\u0061"]`)
	d := NewTokens(doc)
	if k, _, err := d.next(); k != '[' || err != nil {
		t.Fatal(k, err)
	}
	if k, data, err := d.next(); k != '"' || err != nil || len(data) != 1<<20 || &data[0] != &doc[2] {
		t.Fatal("plain string was copied")
	}
	if k, data, err := d.next(); k != '0' || err != nil || string(data) != "-12.30e+5" || &data[0] != &doc[(1<<20)+4] {
		t.Fatal("number was copied or reformatted")
	}
	for _, want := range []string{"a\nb", "a"} {
		if k, data, err := d.next(); k != '"' || err != nil || string(data) != want {
			t.Fatal("escape decoding failed")
		}
	}
}

func TestSingleStringTokenParity(t *testing.T) {
	payload := string(bytes.Repeat([]byte("한글🙂 "), 1024))
	for _, raw := range []string{`["` + payload + `"]`, `{"":"` + payload + `"}`, `{"x":"` + payload + `"}`} {
		doc := []byte(raw)
		got, want := NewTokens(doc), CompatTokens(doc)
		if _, ok := got.(*stringTokens); !ok {
			t.Fatal("unexpected general decoder")
		}
		for i := 0; i < 6; i++ {
			k, a, err := got.next()
			wk, b, we := want.next()
			if k != wk || err != we || !bytes.Equal(a, b) {
				t.Fatalf("token %d parity", i)
			}
			if err != nil {
				break
			}
			if k != '}' && k != ']' && got.more() != want.more() {
				t.Fatalf("more at token %d", i)
			}
		}
	}
	for _, raw := range []string{`{"x":"` + payload + `"]`, `["` + payload + "\n" + `"]`, `["` + payload + `\u0036"]`, `x"` + payload + `"]`} {
		if _, ok := NewTokens([]byte(raw)).(*stringTokens); ok {
			t.Fatal("invalid shortcut")
		}
	}
}
