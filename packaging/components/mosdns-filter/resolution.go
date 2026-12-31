package dnsfilter

import (
	"context"
	"errors"
	"net"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

// Evidence is local to the current query context. Use values, never a shared
// mutable accumulator: lazy cache refreshes run on a copy in another goroutine.
var traceKey = query_context.RegKey()

type Failure struct {
	Reason  string `json:"reason"`
	Channel string `json:"channel"`
	Code    *int   `json:"code,omitempty"`
}

// Merge completed attempts without depending on goroutine completion order.
// No raw error text or upstream address is exported.
func (f *Failure) Add(start time.Time, tag, addr string, r *dns.Msg, err error) {
	if start.IsZero() {
		return
	}
	channel := routeFor(tag, addr)
	reason := "transport"
	var code *int
	var ne net.Error
	switch {
	case errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &ne) && ne.Timeout()):
		reason = "timeout"
	case errors.Is(err, context.Canceled):
		reason = "cancelled"
	case err == nil && r != nil:
		reason = "rejected"
		n := r.Rcode
		code = &n
	}
	if addr == "" && tag != "force_forward" {
		channel = "unknown"
	}
	if f.Reason != "" {
		if f.Reason != reason {
			reason = "mixed"
		}
		if f.Channel != channel {
			channel = "multiple"
		}
		if f.Code == nil || code == nil || *f.Code != *code {
			code = nil
		}
	}
	*f = Failure{reason, channel, code}
}

func (f Failure) Store(ctx *query_context.Context, start time.Time) {
	if start.IsZero() {
		return
	}
	ms := float64(time.Since(start).Microseconds()) / 1000
	why := trigger(ctx, false)
	if f.Reason == "rejected" && f.Code != nil && *f.Code == dns.RcodeNameError {
		route := f.Channel
		if route == "" || route == "multiple" || route == "unknown" {
			if why == "cn_fallback" {
				route = "cn_fallback"
			} else {
				route = "other_upstream"
			}
		}
		ctx.StoreValue(traceKey, evidence{matchRcode: dns.RcodeNameError, result: resolution{Route: route, Trigger: why, UpstreamMS: &ms, ResponseOrigin: "upstream"}})
		return
	}
	ctx.StoreValue(traceKey, evidence{result: resolution{Route: "forward_failed", Trigger: why, UpstreamMS: &ms, Failure: &f}})
}

func (f Failure) StoreCNFailure(ctx *query_context.Context, start time.Time, origin string, rawWait *float64, negVotes int) {
	if start.IsZero() {
		return
	}
	ms := float64(time.Since(start).Microseconds()) / 1000
	res := resolution{
		Route:          "forward_failed",
		Trigger:        "cn_fallback",
		UpstreamMS:     &ms,
		Failure:        &f,
		ResponseOrigin: origin,
		RawWaitMS:      rawWait,
	}
	if negVotes > 0 {
		v := negVotes
		res.CNNegativeVotes = &v
	}
	ctx.StoreValue(traceKey, evidence{result: res})
}

func CNForwardResult(ctx *query_context.Context, start time.Time, response *dns.Msg, route, trig, origin string, rawWait *float64, negVotes int) {
	if start.IsZero() || response == nil {
		return
	}
	ms := float64(time.Since(start).Microseconds()) / 1000
	res := resolution{
		Route:          route,
		Trigger:        trig,
		UpstreamMS:     &ms,
		ResponseOrigin: origin,
		RawWaitMS:      rawWait,
	}
	if negVotes > 0 {
		v := negVotes
		res.CNNegativeVotes = &v
	}
	ctx.StoreValue(traceKey, evidence{response: response, result: res})
}

type resolution struct {
	AutoCheckMS     *float64 `json:"auto_check_ms,omitempty"`
	PreferIPv4MS    *float64 `json:"prefer_ipv4_ms,omitempty"`
	CheckTimeout    bool     `json:"check_timeout,omitempty"`
	CheckResult     string   `json:"check_result,omitempty"`
	ResponseOrigin  string   `json:"response_origin,omitempty"`
	CNNegativeVotes *int     `json:"cn_negative_votes,omitempty"`
	RawWaitMS       *float64 `json:"raw_wait_ms,omitempty"`
	CNAAAAShadow    string   `json:"cn_aaaa_shadow,omitempty"`
	Trigger         string   `json:"trigger,omitempty"`
	Failure         *Failure `json:"failure,omitempty"`
	Route           string   `json:"route"`
	UpstreamMS      *float64 `json:"upstream_ms,omitempty"`
}

type evidence struct {
	response   *dns.Msg
	matchRcode int
	result     resolution
}

func (e evaluation) Track(ctx *query_context.Context) {
	if e.grant != nil {
		ctx.StoreValue(traceKey, evidence{})
	}
}

// LocalResult records only an answer synthesized by the executing plugin.
func LocalResult(ctx *query_context.Context, response *dns.Msg, hosts bool) {
	if _, enabled := ctx.GetValue(traceKey); !enabled || response == nil {
		return
	}
	route := "local_policy"
	if hosts {
		route = "local_hosts"
	}
	ctx.StoreValue(traceKey, evidence{response: response, result: resolution{Route: route, ResponseOrigin: "policy"}})
}

// PreserveResult keeps upstream evidence when pongerr wraps an existing
// response (such as NXDOMAIN or NODATA) with the same RCODE.
func PreserveResult(ctx *query_context.Context, prev, response *dns.Msg) {
	if prev == nil || response == nil {
		return
	}
	raw, _ := ctx.GetValue(traceKey)
	ev, ok := raw.(evidence)
	if !ok || ev.result.Route == "" || ev.result.Route == "forward_failed" || ev.response != prev {
		return
	}
	ev.response = response
	ctx.StoreValue(traceKey, ev)
}

func CacheResult(ctx *query_context.Context, response *dns.Msg, stale bool) {
	if _, enabled := ctx.GetValue(traceKey); !enabled {
		return
	}
	route := "mosdns_cache"
	if stale {
		route = "mosdns_stale"
	}
	ctx.StoreValue(traceKey, evidence{response: response, result: resolution{Route: route, ResponseOrigin: "cache"}})
}

func ForwardStart(ctx *query_context.Context) time.Time {
	if _, enabled := ctx.GetValue(traceKey); !enabled {
		return time.Time{}
	}
	return time.Now()
}

var portBase = func() int {
	base, err := strconv.Atoi(os.Getenv("INTERNAL_PORT_BASE"))
	if err != nil || base < 1 || base > 65532 {
		return 5301
	}
	return base
}()

// Export only fixed route names. Never retain addresses, URLs or query strings.
func routeFor(tag, addr string) string {
	if tag == "force_forward" {
		return "custom_forward"
	}
	switch tag {
	case "local_unbound", "local_unbound_fall", "forward_unbound", "forward_dnscrypt", "cn_test":
	default:
		return "other_upstream"
	}
	addr = strings.TrimPrefix(strings.TrimPrefix(addr, "udp://"), "tcp://")
	host, port, err := net.SplitHostPort(addr)
	n, numberErr := strconv.Atoi(port)
	if err == nil && host == "127.0.0.1" && numberErr == nil && n >= portBase && n < portBase+4 {
		if tag == "cn_test" && n != portBase {
			return "cn_fallback"
		}
		return [...]string{"unbound_raw", "dnscrypt", "dnscrypt_socks", "unbound_forward"}[n-portBase]
	}
	if tag == "cn_test" {
		return "cn_fallback"
	}
	return "other_upstream"
}

func ForwardResult(ctx *query_context.Context, start time.Time, response *dns.Msg, tag, addr string) {
	if start.IsZero() {
		return
	}
	ms := float64(time.Since(start).Microseconds()) / 1000
	route := "forward_failed"
	if response != nil {
		route = routeFor(tag, addr)
	}
	why := trigger(ctx, response != nil && response.Rcode == dns.RcodeSuccess)
	origin := ""
	if response != nil {
		origin = "upstream"
	}
	ctx.StoreValue(traceKey, evidence{response: response, result: resolution{Route: route, Trigger: why, UpstreamMS: &ms, ResponseOrigin: origin}})
}

func selected(ctx *query_context.Context, response *dns.Msg) *resolution {
	raw, _ := ctx.GetValue(traceKey)
	ev, ok := raw.(evidence)
	if !ok || ev.result.Route == "" {
		return nil
	}
	// A later plugin may replace the answer. A failed exchange is evidence
	// only of the attempt, never of the source of a fallback answer.
	if ev.result.Route != "forward_failed" {
		if ev.matchRcode != 0 {
			if response == nil || response.Rcode != ev.matchRcode {
				return nil
			}
		} else if response == nil || ev.response != response {
			return nil
		}
	}
	if raw, ok := ctx.GetValue(phaseKey); ok {
		phases := raw.(phaseTimes)
		ev.result.AutoCheckMS = phases.check
		ev.result.PreferIPv4MS = phases.prefer
		ev.result.CheckTimeout = phases.timeout
		if phases.checkResult != "" {
			ev.result.CheckResult = phases.checkResult
		}
		if phases.cnAAAAShadow != "" {
			ev.result.CNAAAAShadow = phases.cnAAAAShadow
		}
	}
	return &ev.result
}

// A matched executable supplies its enclosing sequence. A jump can bypass
// Sequence.Exec entirely. Never store user-defined tags in evidence.
var stepKey = query_context.RegKey()

type step struct {
	trigger  string
	checked  bool
	dnscrypt string
}

// Record the matched goto before entering the shared DNSCrypt sequence.
func DNSCryptJump(ctx *query_context.Context, seq string, forceList bool) {
	if _, ok := ctx.GetValue(traceKey); !ok {
		return
	}
	prev, _ := ctx.GetValue(stepKey)
	st, _ := prev.(step)
	st.dnscrypt = ""
	switch seq {
	case "f_global_mark":
		st.dnscrypt = "global_mark"
	case "main_sequence":
		st.dnscrypt = "overseas_fallback"
		if forceList {
			st.dnscrypt = "force_dnscrypt_list"
		}
	}
	ctx.StoreValue(stepKey, st)
}

func Step(ctx *query_context.Context, seq, tag string) {
	if _, ok := ctx.GetValue(traceKey); !ok {
		return
	}
	prev, _ := ctx.GetValue(stepKey)
	st, _ := prev.(step)
	st.trigger = ""
	switch {
	case strings.HasPrefix(seq, "suite_zone_") || strings.HasPrefix(tag, "suite_zone_"):
		st.trigger = "custom_mod"
	case tag == "cn_test" || seq == "try_cn_fall":
		st.trigger = "cn_fallback"
		st.checked = true
	case seq == "not_a_aaaa":
		st.trigger = "non_a_aaaa"
	case seq == "f_local_unbound":
		st.trigger = "force_recurse_list"
	case seq == "f_force_dnscrypt_list":
		st.trigger = st.dnscrypt
	case seq == "f_force_forward_list":
		st.trigger = "force_forward_list"
		if st.checked {
			st.trigger = "auto_forward"
		}
	case seq == "f_global_mark" || seq == "try_auto_check":
		st.checked = st.checked || seq == "try_auto_check"
		if tag == "force_forward" {
			st.trigger = "auto_forward"
		}
	case tag == "local_unbound_fall" || (seq == "main_sequence" && tag == "local_unbound"):
		st.checked = true
		if tag == "local_unbound_fall" {
			st.trigger = "cn_local"
		}
	}
	ctx.StoreValue(stepKey, st)
}

func trigger(ctx *query_context.Context, success bool) string {
	v, _ := ctx.GetValue(stepKey)
	st, _ := v.(step)
	if st.trigger == "cn_local" && !success {
		return ""
	}
	return st.trigger
}
