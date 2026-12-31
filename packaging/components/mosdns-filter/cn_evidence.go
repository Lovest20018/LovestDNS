package dnsfilter

import (
	"container/list"
	"context"
	"net"
	"strings"
	"sync"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

const (
	cnEvidenceMaxEntries = 4096
	cnEvidenceMaxTTL     = 60 * time.Second
)

type cnEvidenceEntry struct {
	name      string
	target    string
	expiresAt time.Time
}

type cnEvidenceStore struct {
	mu      sync.Mutex
	lookup  func(net.IP) string
	order   *list.List
	entries map[string]*list.Element
}

var defaultCNEvidence = &cnEvidenceStore{
	order:   list.New(),
	entries: make(map[string]*list.Element),
}

// BindCNCountryLookup binds the loaded Country.mmdb ISO lookup for passive
// B3a CN A-evidence observation. Calling with nil resets and clears the table.
func BindCNCountryLookup(fn func(net.IP) string) {
	defaultCNEvidence.mu.Lock()
	defer defaultCNEvidence.mu.Unlock()
	defaultCNEvidence.lookup = fn
	defaultCNEvidence.order.Init()
	defaultCNEvidence.entries = make(map[string]*list.Element)
}

// resolveTerminalChain validates the IN-class CNAME chain starting at qname
// and returns the terminal owner name, minimum TTL across all traversed CNAMEs
// (and whether any CNAME was traversed), and validity.
func resolveTerminalChain(qname string, answers []dns.RR) (terminal string, minCNameTTL uint32, hasCName bool, ok bool) {
	type cnameInfo struct {
		target string
		ttl    uint32
	}
	cnames := make(map[string]cnameInfo)
	for _, rr := range answers {
		c, isCName := rr.(*dns.CNAME)
		if !isCName {
			continue
		}
		if c.Hdr.Class != dns.ClassINET {
			return "", 0, false, false
		}
		owner := strings.ToLower(dns.Fqdn(c.Hdr.Name))
		target := strings.ToLower(dns.Fqdn(c.Target))
		if owner == "" || target == "" {
			return "", 0, false, false
		}
		if prev, exists := cnames[owner]; exists && prev.target != target {
			return "", 0, false, false
		}
		if prev, exists := cnames[owner]; !exists || c.Hdr.Ttl < prev.ttl {
			cnames[owner] = cnameInfo{target: target, ttl: c.Hdr.Ttl}
		}
	}

	terminal = strings.ToLower(dns.Fqdn(qname))
	visited := map[string]struct{}{terminal: {}}
	for hop := 0; hop < 16; hop++ {
		next, found := cnames[terminal]
		if !found {
			break
		}
		if _, loop := visited[next.target]; loop {
			return "", 0, false, false
		}
		if !hasCName || next.ttl < minCNameTTL {
			minCNameTTL = next.ttl
		}
		hasCName = true
		visited[next.target] = struct{}{}
		terminal = next.target
	}
	if _, more := cnames[terminal]; more {
		return "", 0, false, false
	}
	return terminal, minCNameTTL, hasCName, true
}

// ObserveCNAEvidence passively records fresh, complete, pure-CN IPv4 answers
// returned on the managed CN resolution path. Mixed CN/non-CN, private, stale
// (TTL=0 on either CNAME or terminal A), invalid chain, or truncated answers
// invalidate any cached entry for the domain.
func ObserveCNAEvidence(qCtx *query_context.Context, r *dns.Msg) {
	if qCtx == nil || r == nil || r.Rcode != dns.RcodeSuccess {
		return
	}
	q := qCtx.Q()
	if q == nil || len(q.Question) != 1 || q.Question[0].Qclass != dns.ClassINET || q.Question[0].Qtype != dns.TypeA {
		return
	}
	name := strings.ToLower(dns.Fqdn(q.Question[0].Name))
	if r.Truncated {
		defaultCNEvidence.delete(name)
		return
	}
	defaultCNEvidence.mu.Lock()
	lookup := defaultCNEvidence.lookup
	defaultCNEvidence.mu.Unlock()
	if lookup == nil {
		return
	}

	terminal, cnameTTL, hasCName, ok := resolveTerminalChain(name, r.Answer)
	if !ok || (hasCName && cnameTTL == 0) {
		defaultCNEvidence.delete(name)
		return
	}

	var minTTL uint32
	if hasCName {
		minTTL = cnameTTL
	}
	aCount := 0
	for _, rr := range r.Answer {
		a, isA := rr.(*dns.A)
		if !isA {
			continue
		}
		if a.Hdr.Class != dns.ClassINET || strings.ToLower(dns.Fqdn(a.Hdr.Name)) != terminal {
			continue
		}
		if a.Hdr.Ttl == 0 {
			defaultCNEvidence.delete(name)
			return
		}
		iso := lookup(a.A)
		if iso != "CN" {
			defaultCNEvidence.delete(name)
			return
		}
		if (!hasCName && aCount == 0) || a.Hdr.Ttl < minTTL {
			minTTL = a.Hdr.Ttl
		}
		aCount++
	}
	if aCount == 0 || minTTL == 0 {
		defaultCNEvidence.delete(name)
		return
	}

	ttl := time.Duration(minTTL) * time.Second
	if ttl > cnEvidenceMaxTTL {
		ttl = cnEvidenceMaxTTL
	}
	defaultCNEvidence.put(name, terminal, time.Now().Add(ttl))
}

func (s *cnEvidenceStore) put(name, target string, expiresAt time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if el, ok := s.entries[name]; ok {
		entry := el.Value.(*cnEvidenceEntry)
		entry.target = target
		entry.expiresAt = expiresAt
		s.order.MoveToFront(el)
		return
	}
	if s.order.Len() >= cnEvidenceMaxEntries {
		if back := s.order.Back(); back != nil {
			old := back.Value.(*cnEvidenceEntry)
			delete(s.entries, old.name)
			s.order.Remove(back)
		}
	}
	el := s.order.PushFront(&cnEvidenceEntry{name: name, target: target, expiresAt: expiresAt})
	s.entries[name] = el
}

func (s *cnEvidenceStore) delete(name string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if el, ok := s.entries[name]; ok {
		s.order.Remove(el)
		delete(s.entries, name)
	}
}

func (s *cnEvidenceStore) match(name, terminal string, now time.Time) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	el, ok := s.entries[name]
	if !ok {
		return false
	}
	entry := el.Value.(*cnEvidenceEntry)
	if !now.Before(entry.expiresAt) {
		s.order.Remove(el)
		delete(s.entries, name)
		return false
	}
	if entry.target != "" && terminal != "" && entry.target != terminal {
		return false
	}
	s.order.MoveToFront(el)
	return true
}

// ShadowCheckCNAAAA evaluates passive B3a shadow evidence for an AAAA NODATA
// answer right before prefer_ipv4, without altering routing decisions.
func ShadowCheckCNAAAA(_ context.Context, qCtx *query_context.Context) {
	if qCtx == nil {
		return
	}
	if _, tracked := qCtx.GetValue(traceKey); !tracked {
		return
	}
	q := qCtx.Q()
	r := qCtx.R()
	if q == nil || r == nil || len(q.Question) != 1 || q.Question[0].Qclass != dns.ClassINET || q.Question[0].Qtype != dns.TypeAAAA {
		return
	}
	if r.Rcode != dns.RcodeSuccess || r.Truncated {
		return
	}
	for _, rr := range r.Answer {
		if _, isAAAA := rr.(*dns.AAAA); isAAAA {
			return
		}
	}
	name := strings.ToLower(dns.Fqdn(q.Question[0].Name))
	terminal, _, _, ok := resolveTerminalChain(name, r.Answer)
	if !ok {
		return
	}
	hasSOA := false
	for _, rr := range r.Ns {
		if soa, isSOA := rr.(*dns.SOA); isSOA && soa.Hdr.Class == dns.ClassINET {
			zone := strings.ToLower(dns.Fqdn(soa.Hdr.Name))
			if zone != "" && dns.IsSubDomain(zone, terminal) {
				hasSOA = true
				break
			}
		}
	}
	if !hasSOA {
		return
	}
	verdict := "miss"
	if defaultCNEvidence.match(name, terminal, time.Now()) {
		verdict = "hit"
	}
	SetCNAAAAShadow(qCtx, verdict)
}
