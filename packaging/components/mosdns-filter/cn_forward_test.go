package dnsfilter

import (
	"context"
	"errors"
	"net"
	"sync/atomic"
	"testing"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

func makeNX(name string, qtype uint16, cnameTarget, soaZone string) *dns.Msg {
	q := new(dns.Msg).SetQuestion(name, qtype)
	r := new(dns.Msg)
	r.SetRcode(q, dns.RcodeNameError)
	if cnameTarget != "" {
		r.Answer = append(r.Answer, &dns.CNAME{
			Hdr:    dns.RR_Header{Name: name, Rrtype: dns.TypeCNAME, Class: dns.ClassINET, Ttl: 60},
			Target: cnameTarget,
		})
	}
	if soaZone != "" {
		r.Ns = append(r.Ns, &dns.SOA{
			Hdr:     dns.RR_Header{Name: soaZone, Rrtype: dns.TypeSOA, Class: dns.ClassINET, Ttl: 60},
			Ns:      "ns1." + soaZone,
			Mbox:    "hostmaster." + soaZone,
			Serial:  1,
			Refresh: 300,
			Retry:   60,
			Expire:  3600,
			Minttl:  60,
		})
	}
	return r
}

func makeA(name, ip string, ttl uint32) *dns.Msg {
	q := new(dns.Msg).SetQuestion(name, dns.TypeA)
	r := new(dns.Msg)
	r.SetReply(q)
	r.Answer = append(r.Answer, &dns.A{
		Hdr: dns.RR_Header{Name: name, Rrtype: dns.TypeA, Class: dns.ClassINET, Ttl: ttl},
		A:   net.ParseIP(ip),
	})
	return r
}

func TestCNForwardFastRawAndFlush(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7101

	var rawCalls, pubCalls atomic.Int32
	var flushed string
	upstreams := []CNUpstream{
		{Addr: "udp://223.5.5.5:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			pubCalls.Add(1)
			return makeA("fast.cn.", "223.5.5.5", 60), nil
		}},
		{Addr: "udp://127.0.0.1:7101", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			rawCalls.Add(1)
			return makeA("fast.cn.", "114.114.114.114", 0), nil
		}},
	}
	ctx := TrackTestQuery(new(dns.Msg).SetQuestion("fast.cn.", dns.TypeA))
	r, err := RunCNForward(context.Background(), ctx, upstreams, 30, time.Second, true, func(d string) { flushed = d })
	if err != nil || r == nil || r.Rcode != dns.RcodeSuccess {
		t.Fatalf("expected fast raw success, got r=%v err=%v", r, err)
	}
	if rawCalls.Load() != 1 || pubCalls.Load() != 0 {
		t.Fatalf("expected 1 raw call and 0 public calls, got raw=%d pub=%d", rawCalls.Load(), pubCalls.Load())
	}
	if flushed != "fast.cn." {
		t.Fatalf("expected flush for fast raw TTL=0, got %q", flushed)
	}
	res := selected(ctx, r)
	if res == nil || res.Route != "unbound_raw" || res.Trigger != "cn_local" || res.ResponseOrigin != "upstream" || res.RawWaitMS == nil {
		t.Fatalf("unexpected resolution: %+v", res)
	}
}

func TestCNForwardStaggerSingleRawAndNoPublicFlush(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7101

	var rawCalls, pub1Calls, pub2Calls atomic.Int32
	var flushed atomic.Int32
	pub2Entered := make(chan struct{})
	upstreams := []CNUpstream{
		{Addr: "udp://127.0.0.1:7101", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			rawCalls.Add(1)
			select {
			case <-time.After(300 * time.Millisecond):
				return makeA("slowraw.cn.", "114.114.114.114", 0), nil
			case <-ctx.Done():
				return nil, ctx.Err()
			}
		}},
		// Duplicate Raw address must be ignored, not treated as public.
		{Addr: "udp://127.0.0.1:7101", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			rawCalls.Add(1)
			return nil, errors.New("duplicate raw must never run")
		}},
		{Addr: "udp://223.5.5.5:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			pub1Calls.Add(1)
			select {
			case <-pub2Entered:
			case <-ctx.Done():
				return nil, ctx.Err()
			}
			return makeA("slowraw.cn.", "223.5.5.5", 0), nil
		}},
		{Addr: "udp://119.29.29.29:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			pub2Calls.Add(1)
			close(pub2Entered)
			<-ctx.Done()
			return nil, ctx.Err()
		}},
	}
	ctx := TrackTestQuery(new(dns.Msg).SetQuestion("slowraw.cn.", dns.TypeA))
	r, err := RunCNForward(context.Background(), ctx, upstreams, 3, time.Second, true, func(string) { flushed.Add(1) })
	if err != nil || r == nil || r.Rcode != dns.RcodeSuccess {
		t.Fatalf("expected public NOERROR, got r=%v err=%v", r, err)
	}
	if rawCalls.Load() != 1 || pub1Calls.Load() != 1 || pub2Calls.Load() != 1 {
		t.Fatalf("expected single raw + both publics, got raw=%d p1=%d p2=%d", rawCalls.Load(), pub1Calls.Load(), pub2Calls.Load())
	}
	if flushed.Load() != 0 {
		t.Fatalf("public TTL=0 must never trigger local raw flush")
	}
	res := selected(ctx, r)
	if res == nil || res.Route != "cn_fallback" || res.Trigger != "cn_fallback" || res.ResponseOrigin != "upstream" {
		t.Fatalf("unexpected resolution: %+v", res)
	}
}

func TestCNForwardConsensusNXDOMAINEarlyStopAndUnmarkedConservative(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7101

	target := "pull.douyincdn.com.d.live.cdn.chinamobile.com."
	makeUpstreams := func(rawReply func(context.Context) (*dns.Msg, error)) []CNUpstream {
		return []CNUpstream{
			{Addr: "udp://127.0.0.1:7101", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
				return rawReply(ctx)
			}},
			{Addr: "udp://223.5.5.5:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
				time.Sleep(10 * time.Millisecond)
				return makeNX("pull.douyincdn.com.", dns.TypeA, target, "chinamobile.com."), nil
			}},
			{Addr: "udp://119.29.29.29:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
				time.Sleep(12 * time.Millisecond)
				return makeNX("pull.douyincdn.com.", dns.TypeA, target, "chinamobile.com."), nil
			}},
		}
	}

	// 1) CN-marked domain: 2 public credible NXDOMAIN with matching CNAME & SOA early-stops slow Raw.
	q := new(dns.Msg).SetQuestion("pull.douyincdn.com.", dns.TypeA)
	ctx := TrackTestQuery(q)
	_ = MarkCN(context.Background(), ctx)
	start := time.Now()
	r, err := RunCNForward(context.Background(), ctx, makeUpstreams(func(c context.Context) (*dns.Msg, error) {
		select {
		case <-time.After(800 * time.Millisecond):
			return makeNX("pull.douyincdn.com.", dns.TypeA, target, "chinamobile.com."), nil
		case <-c.Done():
			return nil, c.Err()
		}
	}), 3, 2*time.Second, false, nil)
	elapsed := time.Since(start)
	if err != nil || r == nil || r.Rcode != dns.RcodeNameError || len(r.Answer) == 0 || len(r.Ns) == 0 {
		t.Fatalf("expected early credible NXDOMAIN with CNAME+SOA, got r=%v err=%v", r, err)
	}
	if elapsed > 300*time.Millisecond {
		t.Fatalf("expected early stop, took %v", elapsed)
	}
	res := selected(ctx, r)
	if res == nil || res.Route != "cn_fallback" || res.ResponseOrigin != "upstream" || res.CNNegativeVotes == nil || *res.CNNegativeVotes != 2 {
		t.Fatalf("unexpected resolution: %+v", res)
	}

	// 2) Unmarked domain: must NOT early-stop on 2 public NXDOMAIN; waits for Raw NOERROR!
	ctx2 := TrackTestQuery(new(dns.Msg).SetQuestion("pull.douyincdn.com.", dns.TypeA))
	r2, err2 := RunCNForward(context.Background(), ctx2, makeUpstreams(func(c context.Context) (*dns.Msg, error) {
		time.Sleep(60 * time.Millisecond)
		return makeA("pull.douyincdn.com.", "1.2.3.4", 60), nil
	}), 3, time.Second, false, nil)
	if err2 != nil || r2 == nil || r2.Rcode != dns.RcodeSuccess {
		t.Fatalf("unmarked domain must wait for Raw NOERROR, got r=%v err=%v", r2, err2)
	}
}

func TestCNForwardTotalFailureAndParentDeadlineReturnSERVFAILForCNMarked(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7101

	upstreams := []CNUpstream{
		{Addr: "udp://127.0.0.1:7101", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			<-ctx.Done()
			return nil, ctx.Err()
		}},
		{Addr: "udp://223.5.5.5:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			sf := new(dns.Msg)
			sf.SetRcode(m, dns.RcodeServerFailure)
			return sf, nil
		}},
		{Addr: "udp://119.29.29.29:53", Exchange: func(ctx context.Context, m *dns.Msg) (*dns.Msg, error) {
			return nil, errors.New("network down")
		}},
	}
	// 1) Normal timeout -> explicit SERVFAIL for CN-marked.
	ctx := TrackTestQuery(new(dns.Msg).SetQuestion("fail.cn.", dns.TypeA))
	_ = MarkCN(context.Background(), ctx)
	r, err := RunCNForward(context.Background(), ctx, upstreams, 3, 120*time.Millisecond, false, nil)
	if err != nil || r == nil || r.Rcode != dns.RcodeServerFailure {
		t.Fatalf("expected explicit SERVFAIL for CN-marked total failure, got r=%v err=%v", r, err)
	}
	res := selected(ctx, r)
	if res == nil || res.Route != "forward_failed" || res.ResponseOrigin != "failure_synthesized" {
		t.Fatalf("expected forward_failed + failure_synthesized, got %+v", res)
	}

	// 2) Parent entry DeadlineExceeded arriving BEFORE QUERY_TIME -> still explicit SERVFAIL (never fake NXDOMAIN!).
	parentCtx, cancel := context.WithTimeout(context.Background(), 60*time.Millisecond)
	defer cancel()
	ctxDeadline := TrackTestQuery(new(dns.Msg).SetQuestion("deadline.cn.", dns.TypeA))
	_ = MarkCN(parentCtx, ctxDeadline)
	rD, errD := RunCNForward(parentCtx, ctxDeadline, upstreams, 3, 5*time.Second, false, nil)
	if errD != nil || rD == nil || rD.Rcode != dns.RcodeServerFailure {
		t.Fatalf("parent deadline on CN-marked domain must return SERVFAIL, got r=%v err=%v", rD, errD)
	}

	// 3) Unmarked total failure -> nil, err so main_sequence can continue to overseas fallback.
	ctx2 := TrackTestQuery(new(dns.Msg).SetQuestion("fail.example.org.", dns.TypeA))
	r2, err2 := RunCNForward(context.Background(), ctx2, upstreams, 3, 120*time.Millisecond, false, nil)
	if err2 == nil || r2 != nil {
		t.Fatalf("expected nil response for unmarked total failure, got r=%v err=%v", r2, err2)
	}
}

func TestCNForwardRecordingToggleNeverChangesDNSOutcome(t *testing.T) {
	original := portBase
	defer func() { portBase = original }()
	portBase = 7101

	scenarios := []struct {
		name      string
		wantRcode int
		upstreams []CNUpstream
	}{
		{
			name:      "unanimous_nxdomain_without_soa",
			wantRcode: dns.RcodeNameError,
			upstreams: []CNUpstream{
				{Addr: "udp://127.0.0.1:7101", Exchange: func(_ context.Context, m *dns.Msg) (*dns.Msg, error) {
					return makeNX("nosoa.cn.", dns.TypeA, "", ""), nil
				}},
				{Addr: "udp://223.5.5.5:53", Exchange: func(_ context.Context, m *dns.Msg) (*dns.Msg, error) {
					return makeNX("nosoa.cn.", dns.TypeA, "", ""), nil
				}},
				{Addr: "udp://119.29.29.29:53", Exchange: func(_ context.Context, m *dns.Msg) (*dns.Msg, error) {
					return makeNX("nosoa.cn.", dns.TypeA, "", ""), nil
				}},
			},
		},
		{
			name:      "mixed_nxdomain_and_servfail",
			wantRcode: dns.RcodeServerFailure,
			upstreams: []CNUpstream{
				{Addr: "udp://127.0.0.1:7101", Exchange: func(_ context.Context, m *dns.Msg) (*dns.Msg, error) {
					sf := new(dns.Msg)
					sf.SetRcode(m, dns.RcodeServerFailure)
					return sf, nil
				}},
				{Addr: "udp://223.5.5.5:53", Exchange: func(_ context.Context, m *dns.Msg) (*dns.Msg, error) {
					return makeNX("mixed.cn.", dns.TypeA, "", ""), nil
				}},
			},
		},
		{
			name:      "all_timeout",
			wantRcode: dns.RcodeServerFailure,
			upstreams: []CNUpstream{
				{Addr: "udp://127.0.0.1:7101", Exchange: func(c context.Context, _ *dns.Msg) (*dns.Msg, error) {
					<-c.Done()
					return nil, c.Err()
				}},
				{Addr: "udp://223.5.5.5:53", Exchange: func(c context.Context, _ *dns.Msg) (*dns.Msg, error) {
					<-c.Done()
					return nil, c.Err()
				}},
			},
		},
	}

	for _, sc := range scenarios {
		t.Run(sc.name, func(t *testing.T) {
			q := new(dns.Msg).SetQuestion("nosoa.cn.", dns.TypeA)
			ctxOn := TrackTestQuery(q.Copy())
			_ = MarkCN(context.Background(), ctxOn)
			rOn, errOn := RunCNForward(context.Background(), ctxOn, sc.upstreams, 3, 60*time.Millisecond, false, nil)

			ctxOff := query_context.NewContext(q.Copy())
			_ = MarkCN(context.Background(), ctxOff)
			rOff, errOff := RunCNForward(context.Background(), ctxOff, sc.upstreams, 3, 60*time.Millisecond, false, nil)

			if (errOn == nil) != (errOff == nil) || rOn == nil || rOff == nil || rOn.Rcode != sc.wantRcode || rOff.Rcode != sc.wantRcode {
				t.Fatalf("recording toggle altered outcome: on=(%v,%v) off=(%v,%v) want=%d", rOn, errOn, rOff, errOff, sc.wantRcode)
			}
		})
	}
}

func TestCredibleNXDOMAINSemanticGuards(t *testing.T) {
	q := new(dns.Msg).SetQuestion("bad.cn.", dns.TypeA)

	// 1) Missing Question section must be rejected.
	noQ := makeNX("bad.cn.", dns.TypeA, "", "cn.")
	noQ.Question = nil
	if _, _, ok := CredibleNXDOMAIN(q, noQ); ok {
		t.Fatal("missing Question must be rejected")
	}

	// 2) Wrong SOA Class (CH instead of IN) must not count as valid SOA.
	chSOA := makeNX("bad.cn.", dns.TypeA, "", "cn.")
	chSOA.Ns[0].(*dns.SOA).Hdr.Class = dns.ClassCHAOS
	if _, hasSOA, ok := CredibleNXDOMAIN(q, chSOA); !ok || hasSOA {
		t.Fatalf("CH-class SOA must not count as valid IN SOA: hasSOA=%v ok=%v", hasSOA, ok)
	}

	// 3) Conflicting CNAMEs for the same owner must be rejected.
	conflict := makeNX("bad.cn.", dns.TypeA, "a.cn.", "cn.")
	conflict.Answer = append(conflict.Answer, &dns.CNAME{
		Hdr:    dns.RR_Header{Name: "bad.cn.", Rrtype: dns.TypeCNAME, Class: dns.ClassINET, Ttl: 60},
		Target: "b.cn.",
	})
	if _, _, ok := CredibleNXDOMAIN(q, conflict); ok {
		t.Fatal("conflicting CNAMEs must be rejected")
	}

	// 4) Unfinished >16-hop CNAME chain must be rejected.
	deep := new(dns.Msg)
	deep.SetRcode(q, dns.RcodeNameError)
	cur := "bad.cn."
	for i := 0; i < 18; i++ {
		next := "h" + string(rune('a'+i)) + ".cn."
		deep.Answer = append(deep.Answer, &dns.CNAME{
			Hdr:    dns.RR_Header{Name: cur, Rrtype: dns.TypeCNAME, Class: dns.ClassINET, Ttl: 60},
			Target: next,
		})
		cur = next
	}
	if _, _, ok := CredibleNXDOMAIN(q, deep); ok {
		t.Fatal(">16-hop CNAME chain must be rejected")
	}
}

func TestPassiveCNEvidenceAndShadowCheck(t *testing.T) {
	BindCNCountryLookup(func(ip net.IP) string {
		if ip.String() == "120.253.245.149" {
			return "CN"
		}
		return "US"
	})
	defer BindCNCountryLookup(nil)

	checkShadow := func(name string, target string) string {
		qAAAA := new(dns.Msg).SetQuestion(name, dns.TypeAAAA)
		ctxAAAA := TrackTestQuery(qAAAA)
		nodata := new(dns.Msg)
		nodata.SetReply(qAAAA)
		if target != "" {
			nodata.Answer = append(nodata.Answer, &dns.CNAME{
				Hdr:    dns.RR_Header{Name: name, Rrtype: dns.TypeCNAME, Class: dns.ClassINET, Ttl: 60},
				Target: target,
			})
		}
		soaOwner := "samsung.cn."
		if target != "" {
			soaOwner = target
		}
		nodata.Ns = append(nodata.Ns, &dns.SOA{
			Hdr: dns.RR_Header{Name: soaOwner, Rrtype: dns.TypeSOA, Class: dns.ClassINET, Ttl: 60},
		})
		ctxAAAA.SetResponse(nodata)
		LocalResult(ctxAAAA, nodata, false)
		ShadowCheckCNAAAA(context.Background(), ctxAAAA)
		if res := selected(ctxAAAA, nodata); res != nil {
			return res.CNAAAAShadow
		}
		return ""
	}

	// 1) Pure CN A record populates passive evidence.
	qA := new(dns.Msg).SetQuestion("api.account.samsung.cn.", dns.TypeA)
	ctxA := query_context.NewContext(qA)
	ObserveCNAEvidence(ctxA, makeA("api.account.samsung.cn.", "120.253.245.149", 30))
	if got := checkShadow("api.account.samsung.cn.", ""); got != "hit" {
		t.Fatalf("expected hit, got %q", got)
	}

	// 2) Truncated A response must clear prior evidence!
	trunc := makeA("api.account.samsung.cn.", "120.253.245.149", 30)
	trunc.Truncated = true
	ObserveCNAEvidence(ctxA, trunc)
	if got := checkShadow("api.account.samsung.cn.", ""); got != "miss" {
		t.Fatalf("truncated A response must invalidate prior evidence, got %q", got)
	}

	// 3) CNAME TTL=0 with A TTL=60 must NOT populate evidence!
	qC := new(dns.Msg).SetQuestion("cname0.samsung.cn.", dns.TypeA)
	ctxC := query_context.NewContext(qC)
	rC0 := new(dns.Msg)
	rC0.SetReply(qC)
	rC0.Answer = []dns.RR{
		&dns.CNAME{Hdr: dns.RR_Header{Name: "cname0.samsung.cn.", Rrtype: dns.TypeCNAME, Class: dns.ClassINET, Ttl: 0}, Target: "edge.samsung.cn."},
		&dns.A{Hdr: dns.RR_Header{Name: "edge.samsung.cn.", Rrtype: dns.TypeA, Class: dns.ClassINET, Ttl: 60}, A: net.ParseIP("120.253.245.149")},
	}
	ObserveCNAEvidence(ctxC, rC0)
	if got := checkShadow("cname0.samsung.cn.", "edge.samsung.cn."); got != "miss" {
		t.Fatalf("CNAME TTL=0 must not populate evidence, got %q", got)
	}

	// 4) Unrelated A owner (not matching terminal CNAME target) must not populate evidence!
	rWrongOwner := new(dns.Msg)
	rWrongOwner.SetReply(qC)
	rWrongOwner.Answer = []dns.RR{
		&dns.CNAME{Hdr: dns.RR_Header{Name: "cname0.samsung.cn.", Rrtype: dns.TypeCNAME, Class: dns.ClassINET, Ttl: 30}, Target: "edge.samsung.cn."},
		&dns.A{Hdr: dns.RR_Header{Name: "unrelated.samsung.cn.", Rrtype: dns.TypeA, Class: dns.ClassINET, Ttl: 60}, A: net.ParseIP("120.253.245.149")},
	}
	ObserveCNAEvidence(ctxC, rWrongOwner)
	if got := checkShadow("cname0.samsung.cn.", "edge.samsung.cn."); got != "miss" {
		t.Fatalf("unrelated A owner must not populate evidence, got %q", got)
	}

	// 5) Mixed CN + US A record must invalidate evidence.
	ObserveCNAEvidence(ctxA, makeA("api.account.samsung.cn.", "120.253.245.149", 30))
	mixed := makeA("api.account.samsung.cn.", "120.253.245.149", 30)
	mixed.Answer = append(mixed.Answer, &dns.A{
		Hdr: dns.RR_Header{Name: "api.account.samsung.cn.", Rrtype: dns.TypeA, Class: dns.ClassINET, Ttl: 30},
		A:   net.ParseIP("8.8.8.8"),
	})
	ObserveCNAEvidence(ctxA, mixed)
	if got := checkShadow("api.account.samsung.cn.", ""); got != "miss" {
		t.Fatalf("expected miss after mixed invalidation, got %q", got)
	}
}
