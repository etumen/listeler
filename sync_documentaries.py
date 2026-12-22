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


def build(original, primary, backups, check=r.status):
    current = index(r.parse(original))
    first = index(primary)
    if len(first) < 20 or len(first.keys() & current.keys()) * 5 < len(current) * 4:
        raise ValueError('Incomplete or mismatched primary; keeping published list')
    keys = list(first) + [k for k in current if k not in first]

    def select(k):
        prior = current.get(k)
        options = []
        if k in first:
            options.append(('primary', first[k][1]))
        if prior:
            options.append(('current', prior[1]))
        for backup in backups:
            options.extend(('fallback', row) for row in backup.get(k, []))
        seen = set()
        for source, row in options:
            identity = row.link, tuple(sorted(row.headers.items()))
            if identity not in seen and check(row) == 'OK':
                return source, row
            seen.add(identity)
        return ('unresolved', prior[1]) if prior else ('skipped', None)

    output = ['#EXTM3U']
    expected = []
    summary = Counter()
    report = []
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        for k, (source, row) in zip(keys, pool.map(select, keys)):
            summary[source] += 1
            info, label = first.get(k) or current[k]
            name = re.sub(r'[^\w .,-]', '', label.name)[:70]
            report.append(f'| {name} | {source} |')
            if not row:
                continue
            output.append(info)
            for tag, header in list(r.HEADERS.items())[2:]:
                if header in row.headers:
                    output.append(tag + row.headers[header])
            output.append(row.link)
            expected.append((k, row.link, row.headers))
    if not summary['primary']:
        raise ValueError('No validated primary media; keeping published list')
    text = '\n'.join(output) + '\n'
    actual = [(r.key(x.name), x.link, x.headers) for x in r.parse(text)[1]]
    if actual != expected or not current.keys() <= index(r.parse(text)).keys():
        raise ValueError('Output verification failed')
    return text, summary, report


def main():
    primary = read_feed(PRIMARY)
    backups = []
    for source in ['ftm2941/listeler/main/belgesel.m3u8', 'etumen/super-kanallar/main/boncuk', None]:
        try:
            rows = read_feed(source)[1] if source else r.public_tr()
            backups.append(r.lookup(rows))
        except (ValueError, OSError, http.client.HTTPException, RuntimeError):
            print('::warning::Fallback unavailable')
    original = TARGET.read_text(encoding='utf-8')
    text, stats, report = build(original, primary, backups)
    title = 'Ugur primary: ' + str(dict(stats))
    print(title)
    if stats['unresolved']:
        print('::warning::Unverified entries kept unchanged')
    if 'GITHUB_STEP_SUMMARY' in os.environ:
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            print('## ' + title, '', '| Channel | Source |', '|---|---|', *report, sep='\n', file=f)
    if original != text:
        TARGET.write_text(text, encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
