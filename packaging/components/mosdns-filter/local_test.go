package dnsfilter_test

import (
	"context"
	"testing"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/dnsfilter"
	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/IrineSistiana/mosdns/v5/plugin/executable/dual_selector"
	"github.com/IrineSistiana/mosdns/v5/plugin/executable/hosts"
	"github.com/IrineSistiana/mosdns/v5/plugin/executable/sequence"
	"github.com/miekg/dns"
)

func TestPatchedLocalActions(t *testing.T) {
	ctx := context.Background()
	h, err := hosts.NewHosts(&hosts.Args{Entries: []string{"local.test 192.0.2.1"}})
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]string{"local.test.": "local_hosts", "absent.test.": ""} {
		q := dnsfilter.TrackTestQuery(new(dns.Msg).SetQuestion(name, dns.TypeA))
		if err := h.Exec(ctx, q); err != nil || dnsfilter.QueryRouteForTest(q) != want {
			t.Fatalf("hosts %s: %v %s", name, err, dnsfilter.QueryRouteForTest(q))
		}
	}
	for _, qt := range []uint16{dns.TypeSVCB, dns.TypeHTTPS} {
		q := dnsfilter.TrackTestQuery(new(dns.Msg).SetQuestion("local.test.", qt))
		pong := sequence.ActionPong{}
		if err := pong.Exec(ctx, q, sequence.ChainWalker{}); err != nil || dnsfilter.QueryRouteForTest(q) != "local_policy" {
			t.Fatal("missing pong evidence", err)
		}
		qEmpty := dnsfilter.TrackTestQuery(new(dns.Msg).SetQuestion("local.test.", qt))
		pong.AllowErr = true
		if err := pong.Exec(ctx, qEmpty, sequence.ChainWalker{}); err != nil || dnsfilter.QueryRouteForTest(qEmpty) != "" {
			t.Fatal("pongerr must not invent policy evidence", err)
		}
	}
	// pongerr wrapping an existing upstream NXDOMAIN or NODATA keeps the upstream route.
	for _, rcode := range []int{dns.RcodeSuccess, dns.RcodeNameError} {
		q := dnsfilter.TrackTestQuery(new(dns.Msg).SetQuestion("nodata.test.", dns.TypeAAAA))
		upstream := new(dns.Msg).SetReply(q.Q())
		upstream.Rcode = rcode
		q.SetResponse(upstream)
		dnsfilter.ForwardResult(q, dnsfilter.ForwardStart(q), upstream, "forward_unbound", "udp://127.0.0.1:5304")
		pongerr := sequence.ActionPong{AllowErr: true}
		if err := pongerr.Exec(ctx, q, sequence.ChainWalker{}); err != nil {
			t.Fatal(err)
		}
		if got := dnsfilter.QueryRouteForTest(q); got != "unbound_forward" {
			t.Fatalf("pongerr lost upstream evidence for rcode=%d: got %q", rcode, got)
		}
	}
	// pongerr after a real forward failure keeps forward_failed.
	qFail := dnsfilter.TrackTestQuery(new(dns.Msg).SetQuestion("timeout.test.", dns.TypeA))
	var f dnsfilter.Failure
	f.Add(time.Now(), "force_forward", "udp://192.0.2.1:53", nil, context.DeadlineExceeded)
	f.Store(qFail, dnsfilter.ForwardStart(qFail))
	if err := (sequence.ActionPong{AllowErr: true}).Exec(ctx, qFail, sequence.ChainWalker{}); err != nil {
		t.Fatal(err)
	}
	if got := dnsfilter.QueryRouteForTest(qFail); got != "forward_failed" {
		t.Fatalf("pongerr must preserve forward_failed, got %q", got)
	}
}

func TestPatchedPreferIPv4(t *testing.T) {
	for _, haveA := range []bool{false, true} {
		answer := sequence.ExecutableFunc(func(_ context.Context, q *query_context.Context) error {
			r := new(dns.Msg).SetReply(q.Q())
			if haveA && q.Q().Question[0].Qtype == dns.TypeA {
				r.Answer = []dns.RR{&dns.A{Hdr: dns.RR_Header{Rrtype: dns.TypeA}}}
			}
			q.SetResponse(r)
			return nil
		})
		next := sequence.NewChainWalker([]*sequence.ChainNode{{E: answer}}, nil)
		q := dnsfilter.TrackTestQuery(new(dns.Msg).SetQuestion("local.test.", dns.TypeAAAA))
		if err := dual_selector.NewPreferIpv4(nil, false).Exec(context.Background(), q, next); err != nil {
			t.Fatal(err)
		}
		if got := dnsfilter.QueryRouteForTest(q); (got == "local_policy") != haveA {
			t.Fatalf("prefer_ipv4 reference answer=%v route=%s", haveA, got)
		}
	}
}
