package dnsfilter

import (
	"context"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

// A value per query copy, never shared mutable timers across concurrent branches.
var phaseKey = query_context.RegKey()

type phaseTimes struct {
	check, prefer *float64
	timeout       bool
	checkResult   string
	cnAAAAShadow  string
}

func phases(q *query_context.Context) phaseTimes {
	v, _ := q.GetValue(phaseKey)
	p, _ := v.(phaseTimes)
	return p
}

func SetCheckResult(q *query_context.Context, result string) {
	if q == nil || result == "" {
		return
	}
	if _, tracked := q.GetValue(traceKey); !tracked {
		return
	}
	p := phases(q)
	p.checkResult = result
	q.StoreValue(phaseKey, p)
}

func SetCNAAAAShadow(q *query_context.Context, shadow string) {
	if q == nil || shadow == "" {
		return
	}
	if _, tracked := q.GetValue(traceKey); !tracked {
		return
	}
	p := phases(q)
	p.cnAAAAShadow = shadow
	q.StoreValue(phaseKey, p)
}

func hasWantedAnswer(q *query_context.Context) bool {
	r := q.R()
	if r == nil || len(q.Q().Question) != 1 {
		return false
	}
	qt := q.Q().Question[0].Qtype
	for _, rr := range r.Answer {
		if rr.Header().Rrtype == qt {
			return true
		}
	}
	return false
}

// This interval includes concurrent A and AAAA work. It is not additive.
func PreferDone(q *query_context.Context, start time.Time) {
	if start.IsZero() {
		return
	}
	ms := float64(time.Since(start).Microseconds()) / 1000
	p := phases(q)
	p.prefer = &ms
	q.StoreValue(phaseKey, p)
}

// Only the managed sequence with an explicit timeout matcher opts into
// fallback. Never treat a negative response or a parent cancellation as timeout.
func RunCheck(ctx context.Context, q *query_context.Context, budget int, exec func(context.Context, *query_context.Context) error) error {
	started := ForwardStart(q)
	sub := ctx
	question := q.Q().Question
	if (budget == 300 || budget == 500) && len(question) == 1 && question[0].Qclass == dns.ClassINET &&
		(question[0].Qtype == dns.TypeA || question[0].Qtype == dns.TypeAAAA) {
		var cancel context.CancelFunc
		sub, cancel = context.WithTimeout(ctx, time.Duration(budget)*time.Millisecond)
		defer cancel()
	}
	err := exec(sub, q)
	timedOut := sub.Err() == context.DeadlineExceeded && ctx.Err() == nil && q.R() == nil
	if !started.IsZero() || timedOut {
		p := phases(q)
		p.timeout = timedOut
		if !started.IsZero() {
			ms := float64(time.Since(started).Microseconds()) / 1000
			p.check = &ms
			switch {
			case timedOut:
				p.checkResult = "timeout"
			case q.R() == nil:
				p.checkResult = "failed"
			case q.R().Rcode != dns.RcodeSuccess || !hasWantedAnswer(q):
				p.checkResult = "negative"
			default:
				p.checkResult = "forward"
			}
		}
		q.StoreValue(phaseKey, p)
	}
	if timedOut {
		// Let the explicit timeout matcher run instead of terminating the chain.
		return nil
	}
	return err
}

func CheckTimedOut(ctx context.Context, q *query_context.Context) (bool, error) {
	return ctx.Err() == nil && q.R() == nil && phases(q).timeout, nil
}
