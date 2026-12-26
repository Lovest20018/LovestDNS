import struct

import pytest
import server
from dns_wire import parse_response, read_name


def packet(kind, data, section="answers", flags=0x8180, rrtype=None, ttl=0):
    query = (struct.pack("!HHHHHH", 7, 0x0100, 1, 0, 0, 0)
             + server.base._encode_dns_name("example.com")
             + struct.pack("!HH", server.base.DNS_RECORD_TYPES[kind], 1))
    counts = [1 if key == section else 0 for key in ("answers", "authority", "additional")]
    record = b"\xc0\x0c" + struct.pack("!HHIH", rrtype or server.base.DNS_RECORD_TYPES[kind], 1, ttl, len(data)) + data
    return struct.pack("!HHHHHH", 7, flags, 1, *counts) + query[12:] + record


@pytest.mark.parametrize("kind,data,expected", [
    ("TXT", b"\x03one\x03two", "onetwo"),
    ("NS", b"\xc0\x0c", "example.com"),
    ("PTR", b"\xc0\x0c", "example.com"),
    ("MX", b"\x00\x0a\xc0\x0c", "10 example.com"),
    ("SRV", b"\x00\x01\x00\x02\x01\xbb\xc0\x0c", "1 2 443 example.com"),
    ("HTTPS", b"\x00\x01\x00\x00\x03\x00\x02\x01\xbb", "1 . key3=0x01bb"),
])
def test_supported_types_and_compression(kind, data, expected):
    result = parse_response(packet(kind, data), 7, "example.com", kind)
    assert result["answers"][0]["value"] == expected
    assert result["answers"][0]["ttl"] == 0


@pytest.mark.parametrize("kind,data", [("TXT", b"\x05x"), ("MX", b"\x00"), ("SRV", b"\x00" * 5),
                                     ("HTTPS", b"\x00\x01\x00\x00\x03\x00\x05\x01")])
def test_malformed_rdata_is_rejected(kind, data):
    with pytest.raises(ValueError):
        parse_response(packet(kind, data), 7, "example.com", kind)


def test_authority_and_additional_are_not_target_answers():
    result = parse_response(packet("TXT", b"\x03abc", "additional"), 7, "example.com", "TXT")
    assert result["answers"] == []
    assert result["additional"][0]["value"] == "abc"
    assert result["debug"] == []


@pytest.mark.parametrize("code,ttl", [(0, 0), (3, 73)])
def test_negative_soa_authority(code, ttl):
    names = b"\x02ns\xc0\x0c\x0ahostmaster\xc0\x0c"
    data = names + struct.pack("!5I", 4294967295, 3600, 600, 86400, ttl)
    wire = packet("TXT", data, "authority", 0x8180 | code, rrtype=6, ttl=ttl)
    result = parse_response(wire, 7, "example.com", "TXT")
    assert result["rcode_value"] == code and result["answers"] == []
    assert result["authority"] == [{
        "name": "example.com", "type": "SOA", "class": 1, "ttl": ttl,
        "value": f"ns.example.com hostmaster.example.com 4294967295 3600 600 86400 {ttl}",
    }]
    for invalid in (data[:-1], data + b"\0", names[:4]):
        with pytest.raises(ValueError):
            parse_response(packet("TXT", invalid, "authority", rrtype=6), 7)


def test_compression_expanded_length_counts_label_lengths_and_root():
    suffix = (b'\x3f' + b'a' * 63) * 3 + b'\0'
    label = b'b' * 61
    compressed = bytes([len(label)]) + label + b'\xc0\x00'
    name, end = read_name(suffix + compressed, len(suffix))
    assert name == '.'.join(['b' * 61, *(['a' * 63] * 3)])
    assert end == len(suffix + compressed)
    with pytest.raises(ValueError, match='255 octets'):
        read_name(suffix + b'\x3e' + label + b'b\xc0\x00', len(suffix))


def test_name_reader_rejects_a_cycle_through_a_label():
    with pytest.raises(ValueError, match='compression pointer loop'):
        read_name(b'\x01a\xc0\x00', 0)
