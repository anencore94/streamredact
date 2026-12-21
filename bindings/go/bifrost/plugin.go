// Package bifrostdlp implements a Bifrost core LLMPlugin for text Chat
// Completions and opt-in Responses, plus a separate MCPGuard for tool dispatch.
// Install last, after all trusted rewrites.
package bifrostdlp

import (
	"encoding/json"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/maximhq/bifrost/core/schemas"
)

// Plugin borrows Engine. The application closes it after client shutdown.
type Plugin struct{ Engine *dlp.Engine }

var _ schemas.LLMPlugin = (*Plugin)(nil)

func (*Plugin) GetName() string                                                       { return "streamredact" }
func (*Plugin) Cleanup() error                                                        { return nil }
func (*Plugin) PreRequestHook(*schemas.BifrostContext, *schemas.BifrostRequest) error { return nil }
func (*Plugin) PostLLMHook(_ *schemas.BifrostContext, r *schemas.BifrostResponse, e *schemas.BifrostError) (*schemas.BifrostResponse, *schemas.BifrostError, error) {
	return r, e, nil
}

func structured(ctx *schemas.BifrostContext) bool {
	return ctx != nil && ctx.Value(schemas.BifrostContextKeyUseRawRequestBody) != true &&
		ctx.Value(schemas.BifrostContextKeyLargePayloadMode) != true &&
		ctx.Value(schemas.BifrostContextKeyLargePayloadReader) == nil
}

func inspectable(ctx *schemas.BifrostContext, req *schemas.BifrostRequest) bool {
	if req == nil || !structured(ctx) || (req.RequestType != schemas.ChatCompletionRequest && req.RequestType != schemas.ChatCompletionStreamRequest) {
		return false
	}
	chat := req.ChatRequest
	if chat == nil || len(chat.Input) == 0 || len(chat.RawRequestBody) != 0 || len(chat.GetExtraParams()) != 0 {
		return false
	}
	for _, msg := range chat.Input {
		if msg.Content != nil && msg.Content.ContentBlocks != nil {
			return false
		}
		if a := msg.ChatAssistantMessage; a != nil {
			if msg.ChatToolMessage != nil || a.Audio != nil || len(a.Images) > 0 {
				return false
			}
			for _, tool := range a.ToolCalls {
				if tool.Custom != nil || !json.Valid(sdk.Bytes(tool.Function.Arguments)) {
					return false
				}
			}
		}
	}
	return true
}

// PreLLMHook must return a short circuit. A plain hook error is non-blocking.
func (p *Plugin) PreLLMHook(ctx *schemas.BifrostContext, req *schemas.BifrostRequest) (*schemas.BifrostRequest, *schemas.LLMPluginShortCircuit, error) {
	if p != nil && p.Engine != nil && inspectable(ctx, req) {
		if inspectChat(ctx, p.Engine, req.ChatRequest) == nil {
			return req, nil, nil
		}
	}
	return deny()
}

func deny() (*schemas.BifrostRequest, *schemas.LLMPluginShortCircuit, error) {
	return nil, &schemas.LLMPluginShortCircuit{Error: blockedError()}, nil
}

func blockedError() *schemas.BifrostError {
	status, fallback := 403, false
	return &schemas.BifrostError{
		IsBifrostError: true, StatusCode: &status, AllowFallbacks: &fallback,
		Error: &schemas.ErrorField{Message: dlp.ErrBlocked.Error()},
	}
}
