"""Generate a compact, offline subset of the IEEE MA-L public assignments.

Input: https://standards-oui.ieee.org/oui/oui.csv (download separately).
No organizational addresses, client information or runtime web requests.
"""
from collections import defaultdict
import csv
import json
from pathlib import Path
import re
import sys


BRANDS = {
    'Apple': r'Apple,? Inc', 'Samsung': r'Samsung Electronics', 'Xiaomi': r'(?:Beijing )?Xiaomi',
    'Huawei': r'Huawei (?:Technologies|Device)', 'Honor': r'Honor Device', 'Google': r'Google(?:,? (?:Inc|LLC))?',
    'Intel': r'Intel (?:Corporate|Corporation)', 'Espressif': r'Espressif', 'TP-Link': r'TP-?Link',
    'Raspberry Pi': r'Raspberry Pi', 'ASUS': r'ASUSTek', 'MikroTik': r'(?:MikroTik|Mikrotikls|Routerboard\.com)',
    'Ubiquiti': r'Ubiquiti', 'Synology': r'Synology', 'QNAP': r'QNAP', 'NVIDIA': r'NVIDIA',
    'OPPO': r'(?:Guangdong )?OPPO', 'vivo': r'vivo Mobile', 'Amazon': r'Amazon Technologies',
    'Haier': r'(?:Qingdao )?Haier', 'Midea': r'(?:Guangdong )?Midea', 'Tuya': r'(?:Hangzhou )?Tuya',
    'Sony': r'Sony (?:Corporation|Interactive)', 'LG': r'LG Electronics', 'Dell': r'Dell',
    'Lenovo': r'Lenovo', 'Realtek': r'Realtek', 'Microsoft': r'Microsoft', 'Hikvision': r'Hangzhou Hikvision',
}


def generate(source):
    assignments = defaultdict(set)
    with source.open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            prefix = row['Assignment'].upper()
            if not re.fullmatch('[0-9A-F]{6}', prefix) or int(prefix[:2], 16) & 3:
                continue
            for brand, pattern in BRANDS.items():
                if re.match(pattern + r'\b', row['Organization Name'].strip(), re.I):
                    assignments[brand].add(prefix)
                    break
    if not assignments or sum(map(len, assignments.values())) < 1000:
        raise ValueError('Incomplete MA-L input')
    return {brand: ' '.join(sorted(values)) for brand, values in sorted(assignments.items())}


if __name__ == '__main__':
    target = Path(__file__).resolve().parents[1] / 'integrated/runtime/source_oui.json'
    target.write_text(json.dumps(generate(Path(sys.argv[1])), indent=2) + '\n', encoding='utf-8', newline='\n')
