import unittest
from unittest.mock import patch

import sync_cinema as c

BASE = 'https://vavoo.to/live2/play3/'
OLD, NEW = BASE + 'old.m3u8', BASE + 'new.m3u8'
TEXT = f"""#EXTM3U
#EXTINF:-1 group-title="SİNEMA",MOVIESMART PREMIUM
{OLD}
#EXTINF:-1 group-title="SİNEMA",SINEMA TV 2
{BASE}other.m3u8
"""


class Cinema(unittest.TestCase):
    def renew(self, status='HTTP 404', media='OK', recheck='OK', link=NEW):
        with patch.object(c, 'check', side_effect=[status, 'OK']), \
                patch.object(c, 'verify_new', return_value=media), \
                patch.object(c.r, 'status', return_value=recheck):
            return c.build(TEXT, {'MOVIESMART PREMIUM': [link]})[0]

    def test_replace_in_place(self):
        self.assertEqual(self.renew(), TEXT.replace(OLD, NEW))

    def test_preserve(self):
        for status in ['OK', 'HTTP 403', 'HTTP 502', 'timeout', 'unstable']:
            self.assertEqual(self.renew(status), TEXT)

    def test_failure(self):
        self.assertEqual(self.renew(media='no audio'), TEXT)
        self.assertEqual(self.renew(recheck='HTTP 404'), TEXT)
        self.assertEqual(self.renew(link='https://example.org/segment.ts'), TEXT)
        self.assertEqual(self.renew(link=BASE + 'other.m3u8'), TEXT)

    def test_outage(self):
        with patch.object(c, 'check', return_value='HTTP 404'):
            with self.assertRaises(ValueError):
                c.build(TEXT, {})

    def test_names(self):
        self.assertEqual(c.station('4K TR: S NEMA A LE 2 HD (1)'), 'SINEMA AILE 2')
        self.assertEqual(c.station('MOVIE SMART PREMIUM (7)'), 'MOVIESMART PREMIUM')
        self.assertNotEqual(c.station('MOVIE SMART PREMIUM 2 (7)'), 'MOVIESMART PREMIUM')
        self.assertNotEqual(c.station('CINEMAXIMUM 10 ʜᴅ (1)'), 'CINEMAXIMUM 1')

    def test_directory(self):
        def item(country, link):
            return dict(name='SINEMA TV (7)', group=country, url=link)
        feed = c.directory([item('Turkey', NEW), item('UK', OLD),
                            item('Turkey', NEW + '?temp=1')])
        self.assertEqual(feed, {'SINEMA TV': [NEW]})

    def test_language(self):
        video = dict(codec_type='video', codec_name='h264')
        audio = dict(codec_type='audio', codec_name='aac')
        self.assertEqual(c.check_language([video]), 'no audio')
        self.assertEqual(c.check_language([audio]), 'no video')
        for lang in ['und', 'tur', 'tr', '']:
            audio['tags'] = {'language': lang}
            self.assertEqual(c.check_language([video, audio]), 'OK')
        audio['tags'] = {'language': 'eng'}
        self.assertNotEqual(c.check_language([video, audio]), 'OK')

    def test_wrong_list(self):
        with self.assertRaises(ValueError):
            c.validate(TEXT.replace('SİNEMA', 'BELGESEL'))
        self.assertEqual(c.TARGET.name, 'sinema.m3u8')
