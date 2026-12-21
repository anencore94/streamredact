package streamredact

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
)

func TestJSONToolResults(t *testing.T) {
	e := newEngine(t, 1)
	ctx := context.Background()
	for _, tc := range []struct {
		doc  string
		want error
	}{
		{`{"msg":"한글🙂","arguments":"{\"path\":\"README.md\"}","ok":[null,true,false]}`, nil},
		{`{"x":"DEMO-","y":"123456","x2":"[not a document"}`, nil},
		{`{"\u0061":"\ud800","b":"\ud83d\ude00","c":"\\u0031"}`, nil},
		{`{"x":"{\"a\":\"public\",\"b\":\"DEMO-\\u003123456\"}"}`, ErrBlocked},
		{`{"x":"[\n{\"k\":\"DEMO-\\u003123456\"}\n]"}`, ErrBlocked},
		{`{"DEMO-\u003123456":false}`, ErrBlocked},
		{`{"a":"public","\u0061":null}`, ErrInvalid},
		{`{"\ud800":0,"\ufffd":1}`, ErrInvalid},
		{`{"x":"{\"a\":0,\"\\u0061\":1}"}`, ErrInvalid},
		{`{"\u0061":1,"\u0062":2,"\u0061":3}`, ErrInvalid},
		{`{"a":"bad\escape"}`, ErrInvalid},
		{`["ok",]`, ErrInvalid},
		{`{"a":null} true`, ErrInvalid},
		{`{"x":1e+}`, ErrInvalid},
		{"\"\xff\"", ErrInvalid},
		{`{"content":"` + strings.Repeat("x", 1<<20) + `DEMO-\u003123456"}`, ErrBlocked},
	} {
		data := []byte(tc.doc)
		got := e.InspectJSON(ctx, data)
		if !errors.Is(got, tc.want) || !bytes.Equal(data, []byte(tc.doc)) {
			t.Fatalf("length %d: want %v, got %v or mutated input", len(data), tc.want, got)
		}
	}
	canceled, cancel := context.WithCancel(ctx)
	cancel()
	if !errors.Is(e.InspectJSON(canceled, []byte("null")), context.Canceled) {
		t.Fatal("accepted cancelled document")
	}
	// Borrowed bytes never live past the scan or contaminate a later document.
	data := []byte(`{"id":"DEMO-123456"}`)
	if !errors.Is(e.InspectJSON(ctx, data), ErrBlocked) {
		t.Fatal("missed first result")
	}
	copy(data, `{"id":"public text"}`)
	if err := e.InspectJSON(ctx, data); err != nil {
		t.Fatal(err)
	}
}

func TestJSONLexemes(t *testing.T) {
	ctx := context.Background()
	e, err := fixtureEngine(ctx, []byte(`{"dlp_patterns":["-0[.]50e[+]12","🙂","�"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	for _, s := range []string{`[-0.50e+12]`, `{"x":"\ud83d\ude42"}`, `{"x":"\ud800"}`} {
		if err := e.InspectJSON(ctx, []byte(s)); !errors.Is(err, ErrBlocked) {
			t.Fatalf("%s: %v", s, err)
		}
	}
}

func TestJSONLimits(t *testing.T) {
	e := newEngine(t, 1)
	check := func(doc []byte, want error) {
		t.Helper()
		if err := e.InspectJSON(context.Background(), doc); !errors.Is(err, want) {
			t.Fatalf("%d bytes: want %v, got %v", len(doc), want, err)
		}
	}
	for _, n := range []int{32, 33} {
		var want error
		if n > 32 {
			want = ErrInvalid
		}
		check([]byte(strings.Repeat("[", n)+"null"+strings.Repeat("]", n)), want)
	}
	check([]byte("["+strings.Repeat("null,", 65534)+"null]"), nil)
	check([]byte("["+strings.Repeat("null,", 65535)+"null]"), ErrInvalid)
	nested := []byte("[]")
	for i := 1; i <= 5; i++ {
		s, err := json.Marshal(string(nested))
		if err != nil {
			t.Fatal(err)
		}
		nested = append(append([]byte{'['}, s...), ']')
		if i == 4 {
			check(nested, nil)
		}
		if i == 5 {
			check(nested, ErrInvalid)
		}
	}
	doc := append(bytes.Repeat([]byte{' '}, MaxFieldBytes-4), "null"...)
	check(doc, nil)
	check(append(doc, ' '), ErrInvalid)
}

// Run the seed corpus with both Go hosts in CI. For generated cases, compare
// all decisions with encoding/json, including after reuse of decoded scratch.
func FuzzInspectJSON(f *testing.F) {
	e := newEngine(f, 1)
	for _, s := range []string{`null`, `{"x":0.5,"y":"x"}`, `["DEMO-123456"]`, `{"x":"{\"y\":\"DEMO-\\u003123456\"}"}`,
		`{"\u0061":0,"a":true}`, `[1,2,]`, `{"a":[[{}]],"x":"\ud800"}`, `{"\n":"\udc00"}`, `[4111111111111111]`} {
		f.Add([]byte(s))
	}
	f.Fuzz(func(t *testing.T, doc []byte) {
		if len(doc) > 8192 {
			t.Skip()
		}
		original := bytes.Clone(doc)
		got := e.InspectJSON(context.Background(), doc)
		want := e.inspectJSON(context.Background(), original, inspect.CompatTokens)
		if !bytes.Equal(original, doc) || !errors.Is(got, want) {
			t.Fatalf("want %v, got %v or mutated input", want, got)
		}
	})
}

func TestLargeEmbeddedContainers(t *testing.T) {
	e := newEngine(t, 1)
	pad := strings.Repeat("a", 65536)
	for _, tc := range []struct {
		field string
		want  error
	}{
		{`{"text":"` + pad + `"}`, nil},
		{`["` + pad + `"]`, nil},
		{`{"text":"` + pad + `DEMO-12345\u0036"}`, ErrBlocked},
		{`["` + pad + `DEMO-12345\u0036"]`, ErrBlocked},
		{`{"text":"` + pad + `","\u0074ext":true}`, ErrInvalid},
		{`{"text":"` + pad + `DEMO-12345\u0036"`, nil},
		{`{"text":"` + pad + "\n" + `DEMO-12345\u0036"}`, nil},
		{`{"text":"` + pad + `DEMO-123456`, ErrBlocked},
	} {
		doc, err := json.Marshal([]string{tc.field})
		if err != nil {
			t.Fatal(err)
		}
		if got := e.InspectJSON(context.Background(), doc); !errors.Is(got, tc.want) {
			t.Fatalf("tail %q got %v want %v", tc.field[len(tc.field)-25:], got, tc.want)
		}
	}
}
