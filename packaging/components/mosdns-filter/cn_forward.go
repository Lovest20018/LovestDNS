package dnsfilter

import (
	"context"
	"errors"
	"fmt"
	"net"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

// Query-local CN mark flag, independent of whether query recording is enabled.
var cnMarkKey = query_context.RegKey()

// MarkCN records that the active query matched the managed CN domain set.
func MarkCN(_ context.Context, q *query_context.Context) error {
	if q != nil {
		q.StoreValue(cnMarkKey, true)
	}
	return nil
}

// IsCNMarked reports whether MarkCN was recorded for this query.
func IsCNMarked(q *query_context.Context) bool {
	if q == nil {
		return false
	}
	v, _ := q.GetValue(cnMarkKey)
	marked, _ := v.(bool)
	return marked
}

// RawDNSAddr returns the managed local Unbound Raw UDP address for flushd.
func RawDNSAddr() string {
	return fmt.Sprintf("127.0.0.1:%d", portBase)
}

// IsRawAddr reports whether addr targets the local Unbound Raw port.
func IsRawAddr(addr string) bool {
	trimmed := strings.TrimPrefix(strings.TrimPrefix(addr, "udp://"), "tcp://")
	host, port, err := net.SplitHostPort(trimmed)
	if err != nil || host != "127.0.0.1" {
		return false
	}
	n, err := strconv.Atoi(port)
	return err == nil && n == portBase
}

// CNUpstream abstracts one upstream exchange for the managed cn_test path.
type CNUpstream struct {
	Addr     string
	Exchange func(context.Context, *dns.Msg) (*dns.Msg, error)
}

type cnAttempt struct {
	addr    string
	isRaw   bool
	r       *dns.Msg
	err     error
	elapsed float64
}

// CredibleNXDOMAIN validates an upstream NXDOMAIN response and extracts its
// canonical terminal name (following CNAMEs) and whether a matching Authority
// SOA of the same class is present.
func CredibleNXDOMAIN(q, r *dns.Msg) (terminal string, hasSOA bool, ok bool) {
	if r == nil || r.Rcode != dns.RcodeNameError || r.Truncated {
		return "", false, false
	}
	if q == nil || len(q.Question) != 1 || len(r.Question) != 1 {
		return "", false, false
	}
	qname := strings.ToLower(dns.Fqdn(q.Question[0].Name))
	qtype := q.Question[0].Qtype
	qclass := q.Question[0].Qclass
	rq := r.Question[0]
	if strings.ToLower(dns.Fqdn(rq.Name)) != qname || rq.Qtype != qtype || rq.Qclass != qclass {
		return "", false, false
	}

	cnames := make(map[string]string)
	for _, rr := range r.Answer {
		hdr := rr.Header()
		if cname, isCNAME := rr.(*dns.CNAME); isCNAME {
			if hdr.Class != qclass {
				return "", false, false
			}
			owner := strings.ToLower(dns.Fqdn(hdr.Name))
			target := strings.ToLower(dns.Fqdn(cname.Target))
			if owner == "" || target == "" {
				return "", false, false
			}
			if prev, exists := cnames[owner]; exists && prev != target {
				return "", false, false
			}
			cnames[owner] = target
			continue
		}
		// Reject contradictory target answer records inside an NXDOMAIN reply.
		if hdr.Rrtype == qtype && hdr.Class == qclass {
			return "", false, false
		}
	}

	terminal = qname
	visited := map[string]struct{}{terminal: {}}
	for hop := 0; hop < 16; hop++ {
		next, found := cnames[terminal]
		if !found {
			break
		}
		if _, loop := visited[next]; loop {
			return "", false, false
		}
		visited[next] = struct{}{}
		terminal = next
	}
	if _, more := cnames[terminal]; more {
		return "", false, false
	}

	for _, rr := range r.Ns {
		soa, isSOA := rr.(*dns.SOA)
		if !isSOA || soa.Hdr.Class != qclass {
			continue
		}
		zone := strings.ToLower(dns.Fqdn(soa.Hdr.Name))
		if zone != "" && dns.IsSubDomain(zone, terminal) {
			hasSOA = true
			break
		}
	}
	return terminal, hasSOA, true
}

func pickBestNXDOMAIN(current, candidate *dns.Msg, currentSOA, candidateSOA bool) (*dns.Msg, bool) {
	if current == nil {
		return candidate, candidateSOA
	}
	if candidate == nil {
		return current, currentSOA
	}
	if candidateSOA && !currentSOA {
		return candidate, true
	}
	if currentSOA && !candidateSOA {
		return current, true
	}
	if len(candidate.Answer) > len(current.Answer) {
		return candidate, candidateSOA
	}
	return current, currentSOA
}

func hasZeroTTL(answers []dns.RR) bool {
	for _, rr := range answers {
		if rr.Header().Ttl == 0 {
			return true
		}
	}
	return false
}

// RunCNForward executes staggered hedged concurrency and B1 NXDOMAIN
// arbitration for the managed cn_test forwarder.
//
// Routing arbitration is strictly independent of whether query recording is
// enabled. Total failure (including parent entry deadline) on a CN-marked
// domain produces an explicit SERVFAIL response rather than letting
// entry_handler synthesize fake NXDOMAIN.
func RunCNForward(
	ctx context.Context,
	qCtx *query_context.Context,
	upstreams []CNUpstream,
	staggerMS int,
	timeout time.Duration,
	flushEnabled bool,
	flushFn func(string),
) (*dns.Msg, error) {
	if len(upstreams) == 0 {
		return nil, errors.New("no upstream to exchange")
	}
	var raw *CNUpstream
	publics := make([]CNUpstream, 0, len(upstreams))
	for i := range upstreams {
		u := upstreams[i]
		if IsRawAddr(u.Addr) {
			if raw == nil {
				copyU := u
				raw = &copyU
			}
			continue
		}
		publics = append(publics, u)
	}
	sort.Slice(publics, func(i, j int) bool { return publics[i].Addr < publics[j].Addr })
	totalCandidates := len(publics)
	if raw != nil {
		totalCandidates++
	}
	if totalCandidates == 0 {
		return nil, errors.New("no upstream to exchange")
	}

	started := ForwardStart(qCtx)
	t0 := time.Now()
	if timeout <= 0 {
		timeout = 3 * time.Second
	}
	hedgeCtx, hedgeCancel := context.WithTimeout(ctx, timeout)
	defer hedgeCancel()

	qc := qCtx.Q().Copy()
	resCh := make(chan cnAttempt, totalCandidates)

	launched := 0
	rawLaunched := false
	publicsLaunched := false
	launch := func(u CNUpstream, isRaw bool) {
		launched++
		if isRaw {
			rawLaunched = true
		}
		reqCopy := qc.Copy()
		startOne := time.Now()
		go func() {
			r, err := u.Exchange(hedgeCtx, reqCopy)
			elapsed := float64(time.Since(startOne).Microseconds()) / 1000
			resCh <- cnAttempt{addr: u.Addr, isRaw: isRaw, r: r, err: err, elapsed: elapsed}
		}()
	}
	launchPublics := func() {
		if publicsLaunched {
			return
		}
		publicsLaunched = true
		for _, u := range publics {
			launch(u, false)
		}
	}

	var staggerTimer *time.Timer
	var staggerCh <-chan time.Time
	if raw != nil && len(publics) > 0 && staggerMS > 0 {
		launch(*raw, true)
		staggerTimer = time.NewTimer(time.Duration(staggerMS) * time.Millisecond)
		defer staggerTimer.Stop()
		staggerCh = staggerTimer.C
	} else {
		if raw != nil {
			launch(*raw, true)
		}
		launchPublics()
	}

	// Routing-only arbitration state (never gated on query recording).
	unanimousNX := true
	nxResponses := 0

	// Diagnostic-only failure accumulator (opt-in when query recording is on).
	var failure Failure
	completed := 0
	var rawWait *float64
	var bestNX *dns.Msg
	bestNXSOA := false
	type pubVote struct {
		terminal string
		r        *dns.Msg
	}
	pubVotes := make(map[string]pubVote)
	maxVotes := 0
	cnMarked := IsCNMarked(qCtx)

	recordRawWait := func(ms float64) {
		if rawWait == nil {
			v := ms
			rawWait = &v
		}
	}

	for completed < launched || staggerCh != nil {
		select {
		case <-staggerCh:
			staggerCh = nil
			launchPublics()
		case res := <-resCh:
			completed++
			if res.isRaw {
				recordRawWait(res.elapsed)
			}
			if res.err != nil {
				unanimousNX = false
				failure.Add(started, "cn_test", res.addr, nil, res.err)
				if res.isRaw && staggerCh != nil {
					staggerTimer.Stop()
					staggerCh = nil
					launchPublics()
				}
				continue
			}
			if res.r != nil && res.r.Rcode == dns.RcodeSuccess {
				fastLocal := res.isRaw && !publicsLaunched && staggerMS > 0
				if fastLocal && flushEnabled && flushFn != nil && len(qCtx.Q().Question) > 0 && hasZeroTTL(res.r.Answer) {
					flushFn(qCtx.Q().Question[0].Name)
				}
				route := "cn_fallback"
				trig := "cn_fallback"
				if res.isRaw {
					route = "unbound_raw"
					if fastLocal {
						trig = "cn_local"
					}
				}
				if rawLaunched && rawWait == nil {
					recordRawWait(float64(time.Since(t0).Microseconds()) / 1000)
				}
				ObserveCNAEvidence(qCtx, res.r)
				CNForwardResult(qCtx, started, res.r, route, trig, "upstream", rawWait, maxVotes)
				hedgeCancel()
				return res.r, nil
			}
			// Non-NOERROR response: never early-win on FORMERR/SERVFAIL/REFUSED.
			failure.Add(started, "cn_test", res.addr, res.r, nil)
			if res.isRaw && staggerCh != nil {
				staggerTimer.Stop()
				staggerCh = nil
				launchPublics()
			}
			if res.r != nil && res.r.Rcode == dns.RcodeNameError {
				terminal, hasSOA, ok := CredibleNXDOMAIN(qc, res.r)
				if !ok {
					unanimousNX = false
					continue
				}
				nxResponses++
				bestNX, bestNXSOA = pickBestNXDOMAIN(bestNX, res.r, bestNXSOA, hasSOA)
				if !res.isRaw && hasSOA {
					pubVotes[res.addr] = pubVote{terminal: terminal, r: res.r}
					votes := 0
					var consensusMsg *dns.Msg
					for _, v := range pubVotes {
						if v.terminal == terminal {
							votes++
							consensusMsg, _ = pickBestNXDOMAIN(consensusMsg, v.r, true, true)
						}
					}
					if votes > maxVotes {
						maxVotes = votes
					}
					if cnMarked && votes >= 2 && consensusMsg != nil {
						if rawLaunched && rawWait == nil {
							recordRawWait(float64(time.Since(t0).Microseconds()) / 1000)
						}
						CNForwardResult(qCtx, started, consensusMsg, "cn_fallback", "cn_fallback", "upstream", rawWait, votes)
						hedgeCancel()
						return consensusMsg, nil
					}
				}
			} else {
				unanimousNX = false
			}
		case <-hedgeCtx.Done():
			unanimousNX = false
			if staggerTimer != nil {
				staggerTimer.Stop()
				staggerCh = nil
			}
			failure.Add(started, "cn_test", "", nil, hedgeCtx.Err())
			goto finished
		}
	}

finished:
	if rawLaunched && rawWait == nil {
		recordRawWait(float64(time.Since(t0).Microseconds()) / 1000)
	}
	// If every launched upstream unanimously returned a valid NXDOMAIN (independent
	// of query recording), preserve the real upstream NXDOMAIN packet.
	if bestNX != nil && unanimousNX && launched > 0 && completed == launched && nxResponses == launched {
		CNForwardResult(qCtx, started, bestNX, "cn_fallback", "cn_fallback", "upstream", rawWait, maxVotes)
		return bestNX, nil
	}
	// Total or mixed failure (including parent entry deadline): never let
	// entry_handler synthesize fake NXDOMAIN for CN-marked domains.
	if cnMarked && !errors.Is(ctx.Err(), context.Canceled) {
		sf := new(dns.Msg)
		sf.SetRcode(qCtx.Q(), dns.RcodeServerFailure)
		failure.StoreCNFailure(qCtx, started, "failure_synthesized", rawWait, maxVotes)
		return sf, nil
	}
	failure.StoreCNFailure(qCtx, started, "", rawWait, maxVotes)
	return nil, errors.New("cn forward failed")
}
