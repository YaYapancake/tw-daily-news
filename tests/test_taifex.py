import unittest
from email.utils import format_datetime
from unittest.mock import patch
import build_news as b


def feed(title, url, hours=0):
    date = format_datetime(b.datetime.now(b.TZ) - b.timedelta(hours=hours))
    return (f'<rss><channel><item><title>{title}</title><link>{url}</link>'
            f'<pubDate>{date}</pubDate></item></channel></rss>').encode()


class TestTaifex(unittest.TestCase):
    def collect(self, responses):
        def fetch(url, **kw):
            if any(s['url'] == url and s['kind'] != 'rss' for s in b.SOURCES):
                return b'[]'
            value = responses.get(url, b'<rss><channel/></rss>')
            if isinstance(value, Exception):
                raise value
            return value
        with patch.object(b, 'fetch', side_effect=fetch) as mock:
            items, status, now = b.collect()
        return items, status, b.render_page(items, status, now), mock

    def setUp(self):
        self.a, self.p = [s['url'] for s in b.SOURCES if s['name'] in b.TAIFEX_NAMES]
        self.m = b.TAIFEX_MEDIA['url']
        self.link = 'https://news.google.com/rss/articles/ABC'
        self.story = feed('期交所調整保證金 - 經濟日報', self.link)

    def test_official_recovery(self):
        items, status, page, mock = self.collect({
            self.a: feed('期交所公告測試', '/cht/11/newsDetail?idx=1'),
            self.p: feed('期交所新聞稿測試', 'https://www.taifex.com.tw/cht/11/newsDetail?idx=2')})
        self.assertEqual({r['source'] for r in items}, b.TAIFEX_NAMES)
        self.assertNotIn(self.m, [call.args[0] for call in mock.call_args_list])
        self.assertNotIn('hisNews', page)

    def test_failures_are_visible(self):
        items, status, page, mock = self.collect({
            self.a: PermissionError('403'), self.p: b'<html/>', self.m: self.story})
        self.assertEqual([(i['cat'], i['source']) for i in items],
                         [('媒體新聞', b.TAIFEX_MEDIA['name'])])
        self.assertEqual(sum(not x['ok'] for x in status), 2)
        self.assertIn('hisNews', page)
        self.assertIn(self.link, page)
        self.assertEqual(sum(c.args[0] == self.m for c in mock.call_args_list), 1)

    def test_both_down(self):
        items, status, page, _ = self.collect({self.a: b'bad', self.m: TimeoutError()})
        self.assertFalse(status[-1]['ok'])
        self.assertIn('hisNews', page)
        self.assertFalse(items)

    def test_filter(self):
        for media in [feed('中國五大期交所公告', self.link), feed('大盤漲跌', self.link),
                      feed('期交所調整保證金', self.link, 52),feed('期交所新措施', 'javascript:void(0)'),
                      feed('期交所新措施', self.link, -10), feed('期交所 - 經濟日報', self.link)]:
            self.assertFalse(self.collect({self.a: b'bad', self.m: media})[0])

    def test_keep_other_source(self):
        items, _, _, _ = self.collect({self.a: b'bad', self.m: self.story,
                                      b.SOURCES[-1]['url']: self.story})
        self.assertEqual([r['source'] for r in items], [b.SOURCES[-1]['name']])
