package collector

import (
	"context"
	"os"
	"path/filepath"
	"testing"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/processor"
)

func TestCollector(t *testing.T) {
	ctx := context.Background()
	file := filepath.Join(t.TempDir(), "policy.json")
	if err := os.WriteFile(file, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 0600); err != nil {
		t.Fatal(err)
	}
	module := os.Getenv("STREAMREDACT_WASM")
	if module == "" {
		module = "../../bindings/wasm/target/wasm32-unknown-unknown/release/streamredact_wasm.wasm"
	}
	f := NewFactory()
	for _, mode := range []string{"block", "mask"} {
		t.Run(mode, func(t *testing.T) {
			count := 0
			next, err := consumer.NewLogs(func(_ context.Context, logs plog.Logs) error {
				count++
				r := logs.ResourceLogs().At(0)
				records := r.ScopeLogs().At(0).LogRecords()
				if records.At(0).Body().Str() != "public" {
					t.Fatal("public record changed")
				}
				if records.Len() > 1 {
					v, _ := r.Resource().Attributes().Get("nested")
					if v.Slice().At(0).Str() != "[REDACTED]" || records.At(1).Body().Str() != "[REDACTED]" {
						t.Fatal("unmasked output")
					}
				}
				return nil
			})
			if err != nil {
				t.Fatal(err)
			}
			cfg := &Config{module, file, mode}
			p, err := f.CreateLogs(ctx, processor.Settings{ID: component.NewID(f.Type())}, cfg, next)
			if err != nil {
				t.Fatal(err)
			}
			if err = p.Start(ctx, nil); err != nil {
				t.Fatal(err)
			}
			defer p.Shutdown(ctx)
			if p.Capabilities().MutatesData != (mode == "mask") {
				t.Fatal("wrong ownership")
			}
			logs := plog.NewLogs()
			r := logs.ResourceLogs().AppendEmpty()
			records := r.ScopeLogs().AppendEmpty().LogRecords()
			records.AppendEmpty().Body().SetStr("public")
			if err = p.ConsumeLogs(ctx, logs); err != nil || count != 1 {
				t.Fatal(err, count)
			}
			records.AppendEmpty().Body().SetEmptyBytes().FromRaw([]byte("DEMO-123456"))
			if mode == "mask" {
				r.Resource().Attributes().PutEmptySlice("nested").AppendEmpty().SetStr("DEMO-654321")
			}
			err = p.ConsumeLogs(ctx, logs)
			if mode == "mask" {
				if err != nil || count != 2 {
					t.Fatal(err, count)
				}
			} else if !consumererror.IsPermanent(err) || count != 1 {
				t.Fatal(err, count)
			}
			before := count
			r.Resource().Attributes().PutStr("DEMO-000000", "ok")
			if err = p.ConsumeLogs(ctx, logs); !consumererror.IsPermanent(err) || count != before {
				t.Fatal("unsafe attribute key forwarded")
			}
			r.Resource().Attributes().Clear()
			rec := records.At(1)
			v := rec.Body()
			for range 34 {
				v = v.SetEmptySlice().AppendEmpty()
			}
			if err = p.ConsumeLogs(ctx, logs); !consumererror.IsPermanent(err) || count != before {
				t.Fatal("depth limit ignored")
			}
		})
	}
}

func TestRejectUnknownMode(t *testing.T) {
	if (&Config{"module", "policy", "pass"}).Validate() == nil {
		t.Fatal("invalid configuration")
	}
}
