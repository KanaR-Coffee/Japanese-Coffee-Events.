import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.sax.saxutils import escape
from update_events import event_dates, parse_feed, region_of, merge, run, manual_events, atomic_json, PREFS, CITIES

TODAY=date(2026,12,18)

def rss(*titles):
    return ('<rss><channel>'+''.join(f'<item><title>{escape(t)} - Test News</title><link>https://example.org/{i}</link><source>Test News</source><pubDate>Fri, 18 Dec 2026 00:00:00 GMT</pubDate></item>' for i,t in enumerate(titles))+'</channel></rss>').encode()

class Tests(unittest.TestCase):
    def test_date_ranges(self):
        self.assertEqual(event_dates('珈琲フェス 2027年1月9日〜11日開催',TODAY),('2027-01-09','2027-01-11','reported'))
        self.assertEqual(event_dates('珈琲フェス 12月30日〜1月2日開催',TODAY),('2026-12-30','2027-01-02','inferred_year'))
        self.assertEqual(event_dates('1月10日開催 コーヒーイベント',TODAY),('2027-01-10','2027-01-10','inferred_year'))
    def test_uncertain_dates(self):
        for t in ['コーヒーイベント開催決定','12月20日受付開始 コーヒーフェス','2月30日開催 珈琲フェス','12月20日、22日開催 珈琲フェス','12月20日〜12月19日開催 珈琲フェス']:
            self.assertEqual(event_dates(t,TODAY),(None,None,'unknown'),t)
    def test_feed_filters(self):
        rows=parse_feed(rss('千葉県で珈琲フェス 12月20日開催','珈琲フェス 2026年12月10日開催','コーヒー新商品発売','珈琲フェス開催中止','珈琲フェス開催レポート','珈琲マルシェ開催決定'),TODAY)
        self.assertEqual(len(rows),2); self.assertEqual(rows[0]['region'],'千葉');self.assertEqual(rows[1]['region'],'地域未確認');self.assertIsNone(rows[1]['start_date']); self.assertIsNone(rows[0]['location']);self.assertEqual(rows[0]['published_at'],'2026-12-18');self.assertEqual(rows[0]['status'],'candidate')
    def test_region(self):
        self.assertEqual(len(PREFS),47);self.assertEqual(CITIES['那覇'],'沖縄');self.assertEqual(CITIES['金沢'],'石川');self.assertEqual(region_of('名古屋の珈琲フェス'),'愛知');self.assertEqual(region_of('東京都と大阪府のコーヒーフェス'),'地域未確認')
    def test_identity_and_merge(self):
        rows=parse_feed(rss('千葉県で珈琲フェス 12月20日開催'),TODAY);self.assertEqual(len(merge(rows,rows,[],TODAY)),1);self.assertEqual(merge(rows,[],[],TODAY,[rows[0]['id']]),[]);self.assertEqual(merge(rows,[],[],date(2026,12,21)),[])
    def test_failed_fetch_retains_and_reports(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); rows=parse_feed(rss('千葉県で珈琲フェス 12月20日開催'),TODAY);atomic_json(root/'events.json',rows)
            def bad(q,t): raise TimeoutError()
            self.assertEqual(run(root,[],bad,TODAY),2);self.assertEqual(json.loads((root/'events.json').read_text()),rows);self.assertEqual(json.loads((root/'sync-status.json').read_text())['status'],'failed')
    def test_partial_and_success(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            def partial(q,t):
                if q.startswith('千葉'):raise TimeoutError()
                return parse_feed(rss('珈琲フェス開催決定'),t)
            self.assertEqual(run(root,['千葉'],partial,TODAY),1);self.assertEqual(json.loads((root/'sync-status.json').read_text())['queries_succeeded'],1)
            self.assertEqual(run(root,[],lambda q,t:[],TODAY),0)
    def test_official_validation(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'official_events.json';e=dict(id='sample',title='TEST',region='千葉',type='試飲会',start_date='2027-01-10',end_date='2027-01-10',location='TEST',organizer='TEST',url='https://example.org/',verified_at='2026-12-18');atomic_json(p,[e]);self.assertEqual(manual_events(p,TODAY)[0]['status'],'verified');e['url']='javascript:alert(1)';atomic_json(p,[e]);self.assertRaises(ValueError,manual_events,p,TODAY)
    def test_bad_feed(self):
        self.assertRaises(ValueError,parse_feed,b'<html/>',TODAY)

if __name__=='__main__': unittest.main()
