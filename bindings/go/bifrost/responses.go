package bifrostdlp

import (
	"context"
	"encoding/json"
	"reflect"
	"strconv"
	"strings"

	dlp "github.com/anencore94/streamredact/bindings/go"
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
		inspectResponses(ctx, p.Engine, req.ResponsesRequest) != nil {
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

func inspectResponses(ctx context.Context, engine *dlp.Engine, r *schemas.BifrostResponsesRequest) error {
	if !supportedResponses(r) {
		return dlp.ErrInvalid
	}
	var v sdk.View
	if projectResponses(r, &v) {
		return v.Check(ctx, engine)
	}
	return sdk.Serialized(ctx, engine, r)
}

// Only call after supportedResponses has checked every item and parameter.
// The pinned SDK's custom item marshaler emits arguments before other keys.
func projectResponses(r *schemas.BifrostResponsesRequest, v *sdk.View) bool {
	if !directSDK {
		return false
	}
	v.Item()
	v.Text("provider", string(r.Provider))
	v.Text("model", r.Model)
	v.Key("input")
	for i := range r.Input {
		if !v.Ready() {
			return false
		}
		m := &r.Input[i]
		v.Item()
		if t := m.ResponsesToolMessage; t != nil {
			v.Pointer("arguments", t.Arguments)
		}
		v.Pointer("id", m.ID)
		if m.Type != nil {
			v.Text("type", string(*m.Type))
		}
		v.Pointer("status", m.Status)
		if m.Role != nil {
			v.Text("role", string(*m.Role))
		}
		if m.Content != nil {
			v.Pointer("content", m.Content.ContentStr)
		}
		if t := m.ResponsesToolMessage; t != nil {
			v.Pointer("call_id", t.CallID)
			v.Pointer("name", t.Name)
			if t.Output != nil {
				v.Pointer("output", t.Output.ResponsesToolCallOutputStr)
			}
		}
	}
	if p := r.Params; p != nil {
		v.Key("params")
		v.Pointer("instructions", p.Instructions)
		if p.MaxOutputTokens != nil {
			v.Text("max_output_tokens", strconv.Itoa(*p.MaxOutputTokens))
		}
		if p.Store != nil {
			v.Key("store")
		}
	}
	if len(r.Fallbacks) > 0 {
		v.Key("fallbacks")
	}
	for _, f := range r.Fallbacks {
		if !v.Ready() {
			return false
		}
		v.Item()
		v.Text("provider", string(f.Provider))
		v.Text("model", f.Model)
		v.Optional("key_id", f.KeyID)
	}
	return v.Ready()
}
