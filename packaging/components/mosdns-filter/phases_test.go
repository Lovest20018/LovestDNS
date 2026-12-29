package dnsfilter

import (
	"context"
	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
	"testing"
	"time"
)

func TestEDNSVersionAndExtendedResponse(t *testing.T) {
	q := new(dns.Msg).SetQuestion("example.test.", dns.TypeA)
	var f *Filter
	if _, r := f.Begin(q); r != nil {
		t.Fatal("intercepted plain query")
	}
	if r := WireResponse(q, reply(q, 16)); r.Rcode != dns.RcodeServerFailure {
		t.Fatal("lost extended error")
	}
	q.SetEdns0(1232, true)
	if _, r := f.Begin(q); r != nil {
		t.Fatal("intercepted EDNS0")
	}
	restored := WireResponse(q, reply(q, 16))
	q.IsEdns0().SetVersion(1)
	_, bad := f.Begin(q)
	for _, r := range []*dns.Msg{bad, restored} {
		if r == nil {
			t.Fatal("no reply")
		}
		wire, err := r.Pack()
		var parsed dns.Msg
		if err != nil || parsed.Unpack(wire) != nil || parsed.Rcode != dns.RcodeBadVers || parsed.Id != q.Id || parsed.IsEdns0() == nil || parsed.IsEdns0().Version() != 0 || !parsed.IsEdns0().Do() {
			t.Fatalf("bad EDNS response %v %v", r, err)
		}
	}
}

func TestCheckBudget(t *testing.T) {
	ctx := context.Background()
	for _, tracked := range []bool{false, true} {
		q := query_context.NewContext(new(dns.Msg).SetQuestion("example.test.", dns.TypeAAAA))
		if tracked {
			q.StoreValue(traceKey, evidence{})
		}
		err := RunCheck(ctx, q, 300, func(sub context.Context, _ *query_context.Context) error {
			<-sub.Done()
			return nil // The frozen forward plugin swallows exchange errors.
		})
		yes, _ := CheckTimedOut(ctx, q)
		if err != nil || !yes {
			t.Fatalf("timeout must continue: %v", err)
		}
		r := reply(q.Q(), 0)
		ForwardResult(q, ForwardStart(q), r, "force_forward", "")
		PreferDone(q, ForwardStart(q))
		res := selected(q, r)
		if tracked && (res == nil || !res.CheckTimeout || res.AutoCheckMS == nil || *res.AutoCheckMS < 290 || res.PreferIPv4MS == nil) {
			t.Fatal("missing phase timing")
		}
		if !tracked && res != nil {
			t.Fatal("unexpected recording")
		}
	}
	for _, typ := range []uint16{dns.TypeA, dns.TypeTXT} {
		for _, d := range []int{0, 300, 500} {
			q := query_context.NewContext(new(dns.Msg).SetQuestion("example.test.", typ))
			err := RunCheck(ctx, q, d, func(sub context.Context, c *query_context.Context) error {
				_, limited := sub.Deadline()
				if limited != (typ == dns.TypeA && d != 0) {
					t.Fatal("wrong deadline scope")
				}
				c.SetResponse(reply(c.Q(), dns.RcodeNameError))
				return nil
			})
			if yes, _ := CheckTimedOut(ctx, q); err != nil || yes {
				t.Fatal("negative response triggered forward")
			}
		}
	}
	expired, cancel := context.WithTimeout(ctx, time.Nanosecond)
	defer cancel()
	<-expired.Done()
	q := query_context.NewContext(new(dns.Msg).SetQuestion("example.test.", dns.TypeA))
	if err := RunCheck(expired, q, 300, func(sub context.Context, _ *query_context.Context) error { return sub.Err() }); err == nil || phases(q).timeout {
		t.Fatal("parent cancellation masked")
	}
}
