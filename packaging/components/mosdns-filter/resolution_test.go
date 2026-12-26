package dnsfilter

import (
	"context"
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
	ForwardResult(copyCtx, time.Now(), r, "", "https://example.test/private")
	if selected(copyCtx, r).Route != "other_upstream" || selected(ctx, r).Route != "mosdns_stale" {
		t.Fatal("background refresh altered the original evidence")
	}
	if selected(ctx, new(dns.Msg)) != nil {
		t.Fatal("replaced response cannot inherit evidence")
	}
	original := portBase
	defer func() { portBase = original }()
	portBase = 7001
	ForwardResult(ctx, ForwardStart(ctx), r, "forward_unbound", "udp://127.0.0.1:7004")
	if got := selected(ctx, r); got.Route != "unbound_forward" || got.UpstreamMS == nil {
		t.Fatalf("wrong selected path: %v", got)
	}
	var f Failure
	f.Add(time.Now(), "forward_unbound", "udp://127.0.0.1:7002", nil, context.DeadlineExceeded)
	if f.Reason != "timeout" || f.Channel != "dnscrypt" {
		t.Fatal(f)
	}
	r.Rcode = 3
	var negative Failure
	negative.Add(time.Now(), "forward_unbound", "udp://127.0.0.1:7001", r, nil)
	if negative.Reason != "rejected" || *negative.Code != 3 {
		t.Fatal(negative)
	}
	f.Add(time.Now(), "forward_unbound", "udp://127.0.0.1:7001", r, nil)
	if f.Reason != "mixed" || f.Channel != "multiple" || f.Code != nil {
		t.Fatal(f)
	}
	f.Store(ctx, ForwardStart(ctx))
	if got := selected(ctx, nil); got.Route != "forward_failed" {
		t.Fatal("missing failed exchange")
	}
}

func TestRoutingEvidence(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7001
	for _, tc := range []struct{ seq, tag, addr, route, why string }{
		{"try_cn_fall", "cn_test", "127.0.0.1:7001", "unbound_raw", "cn_fallback"},
		{"try_cn_fall", "cn_test", "192.0.2.1", "cn_fallback", "cn_fallback"},
		{"main_sequence", "local_unbound_fall", "127.0.0.1:7001", "unbound_raw", "cn_local"},
		{"f_force_forward_list", "force_forward", "127.0.0.1:7002", "custom_forward", "force_forward_list"},
		{"f_global_mark", "force_forward", "192.0.2.1", "custom_forward", "auto_forward"},
		{"f_force_dnscrypt_list", "forward_unbound", "127.0.0.1:7004", "unbound_forward", ""},
		{"f_local_unbound", "local_unbound", "127.0.0.1:7001", "unbound_raw", "force_recurse_list"},
		{"not_a_aaaa", "forward_unbound", "127.0.0.1:7003", "dnscrypt_socks", "non_a_aaaa"},
		{"suite_zone_x", "suite_zone_x_forward", "127.0.0.1:7001", "other_upstream", "custom_mod"},
		{"private", "private", "127.0.0.1:7001", "other_upstream", ""},
	} {
		t.Run(tc.seq+tc.route, func(t *testing.T) {
			ctx := query_context.NewContext(new(dns.Msg))
			evaluation{grant: &grant{}}.Track(ctx)
			Step(ctx, tc.seq, tc.tag)
			r := new(dns.Msg)
			ForwardResult(ctx, ForwardStart(ctx), r, tc.tag, tc.addr)
			if got := selected(ctx, r); got.Route != tc.route || got.Trigger != tc.why {
				t.Fatalf("%+v", got)
			}
			var f Failure
			f.Add(time.Now(), tc.tag, tc.addr, nil, context.DeadlineExceeded)
			f.Store(ctx, time.Now())
			if got := selected(ctx, nil); got.Failure.Channel != tc.route || (tc.why == "cn_local" && got.Trigger != "") {
				t.Fatal(got)
			}
			CacheResult(ctx, r, false)
			if selected(ctx, r).Trigger != "" {
				t.Fatal("cache inherited a trigger")
			}
		})
	}
}

func TestAutoForward(t *testing.T) {
	for _, seq := range []string{"main_sequence", "try_auto_check"} {
		ctx := query_context.NewContext(new(dns.Msg))
		evaluation{grant: &grant{}}.Track(ctx)
		Step(ctx, seq, "local_unbound")
		Step(ctx, "f_force_forward_list", "force_forward")
		if trigger(ctx, true) != "auto_forward" {
			t.Fatal(seq)
		}
	}
}

func TestStepJumpStateSurvivesUntaggedActions(t *testing.T) {
	ctx := query_context.NewContext(new(dns.Msg))
	evaluation{grant: &grant{}}.Track(ctx)
	Step(ctx, "f_force_forward_list", "")
	// The drop_resp action has no fixed tag and must not clear the jump reason.
	Step(ctx, "f_force_forward_list", "force_forward")
	if got := trigger(ctx, true); got != "force_forward_list" {
		t.Fatalf("force-list trigger was lost: %q", got)
	}
	ctx = query_context.NewContext(new(dns.Msg))
	evaluation{grant: &grant{}}.Track(ctx)
	Step(ctx, "f_global_mark", "")
	Step(ctx, "f_global_mark", "force_forward")
	if got := trigger(ctx, true); got != "auto_forward" {
		t.Fatalf("auto trigger was lost: %q", got)
	}
}

func TestNoInheritedTrigger(t *testing.T) {
	ctx := query_context.NewContext(new(dns.Msg))
	evaluation{grant: &grant{}}.Track(ctx)
	Step(ctx, "not_a_aaaa", "local_unbound")
	Step(ctx, "main_sequence", "another")
	if trigger(ctx, true) != "" {
		t.Fatal("unrelated exchange inherited a trigger")
	}
	var f Failure
	f.Add(time.Now(), "cn_test", "", nil, context.Canceled)
	if f.Channel != "unknown" {
		t.Fatal("cancelled race has no selected endpoint")
	}
}

func TestDNSCryptJump(t *testing.T) {
	for _, tc := range []struct {
		seq         string
		conditional bool
		want        string
	}{
		{"main_sequence", true, "force_dnscrypt_list"},
		{"main_sequence", false, "overseas_fallback"},
		{"f_global_mark", false, "global_mark"},
	} {
		ctx := query_context.NewContext(new(dns.Msg))
		evaluation{grant: &grant{}}.Track(ctx)
		DNSCryptJump(ctx, tc.seq, tc.conditional)
		Step(ctx, "f_force_dnscrypt_list", "")
		for _, tag := range []string{"forward_unbound", "forward_dnscrypt"} {
			Step(ctx, "f_force_dnscrypt_list", tag)
			if got := trigger(ctx, true); got != tc.want {
				t.Errorf("%s: want %s got %s", tag, tc.want, got)
			}
		}
	}
}

func TestLocalEvidence(t *testing.T) {
	ctx := query_context.NewContext(new(dns.Msg).SetQuestion("example.test.", dns.TypeHTTPS))
	r := new(dns.Msg)
	LocalResult(ctx, r, false)
	if selected(ctx, r) != nil {
		t.Fatal("disabled recording")
	}
	evaluation{grant: &grant{}}.Track(ctx)
	if selected(ctx, r) != nil {
		t.Fatal("HTTPS type alone cannot prove a policy response")
	}
	for hosts, want := range map[bool]string{true: "local_hosts", false: "local_policy"} {
		LocalResult(ctx, r, hosts)
		got := selected(ctx, r)
		if got == nil || got.Route != want || got.UpstreamMS != nil || selected(ctx, r.Copy()) != nil {
			t.Fatalf("wrong local evidence: %+v", got)
		}
	}
}

func TestUnanimousNXDOMAINIsNotForwardFailure(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7001

	nx := new(dns.Msg)
	nx.Rcode = dns.RcodeNameError

	// Multi-upstream cn_test returning unanimous NXDOMAIN resolves as cn_fallback.
	ctx := query_context.NewContext(new(dns.Msg))
	evaluation{grant: &grant{}}.Track(ctx)
	Step(ctx, "try_cn_fall", "cn_test")
	var f Failure
	f.Add(time.Now(), "cn_test", "udp://127.0.0.1:7001", nx, nil)
	f.Add(time.Now(), "cn_test", "udp://223.5.5.5:53", nx, nil)
	f.Store(ctx, ForwardStart(ctx))
	got := selected(ctx, nx)
	if got == nil || got.Route != "cn_fallback" || got.Trigger != "cn_fallback" || got.Failure != nil {
		t.Fatalf("expected cn_fallback for unanimous NXDOMAIN, got %+v", got)
	}
	// If no response or a different rcode is emitted, do not falsely attribute it.
	if selected(ctx, nil) != nil || selected(ctx, new(dns.Msg)) != nil {
		t.Fatal("unanimous NXDOMAIN must only match an NXDOMAIN response")
	}

	// SERVFAIL (rcode 2) must remain forward_failed.
	sf := new(dns.Msg)
	sf.Rcode = dns.RcodeServerFailure
	ctx = query_context.NewContext(new(dns.Msg))
	evaluation{grant: &grant{}}.Track(ctx)
	Step(ctx, "try_cn_fall", "cn_test")
	var fail Failure
	fail.Add(time.Now(), "cn_test", "udp://223.5.5.5:53", sf, nil)
	fail.Store(ctx, ForwardStart(ctx))
	got = selected(ctx, sf)
	if got == nil || got.Route != "forward_failed" || got.Failure == nil || got.Failure.Reason != "rejected" || *got.Failure.Code != 2 {
		t.Fatalf("SERVFAIL must stay forward_failed, got %+v", got)
	}

	// Mixed timeout + NXDOMAIN must remain forward_failed.
	ctx = query_context.NewContext(new(dns.Msg))
	evaluation{grant: &grant{}}.Track(ctx)
	Step(ctx, "try_cn_fall", "cn_test")
	var mixed Failure
	mixed.Add(time.Now(), "cn_test", "udp://127.0.0.1:7001", nil, context.DeadlineExceeded)
	mixed.Add(time.Now(), "cn_test", "udp://223.5.5.5:53", nx, nil)
	mixed.Store(ctx, ForwardStart(ctx))
	got = selected(ctx, nx)
	if got == nil || got.Route != "forward_failed" || got.Failure == nil || got.Failure.Reason != "mixed" {
		t.Fatalf("mixed timeout + NXDOMAIN must stay forward_failed, got %+v", got)
	}
}

// Test-only bridge for exercising the patched plugins without the recorder socket.
func TrackTestQuery(q *dns.Msg) *query_context.Context {
	ctx := query_context.NewContext(q)
	evaluation{grant: &grant{}}.Track(ctx)
	return ctx
}

func QueryRouteForTest(ctx *query_context.Context) string {
	if result := selected(ctx, ctx.R()); result != nil {
		return result.Route
	}
	return ""
}
