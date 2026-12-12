package dnsfilter

import (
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

type resolution struct {
	Route      string   `json:"route"`
	UpstreamMS *float64 `json:"upstream_ms,omitempty"`
}

type evidence struct {
	response *dns.Msg
	result   resolution
}

func (e evaluation) Track(ctx *query_context.Context) {
	if e.grant != nil {
		ctx.StoreValue(traceKey, evidence{})
	}
}

func CacheResult(ctx *query_context.Context, response *dns.Msg, stale bool) {
	if _, enabled := ctx.GetValue(traceKey); !enabled {
		return
	}
	route := "mosdns_cache"
	if stale {
		route = "mosdns_stale"
	}
	ctx.StoreValue(traceKey, evidence{response, resolution{Route: route}})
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
func routeFor(addr string) string {
	addr = strings.TrimPrefix(strings.TrimPrefix(addr, "udp://"), "tcp://")
	host, port, err := net.SplitHostPort(addr)
	n, numberErr := strconv.Atoi(port)
	if err == nil && host == "127.0.0.1" && numberErr == nil && n >= portBase && n < portBase+4 {
		return [...]string{"unbound_raw", "dnscrypt", "dnscrypt_socks", "unbound_forward"}[n-portBase]
	}
	return "other_upstream"
}

func ForwardResult(ctx *query_context.Context, start time.Time, response *dns.Msg, addr string) {
	if start.IsZero() {
		return
	}
	ms := float64(time.Since(start).Microseconds()) / 1000
	route := "forward_failed"
	if response != nil {
		route = routeFor(addr)
	}
	ctx.StoreValue(traceKey, evidence{response, resolution{Route: route, UpstreamMS: &ms}})
}

func selected(ctx *query_context.Context, response *dns.Msg) *resolution {
	raw, _ := ctx.GetValue(traceKey)
	ev, ok := raw.(evidence)
	if !ok || ev.result.Route == "" {
		return nil
	}
	// A later plugin may replace the answer. A failed exchange is evidence
	// only of the attempt, never of the source of a fallback answer.
	if ev.result.Route != "forward_failed" && (response == nil || ev.response != response) {
		return nil
	}
	return &ev.result
}
