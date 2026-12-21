package bifrostdlp

import (
	"bytes"
	"encoding/json"
	"unicode/utf8"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/maximhq/bifrost/core/schemas"
)

// WithBlockedResults adds text-only result enforcement to the request guard.
// A denied response does not undo a tool execution.
func (p *MCPGuard) WithBlockedResults() schemas.MCPPlugin { return &resultGuard{MCPGuard: p} }

// WithMaskedResults masks text with a native engine and blocks on residual
// matches. If masking is unavailable (including WASM), matches are blocked.
func (p *MCPGuard) WithMaskedResults() schemas.MCPPlugin {
	return &resultGuard{MCPGuard: p, mask: true}
}

type resultGuard struct {
	*MCPGuard
	mask bool
}

func (p *resultGuard) PostMCPHook(ctx *schemas.BifrostContext, resp *schemas.BifrostMCPResponse, failed *schemas.BifrostError) (*schemas.BifrostMCPResponse, *schemas.BifrostError, error) {
	if failed != nil {
		if kind := failed.ExtraFields.MCPRequestType; nonTool(kind) && resp == nil {
			return nil, failed, nil
		}
		return nil, blockedError(), nil
	}
	if resp == nil {
		return nil, blockedError(), nil
	}
	kind := resp.ExtraFields.MCPRequestType
	if nonTool(kind) && resp.ChatMessage == nil && resp.ResponsesMessage == nil && resp.BifrostMCPExecuteToolResponse == nil {
		return resp, nil, nil
	}
	if p.MCPGuard != nil && p.Engine != nil && structured(ctx) {
		if clean := p.cleanResult(ctx, resp); clean != nil {
			return clean, nil, nil
		}
	}
	return nil, blockedError(), nil
}

func (p *resultGuard) cleanResult(ctx *schemas.BifrostContext, r *schemas.BifrostMCPResponse) *schemas.BifrostMCPResponse {
	if r.BifrostMCPExecuteToolResponse != nil {
		return nil
	}
	chat, resp := r.ChatMessage, r.ResponsesMessage
	var id, text *string
	switch r.ExtraFields.MCPRequestType {
	case schemas.MCPRequestTypeChatToolCall:
		if resp != nil || chat == nil || chat.Role != schemas.ChatMessageRoleTool || chat.ChatToolMessage == nil ||
			chat.ChatAssistantMessage != nil || chat.Content == nil || chat.Content.ContentBlocks != nil ||
			(chat.IsError != nil && *chat.IsError) {
			return nil
		}
		id, text = chat.ToolCallID, chat.Content.ContentStr
	case schemas.MCPRequestTypeResponsesToolCall:
		if chat != nil || resp == nil || resp.Type == nil || *resp.Type != schemas.ResponsesMessageTypeFunctionCallOutput ||
			resp.ResponsesToolMessage == nil || resp.Output == nil || resp.Error != nil ||
			(resp.Status != nil && *resp.Status != "completed") {
			return nil
		}
		out := resp.Output
		if out.ResponsesFunctionToolCallOutputBlocks != nil || out.ResponsesComputerToolCallOutput != nil || out.ResponsesShellCallOutput != nil {
			return nil
		}
		id, text = resp.CallID, out.ResponsesToolCallOutputStr
	default:
		return nil
	}
	if text == nil || id == nil || *id == "" {
		return nil
	}
	for _, v := range []string{*id, r.ExtraFields.ClientName, r.ExtraFields.ToolName} {
		if p.inspectText(ctx, v) != nil {
			return nil
		}
	}
	clean, ok := p.cleanText(ctx, *text)
	if !ok {
		return nil
	}
	// Do not copy ChatToolMessage. It can retain the server's original
	// CallToolResult, including structured data invisible in the rendered text.
	result := &schemas.BifrostMCPResponse{ExtraFields: r.ExtraFields}
	if chat != nil {
		result.ChatMessage = &schemas.ChatMessage{
			Role:            schemas.ChatMessageRoleTool,
			ChatToolMessage: &schemas.ChatToolMessage{ToolCallID: schemas.Ptr(*id)},
			Content:         &schemas.ChatMessageContent{ContentStr: &clean},
		}
	} else {
		result.ResponsesMessage = &schemas.ResponsesMessage{
			Type: schemas.Ptr(schemas.ResponsesMessageTypeFunctionCallOutput),
			ResponsesToolMessage: &schemas.ResponsesToolMessage{
				CallID: schemas.Ptr(*id),
				Output: &schemas.ResponsesToolMessageOutputStruct{ResponsesToolCallOutputStr: &clean},
			},
		}
	}
	return result
}

// Borrow decoded text and apply the same embedded-object limits as InspectJSON.
func (p *resultGuard) inspectText(ctx *schemas.BifrostContext, text string) error {
	if len(text) > dlp.MaxFieldBytes || !utf8.ValidString(text) {
		return dlp.ErrInvalid
	}
	return p.inspectValidText(ctx, text)
}

// The caller must already have checked the decoded length and UTF-8.
func (p *resultGuard) inspectValidText(ctx *schemas.BifrostContext, text string) error {
	state := inspect.State{Context: ctx, Decode: inspect.NewTokens, Bytes: dlp.MaxFieldBytes, Values: inspect.MaxValues,
		Scan: func(data []byte) error {
			hit, err := p.Engine.ScanChunks(ctx, data)
			if err != nil {
				return err
			}
			if hit != nil {
				return dlp.ErrBlocked
			}
			return nil
		}}
	return state.String(sdk.Bytes(text), 0)
}

func (p *resultGuard) cleanText(ctx *schemas.BifrostContext, text string) (string, bool) {
	err := p.inspectText(ctx, text)
	if err == nil {
		return text, true
	}
	if !p.mask || err != dlp.ErrBlocked {
		return "", false
	}
	// Do not rewrite serialized objects as ordinary text. A replacement could
	// invalidate JSON or conceal a remaining escaped match from the next scan.
	if inspect.Container(sdk.Bytes(text)) != nil {
		return "", false
	}
	// Preserve the existing encoded size and replacement limits on very
	// large fields. Below this bound even worst-case JSON escaping fits.
	if len(text) > (dlp.MaxFieldBytes-2)/6 {
		return p.maskLargeText(ctx, text)
	}
	clean, count, err := p.Engine.MaskText(ctx, text)
	if err != nil || count == 0 {
		return "", false
	}
	if len(clean) > (dlp.MaxFieldBytes-2)/6 {
		return p.maskLargeText(ctx, text)
	}
	// MaskText validates UTF-8 on its private output. Still scan all released
	// bytes, including any new matches formed around a marker.
	if p.inspectValidText(ctx, clean) != nil {
		return "", false
	}
	return clean, true
}

func (p *resultGuard) maskLargeText(ctx *schemas.BifrostContext, text string) (string, bool) {
	doc, err := json.Marshal(text)
	if err != nil || len(doc) > dlp.MaxFieldBytes {
		return "", false
	}
	var out cappedResult
	report, err := p.Engine.RedactJSON(ctx, bytes.NewReader(doc), &out, dlp.JSONOptions{Paths: []string{"$"}, Replacement: "[REDACTED]"})
	if err != nil || report.Replacements == 0 {
		return "", false
	}
	var clean string
	if json.Unmarshal(out.Bytes(), &clean) != nil || p.inspectText(ctx, clean) != nil {
		return "", false
	}
	return clean, true
}

type cappedResult struct{ bytes.Buffer }

func (b *cappedResult) Write(data []byte) (int, error) {
	if len(data) > dlp.MaxFieldBytes-b.Len() {
		return 0, dlp.ErrInvalid
	}
	return b.Buffer.Write(data)
}
