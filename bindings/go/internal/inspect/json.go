// Package inspect shares document limits and embedded-string semantics between Go hosts.
package inspect

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
)

// A token's data is valid only until the next decoder operation. A number
// uses kind '0' regardless of its sign or spelling. Never parse it as a float.
type Tokens interface {
	next() (kind byte, data []byte, err error)
	more() bool
}

var ErrInvalid = errors.New("invalid or unsupported DLP input")

const MaxBytes = 16 << 20
const MaxValues = 65536

// State belongs to one request. All embedded documents share its limits.
type State struct {
	Context       context.Context
	Scan          func([]byte) error
	Decode        func([]byte) Tokens
	Bytes, Values int
	// Observe sees outer document values only. Data expires on the next token.
	Observe func(depth int, key string, kind byte, data []byte) error
}

func (s *State) String(data []byte, level int) error {
	if err := s.Scan(data); err != nil {
		return err
	}
	b := bytes.TrimSpace(data)
	if len(b) > 0 && (b[0] == '{' || b[0] == '[') && json.Valid(b) {
		return s.Document(b, level+1)
	}
	return nil
}

func (s *State) Document(raw []byte, level int) error {
	s.Bytes -= len(raw)
	if level > 4 || s.Bytes < 0 {
		return ErrInvalid
	}
	// Embedded JSON gets a separate decoder. The outer token stays
	// valid until the nested inspection has finished.
	d := s.Decode(raw)
	var value func(int, string) error
	value = func(depth int, name string) error {
		s.Values--
		if s.Values < 0 || depth > 32 {
			return ErrInvalid
		}
		if err := s.Context.Err(); err != nil {
			return err
		}
		kind, data, err := d.next()
		if err != nil {
			return ErrInvalid
		}
		if level == 0 && s.Observe != nil {
			if err := s.Observe(depth, name, kind, data); err != nil {
				return err
			}
		}
		switch kind {
		case '{', '[':
			var seen map[string]struct{}
			if kind == '{' {
				seen = make(map[string]struct{})
			}
			for d.more() {
				var field string
				if kind == '{' {
					k, key, err := d.next()
					if err != nil || k != '"' {
						return ErrInvalid
					}
					// Only keys outlive a read. Compare decoded names, including escapes.
					if _, dup := seen[string(key)]; dup {
						return ErrInvalid
					}
					field = string(key)
					seen[field] = struct{}{}
					if err := s.Scan(key); err != nil {
						return err
					}
				}
				if err := value(depth+1, field); err != nil {
					return err
				}
			}
			end, _, err := d.next()
			if err != nil || (kind == '{' && end != '}') || (kind == '[' && end != ']') {
				return ErrInvalid
			}
		case '"':
			return s.String(data, level)
		case '0':
			return s.Scan(data)
		case 'n', 't', 'f':
			// JSON null and booleans have no field to scan.
		default:
			return ErrInvalid
		}
		return nil
	}
	if err := value(0, ""); err != nil {
		return err
	}
	if _, _, err := d.next(); err != io.EOF {
		return ErrInvalid
	}
	return s.Context.Err()
}

// Keep the encoding/json path for older Go builds and as a differential
// test oracle on toolchains that support borrowed tokens.
type compatTokens struct{ *json.Decoder }

func CompatTokens(doc []byte) Tokens {
	d := json.NewDecoder(bytes.NewReader(doc))
	d.UseNumber()
	return compatTokens{d}
}

func (d compatTokens) more() bool { return d.More() }

func (d compatTokens) next() (byte, []byte, error) {
	t, err := d.Token()
	if err != nil {
		return 0, nil, err
	}
	switch v := t.(type) {
	case json.Delim:
		return byte(v), nil, nil
	case string:
		return '"', []byte(v), nil
	case json.Number:
		return '0', []byte(v), nil
	case bool:
		if v {
			return 't', nil, nil
		}
		return 'f', nil, nil
	case nil:
		return 'n', nil, nil
	default:
		return 0, nil, ErrInvalid
	}
}
