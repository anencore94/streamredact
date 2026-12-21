package bifrostdlp

import (
	"bytes"
	"context"
	"encoding/json"
	"reflect"
	"strconv"
	"strings"
	"unicode/utf8"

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
			if item.Role == nil || item.Content == nil || !textOnly(item.Content.ContentStr, item.Content.ContentBlocks) {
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
				if tool.Output == nil || !textOnly(tool.Output.ResponsesToolCallOutputStr, tool.Output.ResponsesFunctionToolCallOutputBlocks) {
					return false
				}
				output := *tool.Output
				output.ResponsesToolCallOutputStr, output.ResponsesFunctionToolCallOutputBlocks = nil, nil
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

func textOnly(text *string, blocks []schemas.ResponsesMessageContentBlock) bool {
	if text != nil {
		return blocks == nil
	}
	if !directSDK || len(blocks) == 0 {
		return false
	}
	for _, b := range blocks {
		if b.Type != schemas.ResponsesInputMessageContentBlockTypeText || b.Text == nil || !utf8.ValidString(*b.Text) {
			return false
		}
		b.Type, b.Text = "", nil
		if !reflect.ValueOf(b).IsZero() {
			return false
		}
	}
	return true
}

func projectText(v *sdk.View, key string, text *string, blocks []schemas.ResponsesMessageContentBlock) {
	if text != nil {
		v.Pointer(key, text)
		return
	}
	v.Key(key)
	for i := range blocks {
		if !v.Ready() {
			return
		}
		v.Item()
		v.Text("type", string(blocks[i].Type))
		v.Pointer("text", blocks[i].Text)
	}
}

// Check the concatenation as well as the individual fields. The pinned
// OpenAI adapter also flattens tool output blocks with newline separators.
// Borrow long plain strings directly. Keep one bounded scratch buffer for
// short parts and for decoding JSON across fragment boundaries.
func inspectJoined(ctx context.Context, e *dlp.Engine, blocks []schemas.ResponsesMessageContentBlock, output bool) error {
	if len(blocks) < 2 {
		return nil
	}
	size := 0
	if output {
		size = len(blocks) - 1
	}
	for i := range blocks {
		if len(*blocks[i].Text) > dlp.MaxFieldBytes-size {
			return dlp.ErrInvalid
		}
		size += len(*blocks[i].Text)
	}
	if size >= 64<<10 && len(blocks) <= 16 && !couldBeJSON(blocks) {
		var chunks [31][]byte
		for i := range blocks {
			chunks[i] = sdk.Bytes(*blocks[i].Text)
		}
		if err := scanParts(ctx, e, chunks[:len(blocks)]...); err != nil || !output {
			return err
		}
		for i := len(blocks) - 1; i > 0; i-- {
			chunks[2*i] = chunks[i]
			chunks[2*i-1] = sdk.Bytes("\n")
		}
		return scanParts(ctx, e, chunks[:2*len(blocks)-1]...)
	}
	data := make([]byte, 0, size)
	for i := range blocks {
		data = append(data, (*blocks[i].Text)...)
	}
	if err := inspectText(ctx, e, data); err != nil || !output {
		return err
	}
	data = data[:0]
	for i := range blocks {
		if i > 0 {
			data = append(data, '\n')
		}
		data = append(data, (*blocks[i].Text)...)
	}
	return inspectText(ctx, e, data)
}

func couldBeJSON(blocks []schemas.ResponsesMessageContentBlock) bool {
	for i := range blocks {
		t := strings.TrimSpace(*blocks[i].Text)
		if len(t) > 0 {
			return t[0] == '{' || t[0] == '['
		}
	}
	return false
}

func scanParts(ctx context.Context, e *dlp.Engine, chunks ...[]byte) error {
	hit, err := e.ScanChunks(ctx, chunks...)
	if err != nil {
		return err
	}
	if hit != nil {
		return dlp.ErrBlocked
	}
	return nil
}

func inspectText(ctx context.Context, e *dlp.Engine, data []byte) error {
	if err := scanParts(ctx, e, data); err != nil {
		return err
	}
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) > 0 && (trimmed[0] == '{' || trimmed[0] == '[') && json.Valid(trimmed) {
		return e.InspectJSON(ctx, trimmed)
	}
	return nil
}

func inspectResponses(ctx context.Context, engine *dlp.Engine, r *schemas.BifrostResponsesRequest) error {
	if !supportedResponses(r) {
		return dlp.ErrInvalid
	}
	var v sdk.View
	var err error
	if projectResponses(r, &v) {
		err = v.Check(ctx, engine)
	} else {
		err = sdk.Serialized(ctx, engine, r)
	}
	if err != nil {
		return err
	}
	for i := range r.Input {
		m := &r.Input[i]
		if m.Content != nil {
			err = inspectJoined(ctx, engine, m.Content.ContentBlocks, false)
		} else if m.ResponsesToolMessage != nil && m.Output != nil {
			err = inspectJoined(ctx, engine, m.Output.ResponsesFunctionToolCallOutputBlocks, true)
		}
		if err != nil {
			return err
		}
	}
	return ctx.Err()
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
			projectText(v, "content", m.Content.ContentStr, m.Content.ContentBlocks)
		}
		if t := m.ResponsesToolMessage; t != nil {
			v.Pointer("call_id", t.CallID)
			v.Pointer("name", t.Name)
			if t.Output != nil {
				projectText(v, "output", t.Output.ResponsesToolCallOutputStr, t.Output.ResponsesFunctionToolCallOutputBlocks)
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
