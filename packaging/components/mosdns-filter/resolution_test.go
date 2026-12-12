package dnsfilter

import (
	"testing"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

func TestResolution(t *testing.T) {
	ctx := query_context.NewContext(new(dns.Msg))
	r := new(dns.Msg)
	CacheResult(ctx, r, false)
	if !ForwardStart(ctx).IsZero() || selected(ctx, r) != nil {
		t.Fatal("recording must be opt-in")
	}
	evaluation{grant: &grant{}}.Track(ctx)
	CacheResult(ctx, r, true)
	copyCtx := ctx.Copy()
	ForwardResult(copyCtx, time.Now(), r, "https://example.test/private")
	if selected(copyCtx, r).Route != "other_upstream" || selected(ctx, r).Route != "mosdns_stale" {
		t.Fatal("background refresh altered the original evidence")
	}
	if selected(ctx, new(dns.Msg)) != nil {
		t.Fatal("replaced response cannot inherit evidence")
	}
	original := portBase
	defer func() { portBase = original }()
	portBase = 7001
	ForwardResult(ctx, ForwardStart(ctx), r, "udp://127.0.0.1:7004")
	if got := selected(ctx, r); got.Route != "unbound_forward" || got.UpstreamMS == nil {
		t.Fatalf("wrong selected path: %v", got)
	}
	ForwardResult(ctx, ForwardStart(ctx), nil, "")
	if got := selected(ctx, nil); got.Route != "forward_failed" {
		t.Fatal("missing failed exchange")
	}
}
