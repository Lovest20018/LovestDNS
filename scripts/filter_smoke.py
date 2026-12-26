"""Check blocked answers through the deployed instance's diagnostic API."""


def check_block_responses(configure, query, *, fresh):
    for mode, ttl in (('zero_ip', 300), ('nxdomain', 73)):
        # A first enable without new fields must use the server's defaults.
        fields = {} if fresh and mode == 'zero_ip' else dict(block_mode=mode, block_ttl=ttl)
        state = configure(**fields)
        assert state['live_enabled'] and state['live_revision'] == state['revision']
        assert (state['block_mode'], state['block_ttl']) == (mode, ttl)
        for transport in ('udp', 'tcp'):
            for kind, address in (('A', '0.0.0.0'), ('AAAA', '::'), ('TXT', None)):
                result = query(transport, kind)
                assert result['transport'] == transport and not result['truncated'], result
                assert result['rcode'] == ('NOERROR' if mode == 'zero_ip' else 'NXDOMAIN'), result
                if mode == 'zero_ip' and address:
                    assert result['results'] == [address] and result['available'], result
                    answer, = result['answers']
                    assert (answer['type'], answer['ttl']) == (kind, ttl) and not result['authority'], result
                else:
                    assert not result['available'] and not result['answers'], result
                    soa, = result['authority']
                    assert (soa['type'], soa['ttl'], soa['value'].split()[-1]) == ('SOA', ttl, str(ttl)), result
    print('PASS: UDP/TCP zero IP, NODATA and NXDOMAIN answers with address and SOA TTLs', flush=True)
