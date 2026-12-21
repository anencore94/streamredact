package bifrostdlp

import (
	"strings"
	"unicode/utf8"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/maximhq/bifrost/core/schemas"
)

// MCPGuard inspects Chat and Responses tool executions before Bifrost dispatch.
// Discovery and results are outside its scope. Register last in MCPPlugins.
// The caller owns Engine and closes it after Bifrost shutdown.
type MCPGuard struct {
	schemas.MCPPluginNoOpHooks
	Engine *dlp.Engine
}

var _ schemas.MCPPlugin = (*MCPGuard)(nil)

func (*MCPGuard) GetName() string { return "streamredact-mcp" }
func (*MCPGuard) Cleanup() error  { return nil }

func nonTool(kind schemas.MCPRequestType) bool {
	switch kind {
	case schemas.MCPRequestTypePing, schemas.MCPRequestTypeListTools,
		schemas.MCPRequestTypeListResources, schemas.MCPRequestTypeListResourceTemplates,
		schemas.MCPRequestTypeListPrompts, schemas.MCPRequestTypeGetPrompt,
		schemas.MCPRequestTypeReadResource, schemas.MCPRequestTypeComplete:
		return true
	}
	return false
}

func (p *MCPGuard) PreMCPHook(ctx *schemas.BifrostContext, req *schemas.BifrostMCPRequest) (*schemas.BifrostMCPRequest, *schemas.MCPPluginShortCircuit, error) {
	if req != nil && req.ChatAssistantMessageToolCall == nil && req.ResponsesToolMessage == nil && req.BifrostMCPExecuteToolRequest == nil {
		if nonTool(req.RequestType) {
			return req, nil, nil
		}
	}
	if p != nil && p.Engine != nil && structured(ctx) && req != nil && p.allowed(ctx, req) {
		return req, nil, nil
	}
	return nil, &schemas.MCPPluginShortCircuit{Error: blockedError()}, nil
}

func (p *MCPGuard) allowed(ctx *schemas.BifrostContext, req *schemas.BifrostMCPRequest) bool {
	chat, resp := req.ChatAssistantMessageToolCall, req.ResponsesToolMessage
	if req.BifrostMCPExecuteToolRequest != nil {
		return false
	}
	var name *string
	var args string
	switch req.RequestType {
	case schemas.MCPRequestTypeChatToolCall:
		if chat == nil || resp != nil || chat.Custom != nil {
			return false
		}
		name, args = chat.Function.Name, chat.Function.Arguments
	case schemas.MCPRequestTypeResponsesToolCall:
		if resp == nil || chat != nil || resp.Arguments == nil {
			return false
		}
		name, args = resp.Name, *resp.Arguments
	default:
		return false
	}
	if name == nil || strings.TrimSpace(*name) == "" || !strings.HasPrefix(strings.TrimLeft(args, " \t\n\r"), "{") {
		return false
	}
	for _, field := range []string{req.ClientName, *name} {
		if !utf8.ValidString(field) {
			return false
		}
		if hit, err := p.Engine.ScanChunks(ctx, sdk.Bytes(field)); err != nil || hit != nil {
			return false
		}
	}
	return p.Engine.InspectJSON(ctx, sdk.Bytes(args)) == nil
}
