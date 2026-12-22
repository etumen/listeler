"""Renew only failed SuperTV documentary entries in place."""
import concurrent.futures
import json
import subprocess
import time
from urllib.parse import urlsplit, urljoin
import http.client
import os
import pathlib
import re
from collections import Counter
import refresh as r

PRIMARY = 'ugur2941/b-t-n-kanallar/main/belgesel'
TARGET = pathlib.Path('belgesel.m3u8')


def read_feed(source):
    _, data = r.fetch('https://raw.githubusercontent.com/' + source, {}, 1000000)
    if len(data) >= 1000000:
        raise ValueError('Oversized playlist')
    return r.parse(data.decode('utf-8-sig'))


def index(feed):
    lines, rows = feed
    result = {}
    for row in rows:
        info = lines[row.info].strip()
        k = r.key(row.name)
        if not k or k in result or 'group-title="BELGESEL"' not in info:
            raise ValueError('Invalid documentary list')
        result[k] = info, row
    return result


# The TV app consumes one playlist. Never publish temporary redirect targets.
ERRORS = (ValueError, OSError, http.client.HTTPException, RuntimeError, OverflowError,
          subprocess.SubprocessError, RecursionError)
VAVOO = re.compile(r'https://vavoo[.]to/live2/play[0-9]*/[A-Za-z0-9_-]+(?:[.]m3u8)?')
STATIONS = {
    'TARIH TV': 'tarihtv', 'BBC EARTH': 'bbcearth',
    'HISTORY': 'history', 'HISTORY CHANNEL': 'history',
    'DISCOVERY CHANNEL': 'discovery', 'DISCOVERY': 'discovery',
    'DISCOVERY ID': 'discoveryid', 'INVESTIGATION DISCOVERY': 'discoveryid',
    'NAT GEO WILD': 'natgeowild', 'NATIONAL GEOGRAPHIC WILD': 'natgeowild',
    'NAT GEO': 'natgeo', 'NATIONAL GEOGRAPHIC': 'natgeo',
    'LOVE NATURE': 'lovenature', 'YABAN': 'yabantv', 'YABAN TV': 'yabantv',
    'TRT GENÇ': 'trtgenç', 'TRT GENC': 'trtgenç', 'TRT BELGESEL': 'trtbelgesel',
    'AGRO TV': 'agrotv', 'VAV TV': 'vavtv',
}


def family(name):
    return r.key(re.sub(r'\s+[a-d]$', '', name, flags=re.I))


def directory(data):
    if not isinstance(data, list):
        raise ValueError('Invalid directory')
    out = {}
    for item in data:
        if not isinstance(item, dict) or item.get('group') != 'Turkey':
            continue
        name, link = item.get('name'), item.get('url')
        if not isinstance(name, str) or not isinstance(link, str) or not VAVOO.fullmatch(link):
            continue
        name = re.sub(r'^4K TR:\s*', '', name.upper().strip())
        name = re.sub(r'\s+\(\d+\)$', '', name)
        name = re.sub(r'\s+(?:FHD|UHD|HD\+?|HEVC|RAW|4K)$', '', name)
        brand = STATIONS.get(name)
        if brand:
            out.setdefault(brand, []).append(r.Entry(brand, link, {}, -1, -1))
    return out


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


def eligible(row, trusted_hosts):
    uri = urlsplit(row.link)
    if uri.hostname == 'vavoo.to':
        return not row.headers and bool(VAVOO.fullmatch(row.link))
    return (uri.scheme == 'https' and uri.hostname in trusted_hosts and not row.headers
            and uri.username is None and uri.port in (None, 443) and not uri.query
            and not uri.fragment and bool(re.fullmatch(r'/[A-Za-z0-9_./-]+\.m3u8', uri.path))
            and not re.search(r'[A-Za-z0-9_-]{48,}', uri.path))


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
    if not all(str(t.get('tags', {}).get('language', '')).lower() in ('tr', 'tur', 'tr-tr')
               for t in defaults):
        return 'Turkish audio unconfirmed'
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


def existing(row):
    status = r.status(row)
    if status != 'OK':
        # The pinned probe normally caches failures; take a fresh sample.
        time.sleep(1)
        status = r.probe.__wrapped__(row.link, tuple(sorted(row.headers.items())))
    return status


def build(original, feeds, check=existing, verify=verify_new):
    parsed = r.parse(original)
    current = index(parsed)
    if not current:
        raise ValueError('Empty target')
    rows = parsed[1]
    used = {x.link for x in rows}
    hosts = {urlsplit(x.link).hostname for x in rows}
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        statuses = list(pool.map(check, rows))
    if 'OK' not in statuses:
        raise ValueError('All current checks failed; refusing mass changes')

    lines = original.splitlines(keepends=True)
    summary, report, cache, changes = Counter(), [], {}, {}
    for row, status in zip(rows, statuses):
        reason = 'working'
        if status != 'OK':
            # Do not replace region-limited or intermittently slow working streams.
            reason = 'preserved'
            if status in ('HTTP 404', 'HTTP 410', 'not media', 'TLS', 'DNS', 'empty HLS'):
                reason = 'unresolved'
                for label, feed in feeds:
                    for candidate in feed.get(family(row.name), [])[:12]:
                        link = candidate.link
                        if link in used:
                            continue
                        try:
                            if not eligible(candidate, hosts):
                                continue
                            if link not in cache:
                                cache[link] = verify(candidate)
                            if cache[link] != 'OK':
                                continue
                            # Re-open the stable entry, not its transient destination.
                            if r.status(candidate) != 'OK':
                                continue
                        except ERRORS:
                            cache[link] = 'unavailable'
                            continue
                        changes[row.index] = (row, link)
                        used.add(link)
                        reason = label
                        break
                    if row.index in changes:
                        break
        summary[reason] += 1
        name = re.sub(r'[^\w .,-]', '', row.name)[:70]
        report.append(f'| {name} | {status} | {reason} |')

    for i in sorted(changes, reverse=True):
        row, link = changes[i]
        block = lines[row.info+1:i]
        if any(not line.startswith(tuple(r.HEADERS)) for line in block):
            raise ValueError('Unexpected channel metadata')
        lines[row.info+1:i+1] = [link + ('\r\n' if lines[i].endswith('\r\n') else '\n')]
    text = ''.join(lines)
    result = r.parse(text)
    if list(index(result)) != list(current):
        raise ValueError('Channel identity or order changed')
    for old, new in zip(rows, result[1]):
        expected = (changes[old.index][1], {}) if old.index in changes else (old.link, old.headers)
        if (new.link, new.headers) != expected:
            raise ValueError('Unexpected stream or header change')
    print('Candidate checks:', dict(Counter(cache.values())))
    return text, summary, report


def main():
    original = TARGET.read_bytes().decode('utf-8')
    feeds = []
    try:
        feeds.append(('Vavoo', load_directory()))
        print('Vavoo Turkey candidates:', sum(map(len, feeds[0][1].values())))
    except ERRORS:
        print('::warning::Vavoo directory unavailable')
    for label, source in [('Ugur', PRIMARY), ('FTM', 'ftm2941/listeler/main/belgesel.m3u8'),
                          ('Boncuk', 'etumen/super-kanallar/main/boncuk'), ('TR', None)]:
        try:
            rows = read_feed(source)[1] if source else r.public_tr()
            feed = {}
            for row in rows:
                feed.setdefault(family(row.name), []).append(row)
            feeds.append((label, feed))
        except ERRORS:
            print('::warning::Fallback unavailable: ' + label)
    text, stats, report = build(original, feeds)
    title = 'Documentary check: ' + str(dict(stats))
    print(title)
    for line in report:
        print(line)
    if not feeds or feeds[0][0] != 'Vavoo':
        raise ValueError('No Vavoo directory; publication suspended')
    if 'GITHUB_STEP_SUMMARY' in os.environ:
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            print('## ' + title, '', '| Channel | Current | Result |', '|---|---|---|',
                  *report, sep='\n', file=f)
    if original != text:
        TARGET.write_bytes(text.encode('utf-8'))


if __name__ == '__main__':
    main()
