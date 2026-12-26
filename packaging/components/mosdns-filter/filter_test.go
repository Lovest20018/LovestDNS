package dnsfilter

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/IrineSistiana/mosdns/v5/pkg/query_context"
	"github.com/miekg/dns"
)

func writePolicy(t *testing.T, f *Filter, data string) string {
	t.Helper()
	revision := fmt.Sprintf("%x", sha256.Sum256([]byte(data)))
	if err := os.WriteFile(filepath.Join(f.directory, revision+".policy"), []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	return revision
}

type loadResult struct {
	OK        bool      `json:"ok"`
	Revision  string    `json:"revision"`
	BlockMode string    `json:"block_mode"`
	BlockTTL  uint32    `json:"block_ttl"`
	Probes    [2]string `json:"probes"`
}

func loadPolicy(t *testing.T, f *Filter, revision string) loadResult {
	t.Helper()
	client, server := net.Pipe()
	defer client.Close()
	go f.serveControl(server)
	if err := json.NewEncoder(client).Encode(command{Op: "load", Revision: revision}); err != nil {
		t.Fatal(err)
	}
	var result loadResult
	if err := json.NewDecoder(client).Decode(&result); err != nil {
		t.Fatal(err)
	}
	return result
}

func TestPolicyCompatibility(t *testing.T) {
	f := &Filter{directory: t.TempDir()}
	if got := loadPolicy(t, f, ""); !got.OK || got.BlockMode != "zero_ip" || got.BlockTTL != 300 {
		t.Fatalf("wrong defaults: %+v", got)
	}
	for version := 1; version <= 3; version++ {
		data := fmt.Sprintf(`{"version":%d,"enabled":true,"exact":{"ad.test":{}}}`, version)
		got := loadPolicy(t, f, writePolicy(t, f, data))
		_, r := f.Begin(new(dns.Msg).SetQuestion("ad.test.", dns.TypeA))
		if !got.OK || got.BlockMode != "refused" || got.BlockTTL != 300 || r == nil || r.Rcode != dns.RcodeRefused {
			t.Fatalf("v%d changed behavior: %+v, %v", version, got, r)
		}
	}
	previous := f.active.Load()
	for _, data := range []string{
		`{"version":2,"allow_suffix":{"ad.test":{}}}`,
		`{"version":5,"block_mode":"zero_ip","block_ttl":300}`,
		`{"version":4,"block_ttl":300}`,
		`{"version":4,"block_mode":"unknown","block_ttl":300}`,
		`{"version":4,"block_mode":"refused"}`,
		`{"version":4,"block_mode":"zero_ip","block_ttl":null}`,
		`{"version":4,"block_mode":"zero_ip","block_ttl":-1}`,
		`{"version":4,"block_mode":"nxdomain","block_ttl":86401}`,
		`{"version":4,"block_mode":"refused","block_ttl":1.5}`,
		`{"version":4,"block_mode":"refused","block_ttl":"0"}`,
		`{"version":4,"block_mode":"zero_ip","block_ttl":true}`,
	} {
		got := loadPolicy(t, f, writePolicy(t, f, data))
		if got.OK || f.active.Load() != previous || got.Revision != previous.revision {
			t.Fatalf("invalid policy accepted or replaced active snapshot: %s", data)
		}
	}
}

func checkReply(t *testing.T, q, r *dns.Msg, mode string, ttl uint32) {
	t.Helper()
	if r == nil {
		t.Fatalf("%s query reached the resolver: %v", mode, q.Question)
	}
	wire, err := r.Pack()
	if err != nil {
		t.Fatal(err)
	}
	if len(wire) > 512 {
		t.Fatalf("response exceeds classic UDP limit: %d bytes", len(wire))
	}
	r = new(dns.Msg)
	if err := r.Unpack(wire); err != nil {
		t.Fatal(err)
	}
	question := q.Question[0]
	code := dns.RcodeSuccess
	switch mode {
	case "refused":
		code = dns.RcodeRefused
	case "nxdomain":
		code = dns.RcodeNameError
	}
	if !r.Response || !r.RecursionAvailable || r.Id != q.Id || r.Rcode != code ||
		len(r.Question) != 1 || r.Question[0] != question || len(r.Extra) != 0 {
		t.Fatalf("unexpected %s response: %v", mode, r)
	}
	switch {
	case mode == "empty" || mode == "refused":
		if len(r.Answer) != 0 || len(r.Ns) != 0 {
			t.Fatalf("expected empty %s response: %v", mode, r)
		}
	case mode == "zero_ip" && (question.Qtype == dns.TypeA || question.Qtype == dns.TypeAAAA):
		if len(r.Answer) != 1 || len(r.Ns) != 0 {
			t.Fatalf("expected only one address: %v", r)
		}
		h := r.Answer[0].Header()
		if h.Name != question.Name || h.Rrtype != question.Qtype || h.Class != dns.ClassINET || h.Ttl != ttl {
			t.Fatalf("unexpected address header: %v", h)
		}
		if question.Qtype == dns.TypeA {
			if a, ok := r.Answer[0].(*dns.A); !ok || a.A.String() != "0.0.0.0" {
				t.Fatalf("wrong A: %v", r)
			}
		} else if a, ok := r.Answer[0].(*dns.AAAA); !ok || a.AAAA.String() != "::" {
			t.Fatalf("wrong AAAA: %v", r)
		}
	default:
		if len(r.Answer) != 0 || len(r.Ns) != 1 {
			t.Fatalf("expected only a negative cache SOA: %v", r)
		}
		soa, ok := r.Ns[0].(*dns.SOA)
		if !ok || soa.Hdr.Name != question.Name || soa.Hdr.Class != dns.ClassINET || soa.Hdr.Ttl != ttl || soa.Minttl != ttl {
			t.Fatalf("wrong negative cache SOA: %v", r)
		}
	}
}

func TestBlockAndProbeReload(t *testing.T) {
	f := &Filter{directory: t.TempDir(), events: make(chan event, 1)}
	f.grant.Store(&grant{token: "test", until: time.Now().Add(time.Minute)})
	longName := strings.Repeat(strings.Repeat("a", 63)+".", 3) + strings.Repeat("b", 52) + ".ad.test."
	for _, tc := range []struct {
		mode string
		ttl  uint32
	}{
		{"zero_ip", 0}, {"zero_ip", 731}, {"nxdomain", 86400}, {"nxdomain", 0}, {"refused", 42},
	} {
		data := fmt.Sprintf(`{"version":4,"enabled":true,"block_mode":%q,"block_ttl":%d,
			"suffix":{"ad.test":{"id":"rule"}},"allow_exact":{"safe.ad.test":{}},
			"allow":{"temp.ad.test":{"until":%d},"expired.ad.test":{"until":1}}}`, tc.mode, tc.ttl, time.Now().Unix()+60)
		revision := writePolicy(t, f, data)
		got := loadPolicy(t, f, revision)
		if !got.OK || got.Revision != revision || got.BlockMode != tc.mode || got.BlockTTL != tc.ttl {
			t.Fatalf("failed to activate %s: %+v", tc.mode, got)
		}
		for _, qtype := range []uint16{dns.TypeA, dns.TypeAAAA, dns.TypeTXT, dns.TypeANY} {
			longQuery := new(dns.Msg).SetQuestion(longName, qtype)
			_, longReply := f.Begin(longQuery)
			checkReply(t, longQuery, longReply, tc.mode, tc.ttl)
			q := new(dns.Msg).SetQuestion("Expired.Ad.Test.", qtype)
			e, r := f.Begin(q)
			checkReply(t, q, r, tc.mode, tc.ttl)
			addr := &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 53}
			f.Record(e, "udp", addr, addr, nil, q, r, query_context.NewContext(q))
			select {
			case ev := <-f.events:
				d := ev.Decision
				if d == nil || d.Action != "block" || d.Revision != revision || d.Rule == nil || d.ID != "rule" ||
					ev.Rcode == nil || *ev.Rcode != r.Rcode || ev.Answers != len(r.Answer) || ev.Resolution != nil {
					t.Fatalf("lost block evidence: %+v", ev)
				}
			default:
				t.Fatal("missing block event")
			}
			for i, name := range got.Probes {
				q := new(dns.Msg).SetQuestion(name+".", qtype)
				e, r := f.Begin(q)
				if e.grant != nil || e.decision.Action != "" {
					t.Fatal("probe leaked into query events")
				}
				checkReply(t, q, r, [2]string{tc.mode, "empty"}[i], tc.ttl)
			}
		}
		for name, action := range map[string]string{"safe.ad.test.": "allow", "temp.ad.test.": "allow", "other.test.": "pass"} {
			e, r := f.Begin(new(dns.Msg).SetQuestion(name, dns.TypeA))
			if r != nil || e.decision.Action != action {
				t.Fatalf("unexpected filtering of %s: %+v, %v", name, e.decision, r)
			}
		}
	}
	got := loadPolicy(t, f, writePolicy(t, f, `{"version":4,"enabled":false,"block_mode":"nxdomain","block_ttl":300,"exact":{"ad.test":{}}}`))
	if _, r := f.Begin(new(dns.Msg).SetQuestion("ad.test.", dns.TypeA)); !got.OK || r != nil {
		t.Fatal("disabled policy still blocked the query")
	}
	for _, name := range got.Probes {
		for _, qtype := range []uint16{dns.TypeA, dns.TypeAAAA} {
			q := new(dns.Msg).SetQuestion(name+".", qtype)
			e, r := f.Begin(q)
			if e.grant != nil {
				t.Fatal("disabled probe leaked into query events")
			}
			checkReply(t, q, r, "empty", 0)
		}
	}
}
