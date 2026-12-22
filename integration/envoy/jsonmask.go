package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"

	sr "github.com/anencore94/streamredact/bindings/go"
)

const maxJSONDepth = 512

var (
	errOutputTooLarge = errors.New("masked output exceeds limit")
	errInvalidJSON    = errors.New("invalid JSON document")
	errJSONDepth      = errors.New("JSON nesting limit exceeded")
)

type limitedWriter struct {
	w       io.Writer
	limit   int
	written int
}

func (l *limitedWriter) Write(p []byte) (int, error) {
	if len(p) > l.limit-l.written {
		return 0, errOutputTooLarge
	}
	n, err := l.w.Write(p)
	l.written += n
	return n, err
}

// maskJSONDocument rewrites string values of one already-blocked JSON
// document through native MaskText. It validates framing via encoding/json,
// refuses excessive nesting, and returns a compact valid JSON document. The
// caller re-inspects the result before release.
func maskJSONDocument(ctx context.Context, engine *sr.Engine, doc []byte, limit int) ([]byte, uint64, error) {
	if limit < 1 {
		return nil, 0, errOutputTooLarge
	}
	dec := json.NewDecoder(bytes.NewReader(doc))
	dec.UseNumber()
	var buf bytes.Buffer
	out := &limitedWriter{w: &buf, limit: limit}
	first, err := dec.Token()
	if err != nil {
		return nil, 0, errInvalidJSON
	}
	count, err := maskJSONToken(ctx, engine, dec, out, first, 0)
	if err != nil {
		return nil, 0, err
	}
	if _, err := dec.Token(); err != io.EOF {
		if err == nil {
			err = errInvalidJSON
		}
		return nil, 0, err
	}
	return buf.Bytes(), count, nil
}

func maskJSONToken(ctx context.Context, engine *sr.Engine, dec *json.Decoder, out io.Writer, token json.Token, depth int) (uint64, error) {
	if depth > maxJSONDepth {
		return 0, errJSONDepth
	}
	if err := ctx.Err(); err != nil {
		return 0, err
	}
	switch value := token.(type) {
	case json.Delim:
		switch value {
		case '{':
			if _, err := io.WriteString(out, "{"); err != nil {
				return 0, err
			}
			var count uint64
			first := true
			for dec.More() {
				if err := ctx.Err(); err != nil {
					return 0, err
				}
				if !first {
					if _, err := io.WriteString(out, ","); err != nil {
						return 0, err
					}
				}
				first = false
				keyToken, err := dec.Token()
				if err != nil {
					return 0, errInvalidJSON
				}
				key, ok := keyToken.(string)
				if !ok {
					return 0, errInvalidJSON
				}
				encodedKey, err := json.Marshal(key)
				if err != nil {
					return 0, err
				}
				if _, err := out.Write(encodedKey); err != nil {
					return 0, err
				}
				if _, err := io.WriteString(out, ":"); err != nil {
					return 0, err
				}
				valueToken, err := dec.Token()
				if err != nil {
					return 0, errInvalidJSON
				}
				n, err := maskJSONToken(ctx, engine, dec, out, valueToken, depth+1)
				if err != nil {
					return 0, err
				}
				count += n
			}
			endToken, err := dec.Token()
			if err != nil || endToken != json.Delim('}') {
				return 0, errInvalidJSON
			}
			if _, err := io.WriteString(out, "}"); err != nil {
				return 0, err
			}
			return count, nil
		case '[':
			if _, err := io.WriteString(out, "["); err != nil {
				return 0, err
			}
			var count uint64
			first := true
			for dec.More() {
				if err := ctx.Err(); err != nil {
					return 0, err
				}
				if !first {
					if _, err := io.WriteString(out, ","); err != nil {
						return 0, err
					}
				}
				first = false
				valueToken, err := dec.Token()
				if err != nil {
					return 0, errInvalidJSON
				}
				n, err := maskJSONToken(ctx, engine, dec, out, valueToken, depth+1)
				if err != nil {
					return 0, err
				}
				count += n
			}
			endToken, err := dec.Token()
			if err != nil || endToken != json.Delim(']') {
				return 0, errInvalidJSON
			}
			if _, err := io.WriteString(out, "]"); err != nil {
				return 0, err
			}
			return count, nil
		default:
			return 0, errInvalidJSON
		}
	case string:
		masked, count, err := engine.MaskText(ctx, value)
		if err != nil {
			return 0, err
		}
		encoded, err := json.Marshal(masked)
		if err != nil {
			return 0, err
		}
		if _, err := out.Write(encoded); err != nil {
			return 0, err
		}
		return count, nil
	case json.Number:
		if _, err := io.WriteString(out, value.String()); err != nil {
			return 0, err
		}
		return 0, nil
	case bool:
		if value {
			if _, err := io.WriteString(out, "true"); err != nil {
				return 0, err
			}
		} else {
			if _, err := io.WriteString(out, "false"); err != nil {
				return 0, err
			}
		}
		return 0, nil
	case nil:
		if _, err := io.WriteString(out, "null"); err != nil {
			return 0, err
		}
		return 0, nil
	default:
		return 0, errInvalidJSON
	}
}
