"""Build the existing SuperTV documentary playlist with Uğur's feed first."""
import concurrent.futures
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



# Match editions explicitly. A language directory can include multilingual
# international streams, so membership alone is never sufficient.
ALIASES = {
    'nationalgeographic': 'natgeo', 'nationalgeographicwild': 'natgeowild',
    'natgeographic': 'natgeo', 'investigationdiscovery': 'discoveryid',
    'discoverychannel': 'discovery', 'historychannel': 'history',
    'trtgenc': 'trtgenç',
}
LOCAL = {'tarihtv', 'yabantv', 'agrotv', 'vavtv', 'trtgenç', 'trtbelgesel'}
BRANDS = LOCAL | {'history', 'bbcearth', 'discovery', 'discoveryid',
                  'natgeo', 'natgeowild', 'lovenature'}
ERRORS = (ValueError, OSError, http.client.HTTPException, RuntimeError, OverflowError)


def station(name):
    base = re.sub(r'\s+[abcd]$', '', name.strip(), flags=re.I)
    key = r.key(re.sub(r'\s*(?:\((?:\d+p|HD|FHD)\)| HD| FHD)$', '', base, flags=re.I))
    return ALIASES.get(key, key)


def directory(address):
    _, data = r.fetch(address, {}, 1000000)
    if len(data) >= 1000000:
        raise ValueError('Oversized directory')
    lines = data.decode('utf-8-sig').splitlines()
    rows = []
    for line, link in zip(lines, lines[1:]):
        if not line.startswith('#EXTINF:') or '[' in line or not link.startswith('https://'):
            continue
        match = re.search(r'tvg-id="(\w+)\.(\w+)@(\w+)"', line)
        if not match:
            continue
        brand, region, edition = match.groups()
        name = station(brand)
        if name not in BRANDS or (region != 'tr' and edition.lower() not in ('turkey', 'turkiye', 'tr')):
            continue
        rows.append(r.Entry(name, link.strip(), {}, -1, -1))
    return rows


def suitable(row, brand):
    from urllib.parse import urlsplit
    try:
        uri = urlsplit(row.link)
        if (uri.scheme != 'https' or not uri.hostname or uri.username is not None
                or uri.query or uri.fragment or re.search(r'[\s\\|]', row.link)
                or re.search(r'(?i)(?:token|signature|expires|auth)=', uri.path)
                or any('?' in v or '\r' in v or '\n' in v for v in row.headers.values())):
            return False
        if brand in LOCAL:
            return True
        # Only accept a new international brand with explicit Turkish default audio.
        _, data = r.fetch(row.link, row.headers, 262144)
        tracks = [line for line in data.decode('utf-8-sig').splitlines()
                  if line.startswith('#EXT-X-MEDIA:') and 'TYPE=AUDIO' in line]
        defaults = [line for line in tracks if re.search(r',DEFAULT=YES(?:,|$)', line)]
        return bool(defaults) and all(re.search(r',LANGUAGE="(?:tr|tur|tr-TR)"', t, re.I)
                                      for t in defaults)
    except ERRORS:
        return False


def build(original, primary, backups, check=r.status, accept=suitable):
    current = index(r.parse(original))
    try:
        first = index(primary)
        if len(first) < 20 or len(first.keys() & current.keys()) * 5 < len(current) * 4:
            raise ValueError('Incomplete primary')
    except ERRORS:
        print('::warning::Primary unavailable or incomplete; checking alternatives')
        first = {}
    groups = {}
    for key, (_, row) in current.items():
        groups.setdefault(station(row.name), []).append(key)
    owners = {row.link: station(row.name) for _, row in current.values()}

    def select(brand):
        keys = groups[brand]
        results = {}
        used = set()
        reasons = Counter()
        candidates = []
        for key in keys:
            if key in first:
                candidates.append(('primary', first[key][1]))
        for rows in backups:
            candidates.extend(('fallback', row) for row in rows if station(row.name) == brand)
        # Reserve working variants before allocating replacements.
        for key in keys:
            prior = current[key][1]
            status = check(prior)
            if status == 'OK':
                results[key] = 'current', prior
                used.add(prior.link)
            else:
                reasons[status] += 1
        seen = set()
        for source, row in candidates:
            exact = r.key(row.name)
            empty = [k for k in keys if k not in results]
            if not empty and source != 'primary':
                break
            identity = row.link, tuple(sorted(row.headers.items()))
            if row.link in used or identity in seen or owners.get(row.link, brand) != brand:
                continue
            seen.add(identity)
            if source == 'primary' and exact in results and results[exact][0] == 'current':
                if row.link == current[exact][1].link:
                    continue
            elif not empty:
                continue
            status = check(row)
            if status != 'OK':
                reasons[status] += 1
                continue
            if not accept(row, brand):
                reasons['language or URL not confirmed'] += 1
                continue
            key = exact if exact in empty or (source == 'primary' and exact in results and results[exact][0] == 'current') else empty[0]
            results[key] = source, row
            used.add(row.link)
        return results, reasons

    selected = {}
    report = []
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        for brand, (results, reasons) in zip(groups, pool.map(select, groups)):
            selected.update(results)
            name = current[groups[brand][0]][1].name
            detail = ', '.join(f'{msg} ({n})' for msg, n in reasons.items()) or '-'
            report.append(f'| {name} | {len(results)}/{len(groups[brand])} | {detail} |')
    if not selected:
        raise ValueError('No playable media; preserving published file')
    output = ['#EXTM3U']
    expected = []
    summary = Counter()
    for key, (info, prior) in current.items():
        source, row = selected.get(key, ('unresolved', prior))
        summary[source] += 1
        output.append(info)
        for tag, header in list(r.HEADERS.items())[2:]:
            if header in row.headers:
                output.append(tag + row.headers[header])
        output.append(row.link)
        expected.append((key, row.link, row.headers))
    text = '\n'.join(output) + '\n'
    actual = [(r.key(x.name), x.link, x.headers) for x in r.parse(text)[1]]
    if actual != expected or list(index(r.parse(text))) != list(current):
        raise ValueError('Output verification failed')
    return text if summary['primary'] or summary['fallback'] else original, summary, report


def main():
    try:
        primary = read_feed(PRIMARY)
    except ERRORS:
        primary = ([], [])
    backups = []
    for source in ['ftm2941/listeler/main/belgesel.m3u8', 'etumen/super-kanallar/main/boncuk',
                   'https://raw.githubusercontent.com/iptv-org/iptv/master/streams/tr.m3u',
                   'https://iptv-org.github.io/iptv/languages/tur.m3u',
                   'https://iptv-org.github.io/iptv/countries/tr.m3u']:
        try:
            backups.append(directory(source) if source.startswith('https:') else read_feed(source)[1])
        except ERRORS:
            print('::warning::Fallback unavailable')
    original = TARGET.read_text(encoding='utf-8')
    text, stats, report = build(original, primary, backups)
    title = 'Ugur primary: ' + str(dict(stats))
    print(title)
    for line in report:
        print(line)
    if stats['unresolved']:
        print('::warning::Unverified entries kept unchanged')
    if 'GITHUB_STEP_SUMMARY' in os.environ:
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            print('## ' + title, '', '| Channel | Verified | Rejected checks |', '|---|---|---|', *report, sep='\n', file=f)
    if original != text:
        TARGET.write_text(text, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
