package bifrostdlp

import (
	"encoding/json"
	"reflect"
	"strings"

	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/maximhq/bifrost/core/schemas"
)

// WithResponses opts a Chat client into text and function histories on the
// Responses API. Install the returned plugin last, in place of the original.
func (p *Plugin) WithResponses() schemas.LLMPlugin { return &responsesPlugin{p} }

type responsesPlugin struct{ *Plugin }

func (p *responsesPlugin) PreLLMHook(ctx *schemas.BifrostContext, req *schemas.BifrostRequest) (*schemas.BifrostRequest, *schemas.LLMPluginShortCircuit, error) {
	if req == nil || (req.RequestType != schemas.ResponsesRequest && req.RequestType != schemas.ResponsesStreamRequest) {
		return p.Plugin.PreLLMHook(ctx, req)
	}
	if p.Plugin == nil || p.Engine == nil || !structured(ctx) || req.ChatRequest != nil ||
		!supportedResponses(req.ResponsesRequest) || sdk.Serialized(ctx, p.Engine, req.ResponsesRequest) != nil {
		return deny()
	}
	return req, nil, nil
}

// Clear only reviewed fields on shallow copies. In particular, raw-preserved
// SDK items and unexported provider state cannot silently bypass inspection.
func supportedResponses(request *schemas.BifrostResponsesRequest) bool {
	if request == nil || len(request.Input) == 0 {
		return false
	}
	r := *request
	if r.Params != nil {
		params := *r.Params
		params.Instructions, params.Store, params.MaxOutputTokens = nil, nil, nil
		if !reflect.ValueOf(params).IsZero() {
			return false
		}
	}
	for _, item := range r.Input {
		kind := schemas.ResponsesMessageTypeMessage
		if item.Type != nil {
			kind = *item.Type
		}
		item.Type, item.ID, item.Status = nil, nil, nil
		switch kind {
		case schemas.ResponsesMessageTypeMessage:
			if item.Role == nil || item.Content == nil || item.Content.ContentStr == nil || item.Content.ContentBlocks != nil {
				return false
			}
			item.Role, item.Content = nil, nil
		case schemas.ResponsesMessageTypeFunctionCall, schemas.ResponsesMessageTypeFunctionCallOutput:
			if item.ResponsesToolMessage == nil {
				return false
			}
			tool := *item.ResponsesToolMessage
			if tool.CallID == nil || *tool.CallID == "" {
				return false
			}
			tool.CallID = nil
			if kind == schemas.ResponsesMessageTypeFunctionCall {
				if tool.Name == nil || *tool.Name == "" || tool.Arguments == nil ||
					!strings.HasPrefix(strings.TrimLeft(*tool.Arguments, " \t\r\n"), "{") ||
					!json.Valid(sdk.Bytes(*tool.Arguments)) {
					return false
				}
				tool.Name, tool.Arguments = nil, nil
			} else {
				if tool.Output == nil || tool.Output.ResponsesToolCallOutputStr == nil {
					return false
				}
				output := *tool.Output
				output.ResponsesToolCallOutputStr = nil
				if !reflect.ValueOf(output).IsZero() {
					return false
				}
				tool.Output = nil
			}
			if !reflect.ValueOf(tool).IsZero() {
				return false
			}
			item.ResponsesToolMessage = nil
		default:
			return false
		}
		if !reflect.ValueOf(item).IsZero() {
			return false
		}
	}
	r.Input, r.Params, r.Fallbacks = nil, nil, nil
	r.Model, r.Provider = "", ""
	return reflect.ValueOf(r).IsZero()
}
