import unittest
from unittest.mock import patch
import sync_documentaries as s

BASE = 'https://vavoo.to/live2/play3/'
FIRST = BASE + '100.m3u8'
SECOND = BASE + '200.m3u8'
NEW = BASE + '300.m3u8'
TEXT = ('#EXTM3U\n#EXTINF:-1 group-title="BELGESEL",History\n' + FIRST +
        '\n#EXTINF:-1 group-title="BELGESEL",History b\n'
        '#EXT-X-ORIGIN:https://example.org\n' + SECOND + '\n')


def item(name='HISTORY CHANNEL HD (1)', link=NEW, group='Turkey'):
    return dict(name=name, url=link, group=group)


class TestRenewal(unittest.TestCase):
    def run_case(self, status='HTTP 404', verdict='OK', candidates=None):
        feed = s.directory(candidates if candidates is not None else [item()])
        with patch.object(s.r, 'status', return_value='OK'):
            return s.build(TEXT, [('Vavoo', feed)],
                           lambda row: 'OK' if row.link == FIRST else status,
                           lambda row: verdict)[0]

    def test_no_change_if_healthy(self):
        self.assertEqual(self.run_case('OK'), TEXT)

    def test_same_playlist_and_remove_stale_headers(self):
        out = self.run_case()
        self.assertEqual(out, TEXT.split('#EXT-X-ORIGIN')[0] + NEW + '\n')
        self.assertEqual(self.run_case(candidates=[item(link=FIRST)]), TEXT)

    def test_temporary_or_unconfirmed(self):
        for status in ('timeout', 'HTTP 403', 'HTTP 502', 'HTTP 429'):
            self.assertEqual(self.run_case(status), TEXT)
        for result in ('Turkish audio unconfirmed', 'no audio', 'no video'):
            self.assertEqual(self.run_case(verdict=result), TEXT)

    def test_identity_and_address(self):
        invalid = [item('VIASAT HISTORY'), item('BBC EARTH PREMIERE (7)'),
                   item(group='Germany'), item(link=NEW + '?token=x'),
                   item(link='http://127.0.0.1/index.m3u8'),
                   item(link='https://vavoo.to.example.org/live2/play3/1.m3u8')]
        self.assertFalse(s.directory(invalid))
        self.assertEqual(self.run_case(candidates=invalid), TEXT)
        self.assertEqual(set(s.directory([item('4K TR: NATIONAL GEOGRAPHIC WILD HD (1)'),
                                          item('DISCOVERY ID (7)')])), {'natgeowild', 'discoveryid'})

    def test_language(self):
        video = dict(codec_type='video', codec_name='h264')
        def track(lang):
            return dict(codec_type='audio', codec_name='aac', tags={'language': lang})
        for lang in ['tr', 'tur', 'TUR']:
            self.assertEqual(s.check_language([video, track(lang)]), 'OK')
        for tracks in [[video], [track('tur')], [video, track('eng')],
                       [video, track('')], [video, track('eng'), track('tur')]]:
            self.assertNotEqual(s.check_language(tracks), 'OK')

    def test_failed_recheck(self):
        with patch.object(s.r, 'status', return_value='timeout'):
            out = s.build(TEXT, [('Vavoo', s.directory([item()]))],
                          lambda row: 'OK' if row.link == FIRST else 'HTTP 410',
                          lambda row: 'OK')[0]
        self.assertEqual(out, TEXT)

    def test_outage(self):
        with self.assertRaises(ValueError):
            s.build(TEXT, [], lambda _: 'DNS')

    def test_redirect_target_never_published(self):
        row = s.directory([item()])['history'][0]
        with patch.object(s.r, 'fetch', return_value=('https://temporary.invalid/session', b'G'*800)), \
                patch.object(s, 'verify_tracks', return_value='OK'):
            self.assertEqual(s.verify_new(row), 'OK')
            self.assertEqual(row.link, NEW)
