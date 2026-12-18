"""BrewSync Japan: conservative discovery of coffee event announcements."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent
PREFS = '北海道 青森 岩手 宮城 秋田 山形 福島 茨城 栃木 群馬 埼玉 千葉 東京 神奈川 新潟 富山 石川 福井 山梨 長野 岐阜 静岡 愛知 三重 滋賀 京都 大阪 兵庫 奈良 和歌山 鳥取 島根 岡山 広島 山口 徳島 香川 愛媛 高知 福岡 佐賀 長崎 熊本 大分 宮崎 鹿児島 沖縄'.split()
CITIES = dict(zip('札幌 青森市 盛岡 仙台 秋田市 山形市 福島市 水戸 宇都宮 前橋 さいたま 千葉市 東京 横浜 新潟市 富山市 金沢 福井市 甲府 長野市 岐阜市 静岡市 名古屋 津市 大津 京都市 大阪市 神戸 奈良市 和歌山市 鳥取市 松江 岡山市 広島市 山口市 徳島市 高松 松山 高知市 福岡市 佐賀市 長崎市 熊本市 大分市 宮崎市 鹿児島市 那覇'.split(), PREFS))
CITIES.update({'博多':'福岡','軽井沢':'長野','川崎':'神奈川','鎌倉':'神奈川','木更津':'千葉','柏市':'千葉','船橋':'千葉','浜松':'静岡','北九州':'福岡','函館':'北海道','旭川':'北海道','別府':'大分','倉敷':'岡山','松本市':'長野','姫路':'兵庫','盛岡市':'岩手','渋谷':'東京','新宿':'東京','浅草':'東京','有明':'東京','天神':'福岡'})
TYPES = {'フェスティバル':r'フェス|祭り|祭典|festival|フェア', 'マーケット':r'マルシェ|マーケット|market', 'ポップアップ':r'ポップアップ|popup|pop.up|期間限定', '試飲会':r'試飲|カッピング|cupping|テイスティング', 'セミナー・体験':r'セミナー|講座|ワークショップ|体験会|教室', '競技会・展示会':r'競技会|選手権|大会|チャンピオンシップ|展示会|SCAJ'}
COFFEE = re.compile(r'コーヒー|珈琲|coffee|カフェ|焙煎|バリスタ|ロースタ|SCAJ|カッピング', re.I)
EVENT = re.compile(r'イベント|開催|フェス|祭り|祭典|マルシェ|マーケット|ポップアップ|試飲|カッピング|ワークショップ|セミナー|講座|競技会|選手権|展示会|体験会|festival|market|フェア|大会|教室', re.I)
NEGATIVE = re.compile(r'開催中止|開催延期|中止のお知らせ|延期のお知らせ|中止に|延期に|開催を中止|開催を延期|開催された|開催しました|開催レポート|参加レポート|終了しました|閉幕|振り返り|開催報告|結果発表|出店しました')
# Date extraction only from headline. A publication date is NEVER an event date.
DATE = re.compile(r'(?:(?P<year>20\d{2})\s*年\s*)?(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日')
RANGE = re.compile(r'^\s*(?:[（(][^）)]{1,6}[）)])?\s*(?:[〜～~－–—-]|から)\s*(?:(?P<year>20\d{2})年\s*)?(?:(?P<month>\d{1,2})月\s*)?(?P<day>\d{1,2})日')
ISO = re.compile(r'^(20\d{2})-\d{2}-\d{2}$')

class Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.parts = []
    def handle_data(self, data): self.parts.append(data)

def plain(s):
    p = Plain(); p.feed(s or ''); return ' '.join(' '.join(p.parts).split())

def norm(s): return unicodedata.normalize('NFKC', s or '')

def safe_url(s):
    try:
        u = urlsplit(s or '')
        return bool(u.scheme in ('https','http') and u.hostname and not u.username and not u.password and not re.search(r'[\s\\\x00-\x1f]', s))
    except ValueError: return False

def identity(title, region):
    key = re.sub(r'[^\w]', '', norm(title).casefold())
    return 'news-' + hashlib.sha256((key+'|'+region).encode()).hexdigest()[:24]

def clean_title(title, source):
    title = plain(title)
    suffix = ' - '+source
    return title[:-len(suffix)].strip() if source and title.endswith(suffix) else title

def region_of(text):
    text = norm(text)
    matches = {p for p in PREFS if (p if p=='北海道' else p+('都' if p=='東京' else '府' if p in ('大阪','京都') else '県')) in text}
    matches.update(p for c,p in CITIES.items() if c in text)
    # Bare prefecture names only when attached to a geographic marker, not a brand.
    matches.update(p for p in PREFS if re.search(r'(?<![都道府県])'+p+r'(?:で開催|で開催決定|にて開催|で開幕|市|開催)', text))
    return next(iter(matches)) if len(matches)==1 else '地域未確認'

def event_dates(title, published):
    t = norm(title)
    matches = list(DATE.finditer(t))
    if not matches: return None, None, 'unknown'
    # Require event wording, reject announcement/registration/release dates and ambiguous multiple dates.
    m = matches[0]
    nearby = t[max(0,m.start()-12):m.end()+22]
    if re.search(r'締切|受付|募集|発売|公開|発表日|予約開始|申込開始|エントリー開始', nearby): return None,None,'unknown'
    r = RANGE.match(t[m.end():])
    if len(matches)>1 and (not r or len(matches)>2 or matches[1].start() >= m.end()+r.end()): return None,None,'unknown'
    if not re.search(r'開催|開幕|フェス|マルシェ|マーケット|試飲|カッピング|ワークショップ|セミナー|展示会|大会|イベント|festival',t,re.I): return None,None,'unknown'
    try:
        y = int(m['year']) if m['year'] else published.year if published else None
        if y is None: return None,None,'unknown'
        start = date(y,int(m['month']),int(m['day']))
        if not m['year'] and published and start < published-timedelta(days=7):
            if published.month >= 10 and start.month <= 3 and (date(y+1,start.month,start.day)-published).days <= 150:
                start = date(y+1,start.month,start.day)
            else: return None,None,'unknown'
        end = start
        if r:
            ey = int(r['year']) if r['year'] else start.year
            em = int(r['month']) if r['month'] else start.month
            if not r['year'] and em < start.month: ey += 1
            end = date(ey,em,int(r['day']))
            if end < start or (end-start).days>90: return None,None,'unknown'
        # A headline containing another day without a range is not enough evidence.
        if not r and re.match(r'\s*(?:[（(][^）)]{1,6}[）)])?\s*(?:[・、,と]|および|及び)\s*\d',t[m.end():]): return None,None,'unknown'
        return start.isoformat(),end.isoformat(),'reported' if m['year'] else 'inferred_year'
    except (ValueError, OverflowError): return None,None,'unknown'

def parse_feed(data, today):
    root = ET.fromstring(data)
    if root.tag != 'rss' or root.find('channel') is None: raise ValueError('Unexpected RSS format')
    result = []
    for item in root.findall('./channel/item'):
        source = plain(item.findtext('source',''))[:120]
        title = clean_title(item.findtext('title',''),source)[:350]
        link = item.findtext('link','').strip()
        if not title or not safe_url(link) or not COFFEE.search(title) or not EVENT.search(title) or NEGATIVE.search(title): continue
        try:
            pub = parsedate_to_datetime(item.findtext('pubDate',''))
            if pub.tzinfo is None: pub = pub.replace(tzinfo=timezone.utc)
            pub = pub.astimezone(JST).date()
        except (ValueError,TypeError,OverflowError): pub = None
        if not pub or pub < today-timedelta(days=120) or pub > today+timedelta(days=1): continue
        start,end,quality = event_dates(title,pub)
        if end and end < today.isoformat(): continue
        if not start and pub < today-timedelta(days=45): continue
        if start and start > (today+timedelta(days=550)).isoformat(): continue
        region = region_of(title)
        kind = next((k for k,pattern in TYPES.items() if re.search(pattern,title,re.I)),'その他')
        result.append({'id':identity(title,region),'title':title,'region':region,'type':kind,'start_date':start,'end_date':end,'date_quality':quality,'published_at':pub.isoformat(),'location':None,'organizer':None,'source':source or 'Google ニュース','url':link,'status':'candidate'})
    return result

def fetch_feed(query,today):
    url = 'https://news.google.com/rss/search?'+urlencode({'q':query+' when:120d','hl':'ja','gl':'JP','ceid':'JP:ja'})
    for attempt in range(2):
        try:
            with urlopen(Request(url,headers={'User-Agent':'BrewSync-Japan/2.0 (public news RSS reader)','Accept':'application/rss+xml, application/xml, text/xml'}),timeout=12) as response:
                data = response.read(2_000_001)
            if len(data)>2_000_000: raise ValueError('RSS too large')
            rows = parse_feed(data,today)
            time.sleep(0.8)  # avoid bursts against the public RSS service
            return rows
        except Exception:
            if attempt: raise
            time.sleep(2)

def read_json(path,default):
    if not path.exists(): return default
    return json.loads(path.read_text(encoding='utf-8'))

def atomic_json(path,value):
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,delete=False) as f:
        name=f.name; json.dump(value,f,ensure_ascii=False,indent=2); f.write('\n')
    os.replace(name,path)

def valid_date(s):
    if not isinstance(s,str) or not ISO.fullmatch(s): return False
    try: date.fromisoformat(s); return True
    except ValueError: return False

def manual_events(path,today):
    rows=read_json(path,[])
    if not isinstance(rows,list): raise ValueError('official_events.json must be an array')
    result=[]; ids=set()
    for e in rows:
        required=['id','title','region','type','start_date','end_date','location','organizer','url','verified_at']
        if not isinstance(e,dict) or any(not isinstance(e.get(k),str) or not e[k].strip() for k in required): raise ValueError('Official event: required fields missing')
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}',e['id']) or e['id'] in ids: raise ValueError('Official event: invalid or duplicate id')
        ids.add(e['id'])
        if not safe_url(e['url']) or e['region'] not in PREFS+['オンライン','全国'] or e['type'] not in list(TYPES)+['その他'] or not all(valid_date(e[k]) for k in ('start_date','end_date','verified_at')) or e['end_date']<e['start_date'] or e['verified_at']>today.isoformat(): raise ValueError('Official event: invalid value')
        if e.get('status')=='cancelled' or e['end_date']<today.isoformat(): continue
        if e.get('status') not in (None,'verified'): raise ValueError('Official event: invalid status')
        row={k:e[k] for k in required}; row.update(id='official-'+e['id'],status='verified',date_quality='verified',source=e['organizer'],published_at=None); result.append(row)
    return result

def retain(e,today):
    if not isinstance(e,dict) or e.get('status')!='candidate' or not safe_url(e.get('url')) or not valid_date(e.get('published_at')) or not isinstance(e.get('id'),str): return False
    return e['end_date']>=today.isoformat() if valid_date(e.get('end_date')) else e['published_at']>=(today-timedelta(days=45)).isoformat()

def merge(old,new,official,today,blocked=()):
    combined={e['id']:e for e in old if retain(e,today)}
    known_urls={e['url']:e['id'] for e in combined.values()}
    for e in sorted(new,key=lambda x:(x['published_at'],x['url'])):
        e=dict(e)
        if e['url'] in known_urls: e['id']=known_urls[e['url']]
        known_urls[e['url']]=e['id']
        previous=combined.get(e['id'])
        if previous is None or e['published_at']>=previous['published_at']: combined[e['id']]=e
    urls=set(); result=list(official); official_keys={(norm(e['title']).casefold(),e['region']) for e in official}
    for e in sorted(combined.values(),key=lambda x:(x['published_at'],x['id']),reverse=True):
        if e['id'] in blocked or e['url'] in blocked or e['url'] in urls or (norm(e['title']).casefold(),e['region']) in official_keys: continue
        urls.add(e['url']); result.append(e)
    return sorted(result,key=lambda e:(e.get('start_date') or '9999',e['status']!='verified',e['title']))

def run(root=ROOT,regions=None,fetcher=fetch_feed,today=None):
    now=datetime.now(JST); today=today or now.date()
    old=read_json(root/'events.json',[]); prev=read_json(root/'sync-status.json',{})
    if not isinstance(old,list) or not isinstance(prev,dict): raise ValueError('Invalid existing data; refusing to overwrite')
    official=manual_events(root/'official_events.json',today)
    blocked=read_json(root/'blocked_events.json',[])
    if not isinstance(blocked,list) or not all(isinstance(x,str) for x in blocked): raise ValueError('Invalid blocked_events.json')
    regions=PREFS if regions is None else regions
    queries=[('全国', '(コーヒー OR 珈琲) (フェス OR イベント OR マルシェ OR カッピング OR セミナー)')]+[(p,f'{p} (コーヒー OR 珈琲) (イベント OR フェス OR マルシェ OR セミナー)') for p in regions]
    def work(entry):
        label,q=entry
        try:
            rows=fetcher(q,today); return label,rows,None
        except Exception as e: return label,[],type(e).__name__
    results=[]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for label,rows,error in pool.map(work,queries):
            results.append((label,rows,error)); print(f'{label}: {error or len(rows)}',flush=True)
    success=[label for label,_,error in results if not error]; failures={label:error for label,_,error in results if error}
    events=merge(old,[e for _,rows,_ in results for e in rows],official,today,blocked)
    status='success' if not failures else 'partial' if success else 'failed'
    meta={'schema_version':2,'status':status,'attempted_at':now.isoformat(timespec='seconds'),'last_success_at':now.isoformat(timespec='seconds') if success else prev.get('last_success_at'),'last_full_success_at':now.isoformat(timespec='seconds') if not failures and len(regions)==47 else prev.get('last_full_success_at'),'queries_attempted':len(queries),'queries_succeeded':len(success),'successful_queries':success,'failed_queries':failures,'event_count':len(events),'verified_count':sum(e['status']=='verified' for e in events),'candidate_count':sum(e['status']=='candidate' for e in events)}
    atomic_json(root/'events.json',events); atomic_json(root/'sync-status.json',meta)
    return 0 if status=='success' else 1 if status=='partial' else 2

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--regions',nargs='*',choices=PREFS,help='Limit queries for local debugging; default all 47 prefectures')
    args=parser.parse_args(); raise SystemExit(run(regions=args.regions))
