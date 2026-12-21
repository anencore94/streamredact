package inspect

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
)

// Container returns the trimmed object or array, or nil for ordinary text.
// It only decides whether to enter the regular document walker. That walker
// still inspects every key and value and enforces duplicate and depth limits.
func Container(data []byte) []byte {
	b := bytes.TrimSpace(data)
	if len(b) < 2 {
		return nil
	}
	switch b[0] {
	case '{':
		if b[len(b)-1] != '}' {
			return nil
		}
	case '[':
		if b[len(b)-1] != ']' {
			return nil
		}
	default:
		return nil
	}
	if _, text, ok := singleString(b); ok {
		if hasControl(text) {
			return nil
		}
		return b
	}
	if json.Valid(b) {
		return b
	}
	return nil
}

// Recognize only compact ["text"] and {"key":"text"} with no escapes.
// Bound the key lookup so other shapes quickly reach encoding/json.
func singleString(b []byte) (key, text []byte, ok bool) {
	if len(b) < 4096 || b[1] != '"' || b[len(b)-2] != '"' {
		return nil, nil, false
	}
	start := 2
	if b[0] == '{' && b[len(b)-1] == '}' {
		n := bytes.IndexByte(b[2:258], '"')
		if n < 0 || b[2+n+1] != ':' || b[2+n+2] != '"' {
			return nil, nil, false
		}
		key = b[2 : 2+n]
		if bytes.IndexByte(key, '\\') >= 0 || hasControl(key) {
			return nil, nil, false
		}
		start = 2 + n + 3
	} else if b[0] != '[' || b[len(b)-1] != ']' {
		return nil, nil, false
	}
	text = b[start : len(b)-2]
	if bytes.IndexByte(text, '"') >= 0 || bytes.IndexByte(text, '\\') >= 0 {
		return nil, nil, false
	}
	return key, text, true
}

// A byte below 0x20 sets its high bit on subtraction. Ignore bytes whose
// high bit was already set. A borrow between lanes requires a low byte too.
func hasControl(b []byte) bool {
	for len(b) >= 8 {
		x := binary.LittleEndian.Uint64(b)
		if (x-0x2020202020202020)&^x&0x8080808080808080 != 0 {
			return true
		}
		b = b[8:]
	}
	for _, c := range b {
		if c < 0x20 {
			return true
		}
	}
	return false
}
