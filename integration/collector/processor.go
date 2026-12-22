// Package collector provides a logs-only OpenTelemetry Collector processor.
package collector

import (
	"context"
	"errors"
	"os"

	sr "github.com/anencore94/streamredact/bindings/go"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/processor"
)

// Config names trusted local files. The zero value never permits passthrough.
type Config struct {
	Module string `mapstructure:"wasm_file"`
	Policy string `mapstructure:"policy_file"`
	Mode   string `mapstructure:"mode"`
}

func (c *Config) Validate() error {
	if c.Module == "" || c.Policy == "" || (c.Mode != "block" && c.Mode != "mask") {
		return errors.New("expected wasm_file, policy_file and mode block or mask")
	}
	return nil
}

func NewFactory() processor.Factory {
	return processor.NewFactory(component.MustNewType("streamredact"),
		func() component.Config { return &Config{Mode: "block"} },
		processor.WithLogs(create, component.StabilityLevelAlpha))
}

type guard struct {
	next   consumer.Logs
	engine *sr.Engine
	mask   bool
}

func create(ctx context.Context, _ processor.Settings, cfg component.Config, next consumer.Logs) (processor.Logs, error) {
	c, ok := cfg.(*Config)
	if !ok || c == nil || next == nil || c.Validate() != nil {
		return nil, errors.New("invalid streamredact configuration")
	}
	module, err := os.ReadFile(c.Module)
	if err != nil {
		return nil, errors.New("cannot read streamredact module")
	}
	policy, err := os.ReadFile(c.Policy)
	if err != nil {
		return nil, errors.New("cannot read streamredact policy")
	}
	engine, err := sr.New(ctx, module, policy, 2)
	if err != nil {
		return nil, errors.New("cannot initialize streamredact")
	}
	return &guard{next, engine, c.Mode == "mask"}, nil
}

func (g *guard) Start(context.Context, component.Host) error { return nil }

func (g *guard) Shutdown(context.Context) error { return g.engine.Close() }

func (g *guard) Capabilities() consumer.Capabilities {
	return consumer.Capabilities{MutatesData: g.mask}
}

var denied = consumererror.NewPermanent(errors.New("streamredact rejected log batch"))

type batch struct {
	ctx       context.Context
	guard     *guard
	err       error
	remaining int
	fields    int
}

func (b *batch) check(data []byte, replace func(string)) {
	if b.err != nil {
		return
	}
	b.remaining -= len(data)
	b.fields--
	if b.remaining < 0 || b.fields < 0 {
		b.err = denied
		return
	}
	if len(data) == 0 {
		return
	}
	hit, err := b.guard.engine.ScanChunks(b.ctx, data)
	if err != nil {
		b.err = errors.New("streamredact inspection unavailable")
		return
	}
	if hit != nil {
		if !b.guard.mask || replace == nil {
			b.err = denied
			return
		}
		replace("[REDACTED]")
	}
}

func (b *batch) attrs(m pcommon.Map, depth int) {
	for k, v := range m.All() {
		b.check([]byte(k), nil)
		b.value(v, depth+1)
		if b.err != nil {
			return
		}
	}
}

func (b *batch) value(v pcommon.Value, depth int) {
	if b.err != nil {
		return
	}
	b.fields--
	if depth > 32 || b.fields < 0 {
		b.err = denied
		return
	}
	switch v.Type() {
	case pcommon.ValueTypeStr:
		b.check([]byte(v.Str()), v.SetStr)
	case pcommon.ValueTypeBytes:
		b.check(v.Bytes().AsRaw(), v.SetStr)
	case pcommon.ValueTypeSlice:
		for _, item := range v.Slice().All() {
			b.value(item, depth+1)
			if b.err != nil {
				return
			}
		}
	case pcommon.ValueTypeMap:
		b.attrs(v.Map(), depth)
	case pcommon.ValueTypeInt, pcommon.ValueTypeDouble, pcommon.ValueTypeBool:
		b.check([]byte(v.AsString()), v.SetStr)
	case pcommon.ValueTypeEmpty:
	default:
		b.err = denied
	}
}

func (g *guard) ConsumeLogs(ctx context.Context, logs plog.Logs) error {
	b := batch{ctx: ctx, guard: g, remaining: 8 << 20, fields: 65536}
	for _, r := range logs.ResourceLogs().All() {
		b.check([]byte(r.SchemaUrl()), nil)
		b.attrs(r.Resource().Attributes(), 0)
		if b.err != nil {
			return b.err
		}
		for _, s := range r.ScopeLogs().All() {
			b.check([]byte(s.SchemaUrl()), nil)
			b.check([]byte(s.Scope().Name()), nil)
			b.check([]byte(s.Scope().Version()), nil)
			b.attrs(s.Scope().Attributes(), 0)
			if b.err != nil {
				return b.err
			}
			for _, rec := range s.LogRecords().All() {
				b.check([]byte(rec.EventName()), rec.SetEventName)
				b.check([]byte(rec.SeverityText()), rec.SetSeverityText)
				b.value(rec.Body(), 0)
				b.attrs(rec.Attributes(), 0)
				if b.err != nil {
					return b.err
				}
			}
		}
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	return g.next.ConsumeLogs(ctx, logs)
}
