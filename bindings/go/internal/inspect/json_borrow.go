//go:build go1.27 && goexperiment.jsonv2

package inspect

import (
	"bytes"
	"encoding/json"
	"encoding/json/jsontext"
	"io"
)

type borrowedTokens struct {
	d       *jsontext.Decoder
	scratch []byte
}

// A compact string container has at most four tokens. Borrow its two
// possible strings and use the same walker for observations and limits.
// A non-nil empty key distinguishes {"":"..."} from ["..."].
type stringTokens struct {
	key, text []byte
	pos       int
}

func (s *stringTokens) more() bool { return s.pos == 1 || (s.pos == 2 && s.key != nil) }

func (s *stringTokens) next() (byte, []byte, error) {
	s.pos++
	switch s.pos {
	case 1:
		if s.key != nil {
			return '{', nil, nil
		}
		return '[', nil, nil
	case 2:
		if s.key != nil {
			return '"', s.key, nil
		}
		return '"', s.text, nil
	case 3:
		if s.key != nil {
			return '"', s.text, nil
		}
		return ']', nil, nil
	case 4:
		if s.key != nil {
			return '}', nil, nil
		}
	}
	return 0, nil, io.EOF
}

func NewTokens(doc []byte) Tokens {
	if key, text, ok := singleString(doc); ok && !hasControl(text) {
		return &stringTokens{key: key, text: text}
	}
	// jsontext reads a bytes.Buffer directly. InspectJSON already rejected
	// invalid input bytes. Preserve encoding/json's treatment of escaped
	// lone surrogates and check decoded duplicate names in the common walker.
	return &borrowedTokens{d: jsontext.NewDecoder(bytes.NewBuffer(doc),
		jsontext.AllowInvalidUTF8(true), jsontext.AllowDuplicateNames(true))}
}

func (r *borrowedTokens) more() bool {
	k := r.d.PeekKind()
	return k != '}' && k != ']' && k != 0
}

func (r *borrowedTokens) next() (byte, []byte, error) {
	k := byte(r.d.PeekKind())
	if k != '"' && k != '0' {
		_, err := r.d.ReadToken()
		return k, nil, err
	}
	raw, err := r.d.ReadValue()
	if err != nil || k == '0' {
		return k, raw, err
	}
	text := raw[1 : len(raw)-1]
	if bytes.IndexByte(text, '\\') < 0 {
		return k, text, nil
	}
	// Scratch belongs to this document only. Never pool decoded secrets.
	r.scratch, err = jsontext.AppendUnquote(r.scratch[:0], raw)
	if err != nil {
		// AppendUnquote is stricter than encoding/json for unpaired UTF-16.
		var s string
		if err := json.Unmarshal(raw, &s); err != nil {
			return 0, nil, err
		}
		return k, []byte(s), nil
	}
	return k, r.scratch, nil
}
