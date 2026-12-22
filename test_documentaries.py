import unittest
from unittest.mock import patch
import sync_documentaries as s

r = s.r
original = s.TARGET.read_text(encoding='utf-8')
rows = r.parse(original)[1]


def entry(name, path):
    return r.Entry(name, 'https://example.org/' + path, {}, -1, -1)


class Renewal(unittest.TestCase):
    def test_all_groups_without_primary(self):
        new = [entry(name, name) for name in sorted(s.BRANDS)]
        result, stats, _ = s.build(original, ([], []), [new],
                                   lambda x: 'OK' if x in new else 'HTTP 404', lambda *_: True)
        out = r.parse(result)[1]
        self.assertEqual([x.name for x in rows], [x.name for x in out])
        self.assertEqual(stats['fallback'], 13)
        self.assertEqual(len({x.link for x in out if 'example.org' in x.link}), 13)
        for item in out:
            if 'example.org' in item.link:
                self.assertEqual(s.station(item.name), item.link.split('/')[-1])

    def test_preserve(self):
        result, _, _ = s.build(original, r.parse(original), [[entry('Other', 'other')]], lambda _: 'OK')
        self.assertEqual(original, result)
        with self.assertRaises(ValueError):
            s.build(original, ([], []), [], lambda _: 'TLS')

    def test_alias_and_no_cross_match(self):
        new = entry('National Geographic Wild HD', 'wild')
        result, _, _ = s.build(original, ([], []), [[new, new]],
                               lambda x: 'OK' if x == new else 'TLS', lambda *_: True)
        self.assertEqual([x.name for x in r.parse(result)[1] if x.link == new.link], ['Nat Geo Wild'])

    def test_audio(self):
        for lang, expected in [('en', False), ('tr', True), ('tur', True)]:
            data = f'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,DEFAULT=YES,LANGUAGE="{lang}"'
            with patch.object(r, 'fetch', return_value=('', data.encode())):
                self.assertEqual(s.suitable(entry('History', 'h'), 'history'), expected)
        self.assertFalse(s.suitable(entry('Tarih TV', 't?token=x'), 'tarihtv'))

    def test_region(self):
        data = b'#EXTINF:-1 tvg-id="LoveNature.ca@HD",Love Nature\nhttps://example.org/x\n#EXTINF:-1 tvg-id="TarihTV.tr@HD",Tarih TV\nhttps://example.org/t'
        with patch.object(r, 'fetch', return_value=('', data)):
            self.assertEqual([x.name for x in s.directory('test')], ['tarihtv'])

    def test_primary_replacement(self):
        target = next(e for e in rows if e.name == 'BBC earth')
        primary = r.parse(original.replace(target.link, 'https://example.org/fresh', 1))
        result, stats, _ = s.build(original, primary, [], lambda _: 'OK', lambda *_: True)
        self.assertEqual(stats['primary'], 1)
        self.assertEqual(result, original.replace(target.link, 'https://example.org/fresh', 1))

    def test_reject_unconfirmed(self):
        new = entry('History', 'new')
        result, _, _ = s.build(original, ([], []), [[new]],
                               lambda x: 'OK' if x == new or x.name == 'Agro Tv' else 'TLS',
                               lambda *_: False)
        self.assertEqual(original, result)


def live_recovery():
    # In-memory only. Never write the deliberately broken input to the playlist.
    broken = original
    for row in rows:
        if s.station(row.name) == 'agrotv':
            broken = broken.replace(row.link, 'https://example.invalid/missing.m3u8')
    assert broken != original
    candidates = s.directory('https://raw.githubusercontent.com/iptv-org/iptv/master/streams/tr.m3u')
    result, stats, _ = s.build(broken, ([], []), [candidates])
    recovered = next(x for x in r.parse(result)[1] if s.station(x.name) == 'agrotv')
    assert stats['fallback'] and r.status(recovered) == 'OK'
    assert any(x.link == recovered.link and s.station(x.name) == 'agrotv' for x in candidates)
    print('OK live Agro TV recovery from TR directory with primary offline')
