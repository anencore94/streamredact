//go:build !streamredact_native || !cgo || (!linux && !darwin)

package streamredact

import (
	"context"
	"io"
)

// NewNative requires a supported platform, cgo and the streamredact_native tag.
// An unconfigured binary never silently switches the requested backend.
func NewNative(context.Context, []byte, int) (*Engine, error) {
	return nil, ErrUnavailable
}

func (*Engine) redactNativeJSON(context.Context, io.Reader, io.Writer, JSONOptions) (JSONReport, error) {
	return JSONReport{}, ErrUnavailable
}

func (*Engine) MaskText(context.Context, string) (string, uint64, error) {
	return "", 0, ErrUnavailable
}
