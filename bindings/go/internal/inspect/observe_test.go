package inspect

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"testing"
)

func TestOuterValuesOnly(t *testing.T) {
	for _, decode := range []func([]byte) Tokens{CompatTokens, NewTokens} {
		var seen []string
		nested := false
		state := State{Context: context.Background(), Decode: decode, Bytes: 2 * MaxBytes, Values: MaxValues,
			Scan: func(field []byte) error {
				if string(field) == "secret" {
					nested = true
				}
				return nil
			},
			Observe: func(depth int, key string, kind byte, data []byte) error {
				seen = append(seen, fmt.Sprintf("%d/%s/%c", depth, key, kind))
				return nil
			}}
		input := []byte(`{"p\u0061rams":{"items":["{\"id\":\"secret\"}"]},"id":1}`)
		if err := state.Document(input, 0); err != nil {
			t.Fatal(err)
		}
		want := []string{"0//{", "1/params/{", "2/items/[", "3//\"", "1/id/0"}
		if !nested || !slices.Equal(seen, want) {
			t.Fatalf("nested policy scan=%t envelope=%q", nested, seen)
		}
		denied := errors.New("reject")
		state.Observe = func(int, string, byte, []byte) error { return denied }
		if !errors.Is(state.Document(input, 0), denied) {
			t.Fatal("observer denial lost")
		}
	}
}
