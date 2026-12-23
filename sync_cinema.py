"""Refresh only existing SİNEMA stations; keep uncertain language tracks."""
import concurrent.futures
from collections import Counter
import http.client
import json
import os
import pathlib
import re
import subprocess
import time
from urllib.parse import urljoin

import cinema_refresh as r

TARGET = pathlib.Path('sinema.m3u8')
PERMANENT = {'HTTP 404', 'HTTP 410', 'not media', 'empty HLS'}
ERRORS = (ValueError, OSError, http.client.HTTPException, RuntimeError,
          OverflowError, subprocess.SubprocessError, RecursionError)
VAVOO = re.compile(r'https://vavoo[.]to/live2/play[0-9]*/[A-Za-z0-9_-]+(?:[.]m3u8)?')


def station(name):
    name = name.upper().replace('İ', 'I').replace('Ş', 'S').replace('Ç', 'C')
    name = re.sub(r'^4K TR:\s*', '', name.strip())
    name = re.sub(r'\s+\(\d+\)$', '', name)
    name = re.sub(r'\s+(?:FHD|HD|ʜᴅ|UHD|4K)$', '', name)
    for old, new in [('MOVIE SMART', 'MOVIESMART'), ('YE IL AM', 'YESILCAM'),
                     ('S NEMA', 'SINEMA'), ('A LE', 'AILE'), ('AKS YON', 'AKSIYON'),
                     ('SINEMA TV 1001', 'SINEMA 1001'), ('SINEMA TV AKSIYON', 'SINEMA AKSIYON')]:
        name = name.replace(old, new)
    name = re.sub(r'\bYERL\b', 'YERLI', name)
    if name == 'SINEMA KOMED':
        return 'SINEMA KOMEDI'
    if name in ('SINEMA AILE', 'SINEMA AKSIYON', 'SINEMA YERLI'):
        return name + ' 1'
    return name


def directory(data):
    if not isinstance(data, list):
        raise ValueError('Malformed directory')
    result = {}
    for item in data:
        if not isinstance(item, dict) or item.get('group') != 'Turkey':
            continue
        name, link = item.get('name'), item.get('url')
        if isinstance(name, str) and isinstance(link, str) and VAVOO.fullmatch(link):
            result.setdefault(station(name), []).append(link)
    return result


def load_directory():
    conn = http.client.HTTPSConnection('vavoo.to', timeout=20)
    try:
        conn.request('GET', '/live2/index?countries=all&output=json',
                     headers={'Accept': 'application/json'})
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError('Directory unavailable')
        data = res.read(25000001)
        if len(data) > 25000000:
            raise ValueError('Oversized directory')
        result = directory(json.loads(data))
        if not result:
            raise ValueError('Empty directory')
        return result
    finally:
        conn.close()


def verify_tracks(sample):
    # ffprobe only sees a bounded local buffer. It cannot open an external playlist.
    if len(sample) < 564 or sample[:377:188] != b'GGG':
        return 'invalid media'
    cmd = ['ffprobe', '-v', 'error', '-protocol_whitelist', 'pipe', '-f', 'mpegts',
           '-show_entries', 'stream=codec_type,codec_name:stream_tags=language:stream_disposition=default',
           '-of', 'json', 'pipe:0']
    p = subprocess.run(cmd, input=sample, capture_output=True, timeout=8)
    if p.returncode:
        return 'unreadable media'
    return check_language(json.loads(p.stdout).get('streams', []))


def check_language(streams):
    if not any(t.get('codec_type') == 'video' and t.get('codec_name') for t in streams):
        return 'no video'
    audio = [t for t in streams if t.get('codec_type') == 'audio' and t.get('codec_name')]
    if not audio:
        return 'no audio'
    defaults = [t for t in audio if t.get('disposition', {}).get('default')] or audio
    language = str(defaults[0].get('tags', {}).get('language', '')).lower()
    if language not in ('tr', 'tur', 'tr-tr', '', '?', '???', 'und', 'unk'):
        return 'other language'
    return 'OK'


def verify_new(row):
    u = row.link
    for _ in range(4):
        u, data = r.fetch(u, {}, 1000000)
        if not data.lstrip(b'\xef\xbb\xbf \r\n').startswith(b'#EXTM3U'):
            return verify_tracks(data)
        manifest = data.decode('utf-8-sig')
        if re.search(r'#EXT-X-(?:SESSION-)?KEY:(?!METHOD=NONE(?:,|$))', manifest, re.M):
            return 'encrypted'
        if re.search(r'#EXT-X-MEDIA:.*TYPE=AUDIO', manifest):
            return 'separate audio unconfirmed'
        links = [line.strip() for line in manifest.splitlines()
                 if line.strip() and not line.strip().startswith('#')]
        if not links:
            return 'empty HLS'
        u = urljoin(u, links[-2] if '#EXTINF:' in manifest and len(links) > 1 else links[0])
    return 'HLS depth'


def validate(text):
    lines, rows = r.parse(text)
    if not rows or lines[0] != '#EXTM3U':
        raise ValueError('Invalid playlist')
    if len({station(row.name) for row in rows}) != len(rows):
        raise ValueError('Duplicate channel')
    if len({row.link for row in rows}) != len(rows):
        raise ValueError('Duplicate URL')
    for row in rows:
        if ('group-title="SİNEMA"' not in lines[row.info] or row.headers
                or not VAVOO.fullmatch(row.link)):
            raise ValueError('Unexpected channel or address')
    return rows


def check(row):
    # Bypass the validator's cache for every retry.
    first = r.status(row)
    status = first
    for attempt in range(1, 4):
        if status == 'OK':
            break
        time.sleep(10)
        status = r.probe.__wrapped__(row.link, ())
        print(f'{row.name}: retry {attempt}/3: {status}', flush=True)
        if status == 'OK':
            return status
        if first != status:
            first = 'unstable'
    return first


def build(original, feed):
    rows = validate(original)
    used = {row.link for row in rows}
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        statuses = list(pool.map(check, rows))
    if 'OK' not in statuses:
        raise ValueError('All channels unavailable, preserving playlist')
    lines = original.splitlines(keepends=True)
    stats, report = Counter(), []
    for row, status in zip(rows, statuses):
        action = 'working' if status == 'OK' else 'preserved'
        if status in PERMANENT:
            for link in feed.get(station(row.name), [])[:12]:
                if link in used or not VAVOO.fullmatch(link):
                    continue
                candidate = r.Entry(row.name, link, {}, -1, -1)
                try:
                    if verify_new(candidate) != 'OK' or r.status(candidate) != 'OK':
                        continue
                except ERRORS:
                    continue
                lines[row.index] = lines[row.index].replace(row.link, link)
                used.add(link)
                action = 'renewed'
                break
        stats[action] += 1
        report.append(f'| {row.name} | {status} | {action} |')
    result = ''.join(lines)
    if [x.name for x in validate(result)] != [x.name for x in rows]:
        raise ValueError('Channel names or order changed')
    return result, stats, report


def main():
    original = TARGET.read_bytes().decode('utf-8')
    feed = load_directory()
    if not any(station(row.name) in feed for row in validate(original)):
        raise ValueError('No matching cinema stations')
    result, stats, report = build(original, feed)
    summary = '\n'.join([f'## Cinema check: {dict(stats)}', '',
                         '| Station | Status | Result |', '|---|---|---|', *report])
    print(summary)
    if 'GITHUB_STEP_SUMMARY' in os.environ:
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            print(summary, file=f)
    if result != original:
        TARGET.write_bytes(result.encode('utf-8'))


if __name__ == '__main__':
    main()
