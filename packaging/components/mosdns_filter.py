"""Build and verify the small MosDNS entry extension from the frozen binary's source commit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / 'packaging/mosdns-filter.lock.json'
EXTENSION = ROOT / 'packaging/components/mosdns-filter'
descriptor = runpy.run_path(str(Path(__file__).with_name('arch.py')))['descriptor']


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def locked_source():
    lock = json.loads(LOCK.read_text(encoding='utf-8'))
    return {'source_commit': lock['source_commit'], 'source_sha256': lock['source_sha256'],
            'go_version': lock['go_version'], 'hook_sha256': digest(Path(__file__)),
            'extension': {p.name: digest(p) for p in sorted(EXTENSION.glob('*.go'))}}


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError('Frozen MosDNS entry changed: ' + old[:80])
    return text.replace(old, new, 1)


def patch(source):
    shutil.copytree(EXTENSION, source / 'pkg/dnsfilter')
    for plugin in ('cache', 'forward', 'sequence'):
        file = 'chain' if plugin == 'sequence' else plugin
        path = source / f'plugin/executable/{plugin}/{file}.go'
        text = path.read_text(encoding='utf-8')
        text = replace(text, '"context"', '"context"\n\t"github.com/IrineSistiana/mosdns/v5/pkg/dnsfilter"')
        if plugin == 'sequence':
            # goto/jump use the target's compiled nodes directly. Bind the
            # enclosing sequence once and observe only matched executables.
            text = replace(text, '"context"', '"context"\n\t"net"\n\t"github.com/IrineSistiana/mosdns/v5/coremain"\n\t"github.com/IrineSistiana/mosdns/v5/plugin/data_provider"')
            text = replace(text, 'type ChainNode struct {', 'type ChainNode struct {\n\tseq, target string; dnscryptJump, forceList, privateAccept, shadowCNAAAA bool; checkBudget int')
            text = replace(text, 'case len(mc.Tag) > 0:',
                           'case mc.Type == "suite_check_timeout" && (mc.Args == "300" || mc.Args == "500"):\n'
                           '\t\tm = MatchFunc(dnsfilter.CheckTimedOut)\n\tcase len(mc.Tag) > 0:')
            text = replace(text, 'case len(rc.Type) > 0:',
                           'case rc.Type == "suite_mark_cn":\n'
                           '\t\texec = ExecutableFunc(dnsfilter.MarkCN)\n\tcase len(rc.Type) > 0:')
            text = replace(text, 's.chain = c', '''if bp, ok := bq.(*coremain.BP); ok && bp.Tag() == "main_sequence" {
        if p, ok := bq.M().GetPlugin("cnip").(data_provider.MmdbMatcherProvider); ok {
            if reader := p.GetMmdbMatcher(); reader != nil {
                dnsfilter.BindCNCountryLookup(func(ip net.IP) string {
                    rec, err := reader.Country(ip)
                    if err != nil || rec == nil { return "" }
                    return rec.Country.IsoCode
                })
            }
        }
    }
    for _, n := range c {
        if n.seq != "try_auto_check" || n.target != "forward_unbound" { continue }
        for _, rule := range rs {
            if rule.Type != "goto" || rule.Args != "f_force_forward_list" { continue }
            for _, match := range rule.Matches {
                if match.Type == "suite_check_timeout" && !match.Reverse {
                    switch match.Args { case "300": n.checkBudget = 300; case "500": n.checkBudget = 500 }
                }
            }
        }
    }
    s.chain = c''')
            text = replace(text, 'if err := n.E.Exec(ctx, qCtx); err != nil {',
                           '''if n.seq == "try_auto_check" && n.target == "forward_unbound" {
                if err := dnsfilter.RunCheck(ctx, qCtx, n.checkBudget, n.E.Exec); err != nil { return err }
            } else if err := n.E.Exec(ctx, qCtx); err != nil {''')
            text = replace(text, 'c = append(c, n)',
                           'if bp, ok := bq.(*coremain.BP); ok { n.seq, n.target = bp.Tag(), r.Tag; n.dnscryptJump = r.Type == "goto" && r.Args == "f_force_dnscrypt_list"; n.privateAccept = n.seq == "try_auto_check" && r.Type == "goto" && r.Args == "accept"; n.shadowCNAAAA = n.seq == "main_sequence" && r.Type == "prefer_ipv4" }\n'
                           'if n.dnscryptJump { for _, m := range r.Matches { if m.Type == "qname" && !m.Reverse && m.Args == "$force_dnscrypt_list" { n.forceList = true } } }\n\t\tc = append(c, n)')
            text = replace(text, 'case n.E != nil:',
                           'case n.E != nil:\n\t\t\tdnsfilter.Step(qCtx, n.seq, n.target)')
            text = replace(text, 'case n.RE != nil:',
                           'case n.RE != nil:\n\t\t\tif n.dnscryptJump { dnsfilter.DNSCryptJump(qCtx, n.seq, n.forceList) }\n\t\t\tif n.privateAccept { dnsfilter.SetCheckResult(qCtx, "private") }\n\t\t\tif n.shadowCNAAAA { dnsfilter.ShadowCheckCNAAAA(ctx, qCtx) }')
        elif plugin == 'cache':
            text = replace(text, 'qCtx.SetResponse(cachedResp)',
                           'qCtx.SetResponse(cachedResp)\n\t\tdnsfilter.CacheResult(qCtx, cachedResp, lazyHit)')
        else:
            text = replace(text, 'type Forward struct {', 'type Forward struct {\n\ttag string')
            text = replace(text, 'f := &Forward{', 'f := &Forward{\n\t\ttag: opt.MetricsTag,')
            text = replace(text, 'queryTimeout := defaultQueryTimeout',
                           '''if f.tag == "cn_test" {
		upstreams := make([]dnsfilter.CNUpstream, 0, len(us))
		for u := range us {
			u := u
			upstreams = append(upstreams, dnsfilter.CNUpstream{
				Addr: u.cfg.Addr,
				Exchange: func(exCtx context.Context, m *dns.Msg) (*dns.Msg, error) {
					return u.ExchangeContext(exCtx, m)
				},
			})
		}
		return dnsfilter.RunCNForward(ctx, qCtx, upstreams, f.args.QTime, defaultQueryTimeout, f.args.Flush > 0, f.flushDomain)
	}
	started := dnsfilter.ForwardStart(qCtx)
	queryTimeout := defaultQueryTimeout''')
            text = replace(text, 'return r, nil',
                           'if f.tag == "local_unbound" && r.Rcode == dns.RcodeSuccess { dnsfilter.ObserveCNAEvidence(qCtx, r) }\n\t\t\t\tdnsfilter.ForwardResult(qCtx, started, r, f.tag, u.cfg.Addr)\n\t\t\t\treturn r, nil')
            text = replace(text, 'es := new(utils.Errors)', 'var failure dnsfilter.Failure\n\tes := new(utils.Errors)')
            text = replace(text, 'es.Append(&upstreamErr{',
                           'failure.Add(started, f.tag, u.cfg.Addr, nil, err)\n\t\t\t\tes.Append(&upstreamErr{')
            text = replace(text, 'case <-ctx.Done():',
                           'failure.Add(started, f.tag, u.cfg.Addr, r, nil)\n\t\tcase <-ctx.Done():\n\t\t\tfailure.Add(started, f.tag, "", nil, ctx.Err())')
            if text.count('return nil, es') != 2:
                raise ValueError('Frozen MosDNS forward failure paths changed')
            text = text.replace('return nil, es', 'failure.Store(qCtx, started); return nil, es')
        path.write_text(text, encoding='utf-8', newline='\n')
    flushd = source / 'plugin/server/flushd_server/flushd_server.go'
    ftext = flushd.read_text(encoding='utf-8')
    ftext = replace(ftext, '"github.com/IrineSistiana/mosdns/v5/coremain"',
                    '"github.com/IrineSistiana/mosdns/v5/coremain"\n\t"github.com/IrineSistiana/mosdns/v5/pkg/dnsfilter"')
    if ftext.count('dns.Exchange(m, dnsServer)') != 2:
        raise ValueError('Frozen MosDNS flushd server changed')
    ftext = ftext.replace('dns.Exchange(m, dnsServer)', 'dns.Exchange(m, dnsfilter.RawDNSAddr())')
    flushd.write_text(ftext, encoding='utf-8', newline='\n')
    # Bind evidence at the action's response assignment, never at a qtype
    # matcher or on entry to the dual selector (it can pass the original on).
    for plugin, file in (('hosts', 'hosts'), ('sequence', 'built_in'), ('dual_selector', 'dual_selector')):
        path = source / f'plugin/executable/{plugin}/{file}.go'
        text = replace(path.read_text(encoding='utf-8'), '"context"',
                       '"context"\n\t"github.com/IrineSistiana/mosdns/v5/pkg/dnsfilter"')
        assignment = 'qCtx.SetResponse(r)'
        if plugin == 'sequence':
            # pong records local policy; pongerr preserves prior upstream evidence
            # (such as NXDOMAIN or NODATA) without inventing policy on failures.
            anchor = assignment + '\n\treturn nil\n}\n\nfunc setupPong('
            text = replace(text, 'if a.AllowErr && qCtx.R() != nil {',
                           'prev := qCtx.R()\n\tif a.AllowErr && prev != nil {')
            text = replace(text, anchor, anchor.replace(assignment, assignment +
                           '\n\tif !a.AllowErr { dnsfilter.LocalResult(qCtx, r, false) } else { dnsfilter.PreserveResult(qCtx, prev, r) }'))
        elif plugin == 'hosts':
            text = replace(text, assignment, assignment + '\n\t\tdnsfilter.LocalResult(qCtx, r, true)')
        else:
            if text.count(assignment) != 4:
                raise ValueError('Frozen MosDNS dual selector changed')
            text = replace(text, 'qCtxRef := qCtx.Copy()', '''if s.prefer == dns.TypeA {
        defer dnsfilter.PreferDone(qCtx, dnsfilter.ForwardStart(qCtx))
    }
    qCtxRef := qCtx.Copy()''')
            text = text.replace(assignment, assignment + '; dnsfilter.LocalResult(qCtx, r, false)')
        path.write_text(text, encoding='utf-8', newline='\n')
    for transport in ('udp', 'tcp'):
        path = source / f'pkg/server/{transport}.go'
        text = path.read_text(encoding='utf-8')
        text = replace(text, '"context"', '"context"\n\t"github.com/IrineSistiana/mosdns/v5/pkg/dnsfilter"')
        if transport == 'udp':
            signature = 'func (s *UDPServer) ServeUDP(c net.PacketConn) error {'
            args = '"udp", c.LocalAddr()'
            query, context, writer = 'q', 'listenerCtx', 'cmc.writeTo(b, localAddr, ifIndex, remoteAddr)'
            endpoint = '"udp", remoteAddr, c.LocalAddr(), localAddr'
            write_error = '\n\t\t\t\t\ts.opts.Logger.Warn("failed to write response", zap.Stringer("client", remoteAddr), zap.Error(err))\n\t\t\t\t}'
            indent, write_indent = '\t\t\t', '\t\t\t\t'
        else:
            signature = 'func (s *TCPServer) ServeTCP(l net.Listener) error {'
            args = '"tcp", l.Addr()'
            query, context, writer = 'req', 'tcpConnCtx', 'dnsutils.WriteRawMsgToTCP(c, b)'
            endpoint = '"tcp", c.RemoteAddr(), c.LocalAddr(), nil'
            write_error = '\n\t\t\t\t\t\ts.opts.Logger.Warn("failed to write response", zap.Stringer("client", c.RemoteAddr()), zap.Error(err))\n\t\t\t\t\t\treturn\n\t\t\t\t\t}'
            indent, write_indent = '\t\t\t\t\t', '\t\t\t\t\t'
        text = replace(text, signature, signature + f'\n\tfilter := dnsfilter.ForListener({args})')
        serve = f'if err := s.opts.DNSHandler.ServeDNS({context}, qCtx); err != nil {{'
        text = replace(text, indent + serve, indent + f'evaluation, filtered := filter.Begin({query})\n'
                       + indent + 'evaluation.Track(qCtx)\n'
                       + indent + 'if filtered != nil {\n' + indent + '\tqCtx.SetResponse(filtered)\n'
                       + indent + '} else ' + serve)
        text = replace(text, 'r := qCtx.R()', f'r := dnsfilter.WireResponse({query}, qCtx.R())')
        write = f'if _, err := {writer}; err != nil {{' + write_error
        record = f'filter.Record(evaluation, {endpoint}, {query}, r, qCtx)'
        failure = f'filter.Record(evaluation, {endpoint}, {query}, nil, qCtx)'
        text = replace(text, serve, serve + '\n' + indent + '\t' + failure)
        if transport == 'udp':
            text = replace(text, write, write[:-1] + failure + '\n' + write_indent
                           + '} else {\n' + write_indent + '\t' + record + '\n' + write_indent + '}')
            # Keep the failure publication aligned with the logger.
            text = text.replace('\n\t\t\t\t' + failure, '\n\t\t\t\t\t' + failure)
        else:
            text = replace(text, write, write.replace(write_indent + '\treturn', write_indent + '\t' + failure + '\n' + write_indent + '\treturn')
                           + '\n' + write_indent + record)
        path.write_text(text, encoding='utf-8', newline='\n')


def build(output, go, archive=None, *, host_test=False, baseline=False, architecture='amd64'):
    arch = descriptor(architecture)
    lock = json.loads(LOCK.read_text(encoding='utf-8'))
    if subprocess.check_output([go, 'version'], text=True).split()[2] != lock['go_version']:
        raise ValueError('Go toolchain must match the MosDNS filter lock')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='mosdns-filter-', dir=output) as work:
        work = Path(work)
        if archive is None:
            archive = work / 'source.tar.gz'
            with urllib.request.urlopen(lock['source_url'], timeout=30) as response, archive.open('wb') as file:
                shutil.copyfileobj(response, file)
        if digest(archive) != lock['source_sha256']:
            raise ValueError('MosDNS source archive checksum mismatch')
        with tarfile.open(archive) as bundle:
            bundle.extractall(work, filter='data')
        source = work / ('mosdns-' + lock['source_commit'])
        if not baseline:
            patch(source)
        system = platform.system().lower() if host_test else 'linux'
        name = ('mosdns-baseline' if baseline else 'mosdns-filter') + ('.exe' if system == 'windows' else '')
        target = output / name
        environment = {**os.environ, 'GOOS': system, 'GOARCH': arch.name, 'CGO_ENABLED': '0',
                       'GOTOOLCHAIN': 'local', 'GOWORK': 'off', 'GOFLAGS': ''}
        if arch.name == 'amd64':
            environment['GOAMD64'] = 'v1'
        if not baseline and system == platform.system().lower() and arch.name == 'amd64' and platform.machine().lower() in ('amd64', 'x86_64'):
            subprocess.run([go, 'test', '-mod=readonly', './pkg/dnsfilter'], cwd=source, env=environment, check=True)
        subprocess.run([go, 'build', '-mod=readonly', '-trimpath', '-buildvcs=false',
                        '-o', str(target), '.'], cwd=source, env=environment, check=True)
        if not baseline:
            manifest = {**locked_source(), 'target': system + '/' + arch.name, 'sha256': digest(target)}
            (output / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    return target


def install(directory, destination, provenance, *, architecture='amd64'):
    arch = descriptor(architecture)
    directory = Path(directory)
    binary = directory / 'mosdns-filter'
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    if manifest != {**locked_source(), 'target': arch.linux_target, 'sha256': digest(binary)}:
        raise ValueError('MosDNS filter manifest does not match the locked build')
    with binary.open('rb') as stream:
        header = stream.read(20)
    if not arch.matches_elf(header):
        raise ValueError(f'MosDNS filter is not a Linux {arch.name} binary')
    shutil.copyfile(binary, destination)
    Path(destination).chmod(0o755)
    shutil.copyfile(directory / 'manifest.json', provenance)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--go', default='go')
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--host-test', action='store_true')
    parser.add_argument('--baseline', action='store_true')
    args = parser.parse_args()
    print(build(args.output, args.go, args.archive, host_test=args.host_test, baseline=args.baseline))
