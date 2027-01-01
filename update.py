#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a Taiwan stock + ETF market snapshot from official TWSE daily data."""
from __future__ import annotations
import csv, html, io, json, os, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parent; DOCS=ROOT/'docs'; DATA_DIR=DOCS/'data'; LATEST_PATH=DATA_DIR/'latest.json'
BASE='https://openapi.twse.com.tw/v1'
ENDPOINTS={'index':f'{BASE}/exchangeReport/MI_INDEX','stocks':f'{BASE}/exchangeReport/STOCK_DAY_ALL','margin':f'{BASE}/exchangeReport/MI_MARGN','news':f'{BASE}/news/newsList','funds':f'{BASE}/opendata/t187ap47_L','companies':f'{BASE}/opendata/t187ap03_L','exdiv':f'{BASE}/exchangeReport/TWT48U_ALL'}
WATCHLIST=['0050','2330','2317','2454','2308','2382']; TAIPEI=timezone(timedelta(hours=8))

def cache_busted_url(url):
    """Avoid stale CDN/proxy responses from the public OpenAPI endpoint."""
    parts=urlsplit(url); query=dict(parse_qsl(parts.query,keep_blank_values=True)); query['_cb']=str(time.time_ns());
    return urlunsplit((parts.scheme,parts.netloc,parts.path,urlencode(query),parts.fragment))

def get_json(url, attempts=3, timeout=30):
    last=None
    for i in range(attempts):
        try:
            live_url=cache_busted_url(url)
            req=Request(live_url,headers={
                'User-Agent':'taiwan-market-dashboard/1.1',
                'Cache-Control':'no-cache, no-store, max-age=0',
                'Pragma':'no-cache',
            })
            with urlopen(req,timeout=timeout) as r:return json.loads(r.read().decode('utf-8-sig'))
        except (HTTPError,URLError,TimeoutError,json.JSONDecodeError) as e:
            last=e
            if i+1<attempts:time.sleep(2**i)
    raise RuntimeError(f'API failed: {url}: {last}')

def get_text(url, attempts=3, timeout=30):
    """Fetch the official RWD download, which currently returns CSV."""
    last=None
    for i in range(attempts):
        try:
            req=Request(cache_busted_url(url),headers={
                'User-Agent':'taiwan-market-dashboard/1.1',
                'Cache-Control':'no-cache, no-store, max-age=0',
                'Pragma':'no-cache',
            })
            with urlopen(req,timeout=timeout) as r:
                body=r.read()
                try:return body.decode('utf-8-sig')
                except UnicodeDecodeError:return body.decode('cp950')
        except (HTTPError,URLError,TimeoutError,UnicodeDecodeError) as e:
            last=e
            if i+1<attempts:time.sleep(2**i)
    raise RuntimeError(f'API failed: {url}: {last}')

def records(payload):
    if isinstance(payload,list):return [x for x in payload if isinstance(x,dict)]
    if not isinstance(payload,dict):return []
    data,fields=payload.get('data'),payload.get('fields')
    if isinstance(data,list) and isinstance(fields,list):return [dict(zip(fields,row)) for row in data if isinstance(row,list)]
    if isinstance(data,list):return [x for x in data if isinstance(x,dict)]
    return []

def num(v):
    if v is None:return None
    s=str(v).strip().replace(',','')
    if s in {'','--','-','X','除權息','不比價'}:return None
    try:return float(s)
    except ValueError:return None

def first_num(d,*keys):
    for k in keys:
        if k in d:
            n=num(d[k])
            if n is not None:return n
    return None

def first_text(d,*keys):
    for k in keys:
        if k in d and str(d[k]).strip():return html.unescape(str(d[k]).strip())
    return ''

def roc_to_iso(v):
    s=re.sub(r'\D','',str(v or ''))
    if len(s)!=7:return None
    try:return f'{int(s[:3])+1911:04d}-{int(s[3:5]):02d}-{int(s[5:]):02d}'
    except ValueError:return None

def parse_index(payload):
    target=next((r for r in records(payload) if str(r.get('指數',''))=='發行量加權股價指數'),None)
    if not target:raise RuntimeError('TWSE MI_INDEX missing TAIEX')
    date=roc_to_iso(target.get('日期') or target.get('Date')); close=first_num(target,'收盤指數'); change=first_num(target,'漲跌點數'); pct=first_num(target,'漲跌百分比')
    if not date or close is None:raise RuntimeError('TWSE MI_INDEX has no usable date/index')
    return {'date':date,'close':close,'change':change,'pct':pct}

def parse_stocks(payload):
    out=[]
    for r in records(payload):
        code=first_text(r,'證券代號','Code'); name=first_text(r,'證券名稱','Name'); close=first_num(r,'收盤價','Close'); change=first_num(r,'漲跌價差','漲跌價','漲跌','Change'); volume=first_num(r,'成交股數','成交量','Volume'); value=first_num(r,'成交金額','Turnover','Value'); high=first_num(r,'最高價','High'); low=first_num(r,'最低價','Low')
        if not code or not name or close is None or change is None:continue
        prev=close-change; pct=change/prev*100 if prev else 0
        out.append({'code':code,'name':name,'close':close,'change':change,'pct':pct,'volume':volume or 0,'value':value or 0,'high':high,'low':low})
    return out

def load_daily_stocks(trade_date):
    """Use TWSE's current official after-trading download for the full market.

    The OpenAPI STOCK_DAY_ALL endpoint has intermittently returned an empty
    response, whereas this RWD endpoint is the published daily closing file.
    """
    date=trade_date.replace('-','')
    url=f'https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?date={date}&response=csv'
    text=get_text(url,attempts=4)
    rows=list(csv.DictReader(io.StringIO(text)))
    reported_dates={roc_to_iso(first_text(r,'日期','Date')) for r in rows if first_text(r,'日期','Date')}
    if reported_dates and reported_dates!={trade_date}:raise RuntimeError(f'RWD stock date mismatch: expected {trade_date}, got {sorted(reported_dates)}')
    out=[]
    for r in rows:
        code=first_text(r,'證券代號','Code'); name=first_text(r,'證券名稱','Name')
        close=first_num(r,'收盤價','Close'); change=first_num(r,'漲跌價差','漲跌價','漲跌','Change')
        volume=first_num(r,'成交股數','成交量','Volume'); value=first_num(r,'成交金額','Turnover','Value'); high=first_num(r,'最高價','High'); low=first_num(r,'最低價','Low')
        if not code or not name or close is None or change is None:continue
        prev=close-change; pct=change/prev*100 if prev else 0
        out.append({'code':code,'name':name,'close':close,'change':change,'pct':pct,'volume':volume or 0,'value':value or 0,'high':high,'low':low})
    if len(out)<100:raise RuntimeError(f'RWD stock data incomplete: {len(out)}')
    return out

def load_daily_indices(trade_date):
    """Read the official daily index file, avoiding delayed OpenAPI index data."""
    date=trade_date.replace('-','')
    url=f'https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={date}&type=IND&response=csv'
    rows=list(csv.reader(io.StringIO(get_text(url,attempts=4))))
    reported_date=roc_to_iso(rows[0][0]) if rows and rows[0] else None
    if reported_date and reported_date!=trade_date:raise RuntimeError(f'RWD index date mismatch: expected {trade_date}, got {reported_date}')
    target=next((r for r in rows if r and r[0].strip()=='發行量加權股價指數'),None)
    if not target or len(target)<5:raise RuntimeError('RWD index data has no usable TAIEX row')
    close=num(target[1]); change=num(target[3]); pct=num(target[4])
    if close is None or change is None or pct is None:raise RuntimeError('RWD index data has incomplete TAIEX values')
    if target[2].strip()=='-':change=-abs(change)
    sectors=[]
    for r in rows:
        if len(r)>=5 and '類指數' in r[0]:
            sector_pct=num(r[4]); sector_close=num(r[1])
            if sector_pct is not None and sector_close is not None:sectors.append({'name':r[0].strip(),'pct':sector_pct,'close':sector_close})
    return {'date':trade_date,'close':close,'change':change,'pct':pct},sectors

def parse_etf_master(payload):
    """Identify listed ETFs from TWSE's official fund master data.
    The endpoint's field names can evolve, so classification is deliberately flexible.
    """
    out=[]
    for r in records(payload):
        code=first_text(r,'證券代號','基金代號','代號','Code'); name=first_text(r,'基金名稱','基金簡稱','證券名稱','名稱','中文名稱','Name')
        blob=json.dumps(r,ensure_ascii=False).upper()
        is_etf=('ETF' in blob or '槓反ETF' in blob or '指數股票型' in blob)
        if not is_etf or not code:continue
        out.append({'code':code,'name':name or code,'master':r})
    return list({x['code']:x for x in out}.values())

def build_etfs(master_payload, stocks):
    by_code={s['code']:s for s in stocks}; master=parse_etf_master(master_payload); out=[]
    for e in master:
        s=by_code.get(e['code'])
        if not s:continue
        m=e['master']; text=json.dumps(m,ensure_ascii=False)
        name=e['name'] or s['name']
        positive2=(s['code'].endswith('L') and not any(x in (name+text) for x in ['反1','反向1','反向','反1倍'])) or bool(re.search(r'正\s*2|正向\s*2|兩倍|2倍槓桿|槓桿',name+text))
        inverse=('反1' in name or '反向' in name or s['code'].endswith('R'))
        item={**s,'name':name,'is_positive2':bool(positive2 and not inverse),'is_inverse':inverse}
        out.append(item)
    return out

def load_daily_margin(trade_date):
    """Read the official market-wide margin/short-selling balance table.

    MI_MARGN is NOT a per-stock table: it's a 3-row aggregate for the whole
    market (融資/融券/融資金額), each row sharing the same 6 generic columns
    (項目/買進/賣出/現金(券)償還/前日餘額/今日餘額). The previous parser
    looked for a field literally named "融資餘額"/"融券餘額", which never
    exists, so it silently returned {} on every single run.
    """
    date=trade_date.replace('-','')
    url=f'https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={date}&response=csv'
    try:text=get_text(url,attempts=3)
    except Exception:return {}
    # The download has a title line ("115年..信用交易統計") before the real
    # header row, so a plain csv.DictReader misreads the title as the header
    # and every row comes back empty. Find the row that starts with "項目"
    # (the real header) the same way load_daily_indices locates TAIEX.
    rows=list(csv.reader(io.StringIO(text)))
    header_idx=next((i for i,r in enumerate(rows) if r and r[0].strip()=='項目'),None)
    if header_idx is None:return {}
    header=[c.strip() for c in rows[header_idx]]
    labels={'融資(交易單位)':'financing_lots','融券(交易單位)':'short_lots','融資金額(仟元)':'financing_amount_thousand'}
    out={}
    for r in rows[header_idx+1:]:
        if not r or not r[0].strip():continue
        key=labels.get(r[0].strip())
        if not key:continue
        d=dict(zip(header,r))
        prev=first_num(d,'前日餘額'); today_bal=first_num(d,'今日餘額')
        change=(today_bal-prev) if (prev is not None and today_bal is not None) else None
        change_pct=(change/prev*100) if (change is not None and prev) else None
        out[key]={'buy':first_num(d,'買進'),'sell':first_num(d,'賣出'),'redeem':first_num(d,'現金(券)償還'),'prev_balance':prev,'today_balance':today_bal,'change':change,'change_pct':change_pct}
    return out

def load_institutional_rows(trade_date):
    """Read TWSE's 三大法人買賣超日報 (T86) for one trading day.

    Verified against the live official endpoint: stat/date/title/hints/
    fields/data, hints='單位：股', one row per security. Foreign net is
    外陸資 (excluding foreign dealers) plus 外資自營商; the dealer column
    自營商買賣超股數 is already the proprietary+hedging total, so the
    sub-columns must not be added again. Returns {} when that day's report
    is not published yet, so later scheduled runs can backfill it.
    """
    date=trade_date.replace('-','')
    url=f'https://www.twse.com.tw/rwd/zh/fund/T86?date={date}&selectType=ALLBUT0999&response=json'
    payload=get_json(url,attempts=3)
    if not isinstance(payload,dict) or payload.get('stat')!='OK' or str(payload.get('date'))!=date:return {}
    rows=[]
    for r in records(payload):
        code=first_text(r,'證券代號'); name=first_text(r,'證券名稱')
        foreign=first_num(r,'外陸資買賣超股數(不含外資自營商)'); foreign_dealer=first_num(r,'外資自營商買賣超股數')
        trust=first_num(r,'投信買賣超股數'); dealer=first_num(r,'自營商買賣超股數')
        if not code or not name or None in (foreign,foreign_dealer,trust,dealer):continue
        rows.append({'code':code,'name':name,'foreign':foreign+foreign_dealer,'trust':trust,'dealer':dealer})
    return rows if len(rows)>=100 else []

def load_daily_institutional(trade_date,rows=None):
    if rows is None:
        try:rows=load_institutional_rows(trade_date)
        except Exception:return {}
    if not rows:return {}
    def rank(key):
        item=lambda s:{'code':s['code'],'name':s['name'],'net_shares':int(s[key]),'net_lots':round(s[key]/1000,1)}
        return {'buy':[item(s) for s in sorted(rows,key=lambda s:s[key],reverse=True)[:10] if s[key]>0],
                'sell':[item(s) for s in sorted(rows,key=lambda s:s[key])[:10] if s[key]<0]}
    return {'date':trade_date,'unit':'張','foreign':rank('foreign'),'trust':rank('trust'),'dealer':rank('dealer')}

INST_HISTORY_PATH=DATA_DIR/'institutional_history.json'
def build_institutional_streaks(trade_date,rows=None):
    """Consecutive buy/sell streaks per institutional category.

    Maintains docs/data/institutional_history.json {date:{code:[name,
    foreign,trust,dealer]}} in shares, from official TWSE T86. First run
    backfills up to ~25 trading days; holidays fail and are skipped.
    A streak counts consecutive trading days (newest first) with net>0
    (buy) or net<0 (sell); zero or missing breaks it. Not advice.
    """
    try:hist=json.loads(INST_HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:hist={}
    def store(date,rs):
        if rs:hist[date]={r['code']:[r['name'],int(r['foreign']),int(r['trust']),int(r['dealer'])] for r in rs}
    if rows is None:
        try:rows=load_institutional_rows(trade_date)
        except Exception:rows=[]
    store(trade_date,rows)
    if len(hist)<15:
        from datetime import date as _date
        d=_date.fromisoformat(trade_date)
        for back in range(1,50):
            if len(hist)>=25:break
            day=d-timedelta(days=back)
            if day.weekday()>=5 or day.isoformat() in hist:continue
            try:store(day.isoformat(),load_institutional_rows(day.isoformat()))
            except Exception:continue
    hist=dict(sorted(hist.items())[-60:])
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    INST_HISTORY_PATH.write_text(json.dumps(hist,ensure_ascii=False),encoding='utf-8')
    dates=sorted(hist,reverse=True)
    if not dates or dates[0]!=trade_date:return {}
    out={'date':trade_date,'days':len(dates),'unit':'張'}
    for idx,key in ((1,'foreign'),(2,'trust'),(3,'dealer')):
        buy=[];sell=[]
        for code,latest in hist[trade_date].items():
            for sign,bucket in ((1,buy),(-1,sell)):
                streak=0;total=0
                for dt in dates:
                    rec=hist[dt].get(code)
                    if not rec or rec[idx]*sign<=0:break
                    streak+=1;total+=rec[idx]
                if streak>=2:
                    bucket.append({'code':code,'name':latest[0],'streak':streak,'net_lots':round(total/1000,1)})
        out[key]={'buy':sorted(buy,key=lambda s:(s['streak'],s['net_lots']),reverse=True)[:10],
                  'sell':sorted(sell,key=lambda s:(s['streak'],-s['net_lots']),reverse=True)[:10]}
    return out


STOCK_HISTORY_PATH=DATA_DIR/'stock_history.json'
def build_stock_history(stocks,trade_date):
    """Accumulate official daily closes per code (STOCK_DAY_ALL by date).

    Backfills to ~65 sessions on first runs (official TWSE daily files),
    keeps 90. Returns {'dates':[...],'closes':{code:[close|None,...]}}.
    """
    try:hist=json.loads(STOCK_HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:hist={}
    hist[trade_date]={s['code']:s['close'] for s in stocks}
    if len(hist)<65:
        from datetime import date as _date
        d=_date.fromisoformat(trade_date);fetched=0
        for back in range(1,140):
            if len(hist)>=65 or fetched>=70:break
            day=d-timedelta(days=back)
            if day.weekday()>=5 or day.isoformat() in hist:continue
            try:
                rows=load_daily_stocks(day.isoformat());fetched+=1
                hist[day.isoformat()]={s['code']:s['close'] for s in rows}
            except Exception:continue
    hist=dict(sorted(hist.items())[-90:])
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    STOCK_HISTORY_PATH.write_text(json.dumps(hist,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    dates=sorted(hist)
    closes={code:[hist[dt].get(code) for dt in dates] for code in hist[dates[-1]]}
    return {'dates':dates,'closes':closes}

def detect_pattern(values,dates):
    """W-bottom / M-top on the last 60 closes. Published rules:
    two lows/highs within 2%, 8-45 sessions apart, second point within
    the last 18 sessions, neckline rebound/pullback at least 4%.
    Status: forming, or neckline broken (confirmed). Probability
    signal only, false breakouts happen; not investment advice.
    """
    pts=[(d,v) for d,v in zip(dates,values) if v]
    if len(pts)<35:return None
    pts=pts[-60:];ds=[p[0] for p in pts];vs=[p[1] for p in pts];n=len(vs)
    def extrema(kind):
        out=[]
        for i in range(2,n-2):
            w=vs[i-2:i+3]
            if kind=='low' and vs[i]==min(w):out.append(i)
            if kind=='high' and vs[i]==max(w):out.append(i)
        ded=[]
        for i in out:
            if ded and i-ded[-1]<=2:
                if (kind=='low' and vs[i]<vs[ded[-1]]) or (kind=='high' and vs[i]>vs[ded[-1]]):ded[-1]=i
            else:ded.append(i)
        return ded
    best=None
    for kind in ('W','M'):
        ex=extrema('low' if kind=='W' else 'high')
        for ai in range(len(ex)):
            for bi in range(ai+1,len(ex)):
                a,b=ex[ai],ex[bi]
                if not (8<=b-a<=45) or b<n-18:continue
                va,vb=vs[a],vs[b];avg=(va+vb)/2
                if avg<=0 or abs(va-vb)/avg>0.02:continue
                seg=vs[a:b+1]
                if kind=='W':
                    neck=max(seg)
                    if neck<avg*1.04 or vs[-1]<min(va,vb)*0.99:continue
                    confirmed=any(v>neck for v in vs[b+1:]) and vs[-1]>=neck*0.99
                    if not confirmed and vs[-1]<vb*1.01:continue
                    status='已突破頸線' if confirmed else '形成中'
                else:
                    neck=min(seg)
                    if neck>avg*0.96 or vs[-1]>max(va,vb)*1.01:continue
                    confirmed=any(v<neck for v in vs[b+1:]) and vs[-1]<=neck*1.01
                    if not confirmed and vs[-1]>vb*0.99:continue
                    status='已跌破頸線' if confirmed else '形成中'
                score=b-abs(va-vb)/avg*100+(5 if confirmed else 0)
                cand={'type':'W底' if kind=='W' else 'M頭','status':status,
                      'neckline':round(neck,2),'points':[ds[a],ds[b]]}
                if best is None or score>best[0]:best=(score,cand)
    return best[1] if best else None

def industry_pattern(group,hist):
    """Pattern on an equal-weight index chained from member daily returns."""
    if not hist or len(hist['dates'])<35:return None
    dates=hist['dates'];level=[100.0]
    for i in range(1,len(dates)):
        rets=[]
        for s in group:
            cs=hist['closes'].get(s['code'])
            if cs and cs[i] and cs[i-1]:rets.append(cs[i]/cs[i-1]-1)
        level.append(level[-1]*(1+(sum(rets)/len(rets) if rets else 0)))
    return detect_pattern(level,dates)

def build_quotes(stocks,rows,hist=None):
    """Compact per-code quote + institutional lots for the watchlist UI."""
    inst={r['code']:r for r in (rows or [])}
    quotes={}
    for s in stocks:
        r=inst.get(s['code'])
        quotes[s['code']]=[s['name'],s['close'],round(s['pct'],2),
            round(r['foreign']/1000,1) if r else None,
            round(r['trust']/1000,1) if r else None,
            round(r['dealer']/1000,1) if r else None,
            detect_pattern(hist['closes'].get(s['code'],[]),hist['dates']) if hist else None]
    return quotes

INDUSTRY_PATH=DATA_DIR/'industry.json'
INDUSTRY_NAMES={'01':'水泥工業','02':'食品工業','03':'塑膠工業','04':'紡織纖維','05':'電機機械','06':'電器電纜','08':'玻璃陶瓷','09':'造紙工業','10':'鋼鐵工業','11':'橡膠工業','12':'汽車工業','14':'建材營造','15':'航運業','16':'觀光餐旅','17':'金融保險','18':'貿易百貨','19':'綜合','20':'其他','21':'化學工業','22':'生技醫療業','23':'油電燃氣業','24':'半導體業','25':'電腦及週邊設備業','26':'光電業','27':'通信網路業','28':'電子零組件業','29':'電子通路業','30':'資訊服務業','31':'其他電子業','32':'文化創意業','33':'農業科技業','34':'電子商務','35':'綠能環保','36':'數位雲端','37':'運動休閒','38':'居家生活','80':'管理股票'}

def load_industry_map():
    """code -> 產業別 name from TWSE listed-company master (t187ap03_L); falls back to last good copy."""
    try:
        out={}
        for r in records(get_json(ENDPOINTS['companies'],attempts=3)):
            code=first_text(r,'公司代號'); raw=first_text(r,'產業別')
            if code and raw:out[code]=INDUSTRY_NAMES.get(raw.zfill(2),raw)
        if len(out)<500:raise RuntimeError(f'industry map too small: {len(out)}')
        DATA_DIR.mkdir(parents=True,exist_ok=True); INDUSTRY_PATH.write_text(json.dumps(out,ensure_ascii=False),encoding='utf-8')
        return out
    except Exception as e:
        print(f'Industry map unavailable: {e}')
        try:return json.loads(INDUSTRY_PATH.read_text(encoding='utf-8'))
        except Exception:return {}

PRED_PATH=DATA_DIR/'predictions.json'

def build_industry_rank(stocks,hist=None):
    """Rank TWSE industries by a transparent 0-100 strength score.

    Score = 45% average constituent pct (capped at +/-5% -> 0..100)
          + 35% breadth (up / (up+down) * 100)
          + 20% turnover share (log-scaled vs the largest industry).
    Uses only that day's official closing file plus the industry map, so
    it needs no extra data source. Leaders are the industry's top gainers.
    """
    import math
    groups={}
    for s in stocks:
        ind=s.get('industry')
        if not ind or ind=='管理股票' or s['close']<=0:continue
        groups.setdefault(ind,[]).append(s)
    total_value=sum(s['value'] for g in groups.values() for s in g) or 1
    max_share=max((sum(s['value'] for s in g)/total_value for g in groups.values()),default=0) or 1
    rows=[]
    for name,g in groups.items():
        if len(g)<3:continue
        avg=sum(s['pct'] for s in g)/len(g)
        up=sum(s['change']>0 for s in g); down=sum(s['change']<0 for s in g)
        breadth=up/(up+down)*100 if up+down else 50
        share=sum(s['value'] for s in g)/total_value
        turnover_score=math.log1p(share*100)/math.log1p(max_share*100)*100 if max_share>0 else 0
        pct_score=(max(-5,min(5,avg))+5)/10*100
        score=round(.45*pct_score+.35*breadth+.20*turnover_score,1)
        leaders=[{'code':s['code'],'name':s['name'],'pct':round(s['pct'],2),'close':s['close']} for s in sorted(g,key=lambda s:s['pct'],reverse=True)[:3]]
        members=[[s['code'],s['name'],round(s['pct'],2)] for s in sorted(g,key=lambda s:s['pct'],reverse=True)]
        rows.append({'name':name,'score':score,'avg_pct':round(avg,2),'breadth':round(breadth,1),'up':up,'down':down,'count':len(g),'turnover_share':round(share*100,2),'leaders':leaders,'members':members,'pattern':industry_pattern(g,hist)})
    rows.sort(key=lambda r:r['score'],reverse=True)
    for i,r in enumerate(rows,1):r['rank']=i
    all_rows=sorted(({'name':r['name'],'rank':r['rank'],'score':r['score'],'avg_pct':r['avg_pct'],'turnover_share':r['turnover_share'],'count':r['count'],'up':r['up'],'down':r['down']} for r in rows),key=lambda r:r['turnover_share'],reverse=True)
    return {'formula':'分數＝45% 平均漲跌（±5% 封頂）＋35% 上漲家數比＋20% 成交值占比（對數縮放）','top':rows[:10],'bottom':rows[-5:][::-1],'all':all_rows,'total_industries':len(rows),'pattern_days':len(hist['dates']) if hist else 0}


# 題材概念股清單:人工整理、僅供參考,非證交所官方分類;同一檔可屬多個題材。
# 價格與漲跌一律用官方收盤資料計算:上市股用證交所,上櫃成分股(遊戲題材)
# 用櫃買中心 OpenAPI 每日收盤行情。agentic AI含企業軟體/AI應用導入；EDA/IP設計含矽智財與ASIC設計服務(台灣無純EDA工具大廠)。
THEMES={
 'AI伺服器':['2317','2382','3231','6669','2376','2356','2324','4938','2345','3706'],
 '輝達概念':['2330','2317','2382','3231','6669','2308','3017','3037','3711','2449'],
 '散熱':['3017','6230','3653','2421','8996','2308'],
 'CoWoS先進封裝':['3711','6239','8150','2449','3037','2330'],
 '光通訊':['3450','6426','4977','6442','2455','6285','3596','2345'],
 'AI眼鏡':['3019','3406','3008','4915','3504','2399','6205'],
 '機器人':['2359','2395','2049','4583','6215','2464','1597','8374','1504','6166'],
 '低軌衛星':['6285','3596','4906','3704','8033','5222','2345'],
 '無人機':['8033','2634','8222','2645','6753','2630'],
 '記憶體DRAM':['2408','2344','2337','3006','6531','2342','6770'],
 'NAND/SSD':['4967','2451','8271','2337','2344','3006'],
 '被動元件':['2327','2492','3026','2472','2428','3090','2375'],
 '矽晶圓':['3532','3016','2303','6770','2342'],
 '重電':['1513','1519','1503','1611','1514','2371','1504','1605'],
 '軍工':['2634','8033','2645','5222','8222','6753','2630'],
 '電動車':['2308','2317','1536','3665','1319','1522','2201','2204','2206'],
 '綠能儲能':['2308','1504','1513','6443','3576','6477','1611'],
 '資安/量子':['6214','6183','2480','3029','2412','4904','3045','3704'],
 '觀光餐飲':['2707','2727','2731','5706','2723','2701','2705','9943'],
 '生技':['6446','1795','1762','1789','4746','6550'],
 '網通晶片':['2379','2454','2345','6285','3596','5388','4906','3704'],
 '遊戲':['3293','5478','6180','3546','3083','4994','3086','4946'],
 'agentic AI':['6214','6752','6689','6811','6925','6614','5203','2453'],
 'EDA/IP設計':['6533','6643','3529','3035','3443','3661'],
}

TPEX_QUOTES_URL='https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes'

def load_tpex_theme_stocks(trade_date,known_codes):
    """OTC closes for theme constituents missing from the listed universe.

    TPEx OpenAPI returns only the latest trading day; rows whose Date does
    not match trade_date are dropped so stale OTC data never mixes in.
    Fails soft to [] (theme then shows fewer/no members, never fabricated).
    """
    want={c for codes in THEMES.values() for c in codes}-set(known_codes)
    if not want:return []
    try:rows=records(get_json(TPEX_QUOTES_URL,attempts=3))
    except Exception as e:print(f'TPEx theme quotes unavailable: {e}');return []
    out=[]
    for r in rows:
        code=str(r.get('SecuritiesCompanyCode') or '').strip()
        if code not in want:continue
        if roc_to_iso(r.get('Date'))!=trade_date:continue
        close=num(r.get('Close'));change=num(r.get('Change'))
        if close is None or close<=0 or change is None:continue
        prev=close-change
        pct=change/prev*100 if prev>0 else 0
        out.append({'code':code,'name':str(r.get('CompanyName') or code).strip(),
                    'close':close,'pct':pct,'value':num(r.get('TransactionAmount')) or 0})
    return out

def build_theme_rank(stocks,extra=None):
    """Rank manually-curated concept themes by the industry-rank formula.

    Theme membership is hand-curated (not an official TWSE classification);
    prices/changes are official closes. Limit-up counted at pct>=9.5
    (tick-size rounding). Score = 45% avg pct + 35% breadth + 20%
    turnover share (log-scaled vs the largest theme).
    """
    import math
    by_code={s['code']:s for s in list(stocks)+list(extra or []) if s.get('close',0)>0}
    total_value=sum(s.get('value',0) for s in by_code.values()) or 1
    groups={}
    for name,codes in THEMES.items():
        g=[by_code[c] for c in codes if c in by_code]
        if len(g)>=3:groups[name]=g
    if not groups:return {}
    max_share=max((sum(s.get('value',0) for s in g)/total_value for g in groups.values()),default=0) or 1
    rows=[]
    for name,g in groups.items():
        avg=sum(s['pct'] for s in g)/len(g)
        up=sum(s['pct']>0 for s in g);down=sum(s['pct']<0 for s in g)
        breadth=up/(up+down)*100 if up+down else 50
        share=sum(s.get('value',0) for s in g)/total_value
        turnover_score=math.log1p(share*100)/math.log1p(max_share*100)*100 if max_share>0 else 0
        pct_score=(max(-5,min(5,avg))+5)/10*100
        score=round(.45*pct_score+.35*breadth+.20*turnover_score,1)
        limit_up=sum(1 for s in g if s['pct']>=9.5)
        leaders=[{'code':s['code'],'name':s['name'],'pct':round(s['pct'],2)} for s in sorted(g,key=lambda s:s['pct'],reverse=True)[:3]]
        members=[[s['code'],s['name'],round(s['pct'],2),1 if s['pct']>=9.5 else 0] for s in sorted(g,key=lambda s:s['pct'],reverse=True)]
        rows.append({'name':name,'score':score,'avg_pct':round(avg,2),'breadth':round(breadth,1),'up':up,'down':down,'count':len(g),'limit_up':limit_up,'turnover_share':round(share*100,2),'leaders':leaders,'members':members})
    rows.sort(key=lambda r:r['score'],reverse=True)
    for i,r in enumerate(rows,1):r['rank']=i
    return {'formula':'分數＝45% 平均漲跌（±5% 封頂）＋35% 上漲家數比＋20% 成交值占比（對數縮放），與產業強勢榜同公式','note':'題材分類為人工整理、僅供參考，非證交所官方分類；同一檔可屬多個題材。網通晶片含晶片與網通設備供應鏈；遊戲成分股多為上櫃，價格用櫃買中心官方收盤，其餘用證交所官方收盤。漲停以漲幅≥9.5% 計。','themes':rows,'total_themes':len(rows)}


def build_key_levels(index,trade_date):
    """TAIEX key levels from official daily index pct chain (sector_history).

    Closes are reconstructed backward from today's official close using
    each day's official index pct, so MAs match official closes up to
    pct rounding. Scenarios are mechanical level descriptions, not advice.
    """
    try:hist=json.loads(SECTOR_HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:hist={}
    hist[trade_date]={'index_pct':index['pct']}
    dates=sorted(d for d in hist if d<=trade_date)[-40:]
    if len(dates)<20:return {'waiting_days':len(dates)}
    closes=[0.0]*len(dates);closes[-1]=index['close']
    for i in range(len(dates)-1,0,-1):
        closes[i-1]=closes[i]/(1+hist[dates[i]]['index_pct']/100)
    ma=lambda k:sum(closes[-k:])/k
    c=closes[-1];m5,m10,m20=ma(5),ma(10),ma(20)
    prev_high=max(closes[-21:-1]);prev_low=min(closes[-21:-1])
    return {'date':trade_date,'close':round(c,2),'ma5':round(m5,2),'ma10':round(m10,2),'ma20':round(m20,2),
            'vs_ma20_pct':round((c/m20-1)*100,2),'prev_high20':round(prev_high,2),'prev_low20':round(prev_low,2),
            'days':len(dates),
            'formula':'均線＝近5/10/20個交易日加權指數收盤平均（收盤由官方每日漲跌幅回推，與官方收盤僅有四捨五入差）；前高/前低＝近20個交易日最高/最低收盤',
            'scenarios':[
              {'name':'轉強','cond':f'收盤突破前高 {prev_high:,.0f}','note':'短線趨勢延續，留意量能是否跟上'},
              {'name':'震盪','cond':f'在月線 {m20:,.0f} 與前高 {prev_high:,.0f} 之間','note':'區間整理，方向未定'},
              {'name':'轉弱','cond':f'收盤跌破月線 {m20:,.0f}','note':'中期趨勢轉弱，留意前低 '+f'{prev_low:,.0f}'+' 支撐'}]}

# 集團清單:人工整理、僅供參考,非官方分類;成分股為上市股。
GROUPS={
 '台積電集團':['2330','6789'],
 '鴻海集團':['2317','2354','6414','2392','2328','6269'],
 '聯發科集團':['2454','4968','6756'],
 '台塑集團':['1301','1303','1326','6505','2408','8046','3532'],
 '金控集團':['2882','2881','2891','2886','2884','2885','2880','2892'],
 '富邦集團':['2881','8454'],
 '長榮集團':['2603','2618','2607','2608'],
 '統一集團':['1216','2912','1232'],
 '宏碁集團':['2353','2352','2429'],
 '明基友達集團':['2352','2409','8215','6209','6116'],
 '華碩集團':['2357','4938'],
 '廣達集團':['2382','6128','6278'],
 '遠東集團':['1402','2903','1710','1102'],
 '中鋼集團':['2002','2027','2030','2006','2014','2023'],
 '潤泰集團':['2915','9945'],
}

def build_group_rank(stocks=None,hist=None):
    """Group strength: share of members closing above MA5/10/20 (all three),
    plus average 1-day and 5-day change. Closes from stock_history
    (official daily closes); needs >=20 sessions, else waiting state.
    """
    if hist is None:
        try:
            raw=json.loads(STOCK_HISTORY_PATH.read_text(encoding='utf-8'))
            dates=sorted(raw);hist={'dates':dates,'closes':{code:[raw[dt].get(code) for dt in dates] for code in raw[dates[-1]]}}
        except Exception:hist=None
    if not hist or len(hist.get('dates',[]))<20:
        return {'waiting_days':len(hist['dates']) if hist else 0}
    names={s['code']:s['name'] for s in (stocks or [])}
    pcts={s['code']:s['pct'] for s in (stocks or [])}
    rows=[]
    for name,codes in GROUPS.items():
        mem=[]
        for code in codes:
            series=[v for v in hist['closes'].get(code,[]) if v]
            if len(series)<20:continue
            ma=lambda k:sum(series[-k:])/k
            c=series[-1]
            mem.append({'code':code,'name':names.get(code,code),'close':c,
                        'pct':round(pcts.get(code,(c/series[-2]-1)*100),2),
                        'pct5':round((c/series[-6]-1)*100,2) if len(series)>=6 else None,
                        'above5':c>ma(5),'above10':c>ma(10),'above20':c>ma(20)})
        if len(mem)<2:continue
        rate=sum(1 for m in mem if m['above5'] and m['above10'] and m['above20'])/len(mem)*100
        rows.append({'name':name,'count':len(mem),'triple_rate':round(rate,1),
                     'above5':sum(m['above5'] for m in mem),'above10':sum(m['above10'] for m in mem),'above20':sum(m['above20'] for m in mem),
                     'avg_pct':round(sum(m['pct'] for m in mem)/len(mem),2),
                     'avg_pct5':round(sum(m['pct5'] for m in mem if m['pct5'] is not None)/max(1,sum(1 for m in mem if m['pct5'] is not None)),2),
                     'members':sorted(mem,key=lambda m:m['pct'],reverse=True)})
    rows.sort(key=lambda r:(r['triple_rate'],r['avg_pct5']),reverse=True)
    for i,r in enumerate(rows,1):r['rank']=i
    return {'date':hist['dates'][-1],'days':len(hist['dates']),
            'formula':'三線達標率＝同時站上5/10/20日均價的成分股家數占比；五日均幅＝成分股近5個交易日漲跌平均',
            'note':'集團分類為人工整理、僅供參考，非官方分類。收盤價為證交所官方資料。',
            'groups':rows}

def build_inst_switch(trade_date):
    """5-session institutional rotation from institutional_history (T86).

    Lists: trust net-buy top names where foreign net-sold, and names both
    foreign and trust net-bought. Unit: lots (張). Not investment advice.
    """
    try:hist=json.loads(INST_HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:hist={}
    dates=sorted(d for d in hist if d<=trade_date)[-5:]
    if len(dates)<5:return {'waiting_days':len(dates)}
    agg={}
    for dt in dates:
        for code,rec in hist[dt].items():
            a=agg.setdefault(code,{'code':code,'name':rec[0],'foreign':0,'trust':0})
            a['name']=rec[0];a['foreign']+=rec[1];a['trust']+=rec[2]
    items=[{'code':a['code'],'name':a['name'],'foreign_lots':round(a['foreign']/1000,1),'trust_lots':round(a['trust']/1000,1)} for a in agg.values()]
    switch=sorted([x for x in items if x['trust_lots']>0 and x['foreign_lots']<0],key=lambda x:x['trust_lots'],reverse=True)[:5]
    both=sorted([x for x in items if x['trust_lots']>0 and x['foreign_lots']>0],key=lambda x:x['trust_lots']+x['foreign_lots'],reverse=True)[:5]
    return {'from':dates[0],'to':dates[-1],'days':len(dates),'unit':'張',
            'trust_buy_foreign_sell':switch,'both_buy':both}


TECH_HISTORY_PATH=DATA_DIR/'tech_history.json'
TECH_FORMULA=('技術指標（官方收盤/最高/最低/成交量計算）：乖離率＝(收盤÷20日均線−1)×100%（另列60日）；'
  'RSI14＝Wilder平滑14日相對強弱；MACD＝EMA12−EMA26、訊號線EMA9、柱＝DIF−訊號線；'
  'KD＝9日RSV（收盤在近9日最高最低區間位置）K/D各以1/3平滑（無最高最低歷史時以收盤近似並標示）；'
  '布林＝20日均線±2倍標準差，%B＝收盤在上下軌位置；量價＝今日量÷近20日均量。'
  '訊號技術分上限±12：乖離0~8%+3、>15%扣8（過熱不追）；RSI50~70+4、>80扣6；MACD柱>0+5；'
  'KD金叉區+3、K>90扣4；布林%B0.5~0.9+2、>1扣5；量增價漲（量比≥1.5且上漲）+5、量增價跌扣5。'
  '指標是機率參考、不是保證，非投資建議。')

def build_tech_history(stocks,trade_date):
    """Accumulate official high/low/volume per code for KD and volume ratio.
    Backfills from official daily files when history is short."""
    try:hist=json.loads(TECH_HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:hist={}
    hist[trade_date]={s['code']:[s.get('high'),s.get('low'),s.get('volume') or 0] for s in stocks}
    if len(hist)<40:
        from datetime import date as _date
        d=_date.fromisoformat(trade_date);fetched=0
        for back in range(1,140):
            if len(hist)>=40 or fetched>=70:break
            day=d-timedelta(days=back)
            if day.weekday()>=5 or day.isoformat() in hist:continue
            try:
                rows=load_daily_stocks(day.isoformat());fetched+=1
                hist[day.isoformat()]={s['code']:[s.get('high'),s.get('low'),s.get('volume') or 0] for s in rows}
            except Exception:continue
    hist=dict(sorted(hist.items())[-90:])
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    TECH_HISTORY_PATH.write_text(json.dumps(hist,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    return hist

def _ema(vals,k):
    a=2/(k+1);out=[]
    for v in vals:out.append(v if not out else a*v+(1-a)*out[-1])
    return out

def tech_indicators(closes,highs=None,lows=None,volumes=None):
    """Bias/RSI/MACD/KD/Bollinger/volume-ratio from official series."""
    vs=[v for v in closes if v]
    if len(vs)<20:return None
    c=vs[-1];ma=lambda k:sum(vs[-k:])/k
    m20=ma(20);bias20=(c/m20-1)*100
    bias60=(c/ma(60)-1)*100 if len(vs)>=60 else None
    gains=[];losses=[]
    for a,b in zip(vs,vs[1:]):gains.append(max(b-a,0));losses.append(max(a-b,0))
    rsi=None
    if len(gains)>=14:
        ag=sum(gains[:14])/14;al=sum(losses[:14])/14
        for g,l in zip(gains[14:],losses[14:]):ag=(ag*13+g)/14;al=(al*13+l)/14
        rsi=50 if al==0 and ag==0 else 100 if al==0 else 100-100/(1+ag/al)
    dif=[a-b for a,b in zip(_ema(vs,12),_ema(vs,26))];dea=_ema(dif,9)
    macd_hist=dif[-1]-dea[-1]
    golden=any(dif[i-1]<=dea[i-1] and dif[i]>dea[i] for i in range(max(1,len(vs)-3),len(vs)))
    kd_approx=not (highs and lows and any(highs) and any(lows))
    hh=[v for v in (highs or []) if v] or vs;ll=[v for v in (lows or []) if v] or vs
    kk=dd=50.0
    for i in range(8,len(vs)):
        hi=max(hh[max(0,i-8):i+1]) if len(hh)>=len(vs) else max(vs[i-8:i+1])
        lo=min(ll[max(0,i-8):i+1]) if len(ll)>=len(vs) else min(vs[i-8:i+1])
        rsv=50 if hi==lo else (vs[i]-lo)/(hi-lo)*100
        kk=kk*2/3+rsv/3;dd=dd*2/3+kk/3
    seg=vs[-20:];sd=(sum((x-m20)**2 for x in seg)/20)**0.5
    upper,lower=m20+2*sd,m20-2*sd
    pct_b=(c-lower)/(upper-lower) if upper>lower else 0.5
    vol_ratio=None
    vols=[v for v in (volumes or []) if v]
    if len(vols)>=20 and sum(vols[-20:])>0:vol_ratio=vols[-1]/(sum(vols[-20:])/20)
    return {'bias20':round(bias20,2),'bias60':round(bias60,2) if bias60 is not None else None,
            'rsi14':round(rsi,1) if rsi is not None else None,
            'macd_dif':round(dif[-1],3),'macd_dea':round(dea[-1],3),'macd_hist':round(macd_hist,3),
            'macd_golden3':bool(golden),'kd_k':round(kk,1),'kd_d':round(dd,1),'kd_approx':kd_approx,
            'boll_upper':round(upper,2),'boll_lower':round(lower,2),'boll_pct_b':round(pct_b,2),
            'vol_ratio20':round(vol_ratio,2) if vol_ratio is not None else None,'days':len(vs)}

def tech_score(t,pct):
    """Capped +-12 technical score with plain-language notes."""
    if not t:return 0,[]
    s=0;notes=[]
    b=t['bias20']
    if 0<=b<=8:s+=3;notes.append(f"乖離率{b:+.1f}%健康區")
    elif b>15:s-=8;notes.append(f"乖離率{b:+.1f}%過熱不追")
    elif b>10:s-=4;notes.append(f"乖離率{b:+.1f}%偏高")
    elif -5<=b<0:s+=2;notes.append(f"乖離率{b:+.1f}%回檔區")
    r=t.get('rsi14')
    if r is not None:
        if 50<=r<=70:s+=4;notes.append(f"RSI{r:.0f}強勢")
        elif r>80:s-=6;notes.append(f"RSI{r:.0f}過熱")
        elif r<30:s+=2;notes.append(f"RSI{r:.0f}超賣")
    if t['macd_hist']>0:
        s+=5;notes.append('MACD柱翻紅'+('（近3日金叉）' if t.get('macd_golden3') else ''))
    if t['kd_k']>t['kd_d'] and t['kd_k']<80:s+=3;notes.append(f"KD金叉區K{t['kd_k']:.0f}")
    elif t['kd_k']>90:s-=4;notes.append(f"KD高檔K{t['kd_k']:.0f}")
    pb=t['boll_pct_b']
    if 0.5<=pb<=0.9:s+=2;notes.append('布林上半部')
    elif pb>1:s-=5;notes.append('布林突破上軌過熱')
    elif pb<0:s+=2;notes.append('布林跌破下軌超賣')
    vr=t.get('vol_ratio20')
    if vr is not None:
        if vr>=1.5 and pct>0:s+=5;notes.append(f"量增價漲（量比{vr:.1f}）")
        elif vr>=2 and pct<0:s-=5;notes.append(f"量增價跌（量比{vr:.1f}）")
        elif vr<0.6:s-=2;notes.append(f"量縮（量比{vr:.1f}）")
    return max(-12,min(12,s)),notes

def build_tech_card(index,trade_date,signals_today):
    closes=load_close_series(trade_date,index)
    t=tech_indicators(closes)
    return {'date':trade_date,'formula':TECH_FORMULA,'index':t,
            'index_close':index['close'],'signals':signals_today}


FUND_FORMULA=('基本面（證交所官方OpenAPI）：月營收年增/月增（t187ap05_L，每月10日前公告上月）；'
  'EPS＝最新一季基本每股盈餘（綜合損益表t187ap06_L各產業別，申報期間未申報者缺值不猜）；'
  '本益比/殖利率/股價淨值比（BWIBBU_ALL）；注意/處置股（announcement/notice、punish）；'
  'ETF折溢價＝(市價÷預估淨值−1)×100%（證交所MIS all_etf，投信揭露）。'
  '訊號基本面分上限+8/-15：營收年增>20%+4、>0+2、<-20%扣4；EPS>0+2、<0扣4；本益比10~25+2、>60扣3；'
  '注意股扣5、處置股扣15。基本面是落後公開資訊、非投資建議。')

def _openapi(path):
    return get_json('https://openapi.twse.com.tw/v1'+path,attempts=2)

def build_fundamentals(stocks,trade_date):
    """Official fundamentals: revenue YoY, EPS, PE/yield/PB, notice/punish, ETF premium."""
    names={s['code']:s['name'] for s in stocks or []}
    closes={s['code']:s['close'] for s in stocks or []}
    out={'date':trade_date,'formula':FUND_FORMULA,'by_code':{},'notice':[],'punish':[],
         'etf_premium':[],'sources':{}}
    def rec(code):
        return out['by_code'].setdefault(code,{'code':code,'name':names.get(code,'')})
    try:
        rows=_openapi('/exchangeReport/BWIBBU_ALL')
        for r in rows or []:
            x=rec(str(r.get('Code','')).strip())
            x['pe']=num(r.get('PEratio'));x['yield']=num(r.get('DividendYield'));x['pb']=num(r.get('PBratio'))
            if r.get('Name'):x['name']=str(r['Name'])
        out['sources']['pe']='BWIBBU_ALL '+str((rows or [{}])[0].get('Date',''))
    except Exception as e:print(f'PE unavailable: {e}')
    try:
        rows=_openapi('/opendata/t187ap05_L')
        for r in rows or []:
            x=rec(str(r.get('公司代號','')).strip())
            x['rev_ym']=str(r.get('資料年月',''));x['rev_yoy']=num(r.get('營業收入-去年同月增減(%)'))
            x['rev_mom']=num(r.get('營業收入-上月比較增減(%)'));x['rev_cum_yoy']=num(r.get('累計營業收入-前期比較增減(%)'))
            if r.get('公司名稱'):x['name']=str(r['公司名稱'])
        out['sources']['revenue']='t187ap05_L 資料年月 '+str((rows or [{}])[0].get('資料年月',''))
    except Exception as e:print(f'Revenue unavailable: {e}')
    for suffix in ('ci','basi','bd','fh','ins','mim'):
        try:
            rows=_openapi('/opendata/t187ap06_L_'+suffix)
            for r in rows or []:
                x=rec(str(r.get('公司代號','')).strip())
                eps=num(r.get('基本每股盈餘（元）'))
                if eps is not None:
                    x['eps']=eps;x['eps_period']=f"{r.get('年度','')}年Q{r.get('季別','')}"
            out['sources']['eps']='t187ap06_L 最新申報季'
        except Exception as e:print(f'EPS {suffix} unavailable: {e}')
    try:
        rows=_openapi('/announcement/notice')
        out['notice']=[{'code':str(r.get('Code','')),'name':str(r.get('Name','')),
                        'info':str(r.get('TradingInfoForAttention',''))[:80]} for r in rows or []]
        for r in out['notice']:rec(r['code'])['notice']=True
        out['sources']['notice']='announcement/notice'
    except Exception as e:print(f'Notice unavailable: {e}')
    try:
        rows=_openapi('/announcement/punish')
        out['punish']=[{'code':str(r.get('Code','')),'name':str(r.get('Name','')),
                        'period':str(r.get('DispositionPeriod','')),
                        'measures':str(r.get('DispositionMeasures',''))[:60]} for r in rows or []]
        for r in out['punish']:rec(r['code'])['punish']=True
        out['sources']['punish']='announcement/punish'
    except Exception as e:print(f'Punish unavailable: {e}')
    try:
        raw=json.loads(get_text('https://mis.twse.com.tw/stock/data/all_etf.txt',attempts=2))
        items=[]
        for grp in raw.get('a1',[]):
            for r in grp.get('msgArray',[]) or []:
                code=str(r.get('a',''));prem=num(r.get('g'))
                if code and prem is not None:
                    items.append({'code':code,'name':names.get(code,str(r.get('b',''))[:20]),
                                  'price':num(r.get('e')),'nav':num(r.get('f')),'premium':prem,
                                  'date':str(r.get('i',''))})
        items.sort(key=lambda x:x['premium'],reverse=True)
        out['etf_premium']=items[:10]+items[-10:] if len(items)>20 else items
        out['etf_count']=len(items);out['sources']['etf']='證交所MIS all_etf（投信揭露預估淨值）'
    except Exception as e:print(f'ETF premium unavailable: {e}')
    # rankings for card
    rev=[x for x in out['by_code'].values() if x.get('rev_yoy') is not None and x['code'] in closes]
    out['rev_top']=sorted(rev,key=lambda x:x['rev_yoy'],reverse=True)[:10]
    pe=[x for x in out['by_code'].values() if x.get('pe') and 0<x['pe']<15 and (x.get('eps') or 0)>0 and x['code'] in closes]
    out['pe_low']=sorted(pe,key=lambda x:x['pe'])[:10]
    return out

def fund_score(f):
    if not f:return 0,[]
    s=0;notes=[]
    y=f.get('rev_yoy')
    if y is not None:
        if y>20:s+=4;notes.append(f'月營收年增{y:+.0f}%')
        elif y>0:s+=2;notes.append(f'月營收年增{y:+.0f}%')
        elif y<-20:s-=4;notes.append(f'月營收年減{abs(y):.0f}%')
    eps=f.get('eps')
    if eps is not None:
        if eps>0:s+=2;notes.append(f'EPS{eps:.2f}元')
        elif eps<0:s-=4;notes.append(f'EPS虧損{eps:.2f}元')
    pe=f.get('pe')
    if pe:
        if 10<=pe<=25:s+=2;notes.append(f'本益比{pe:.0f}倍合理')
        elif pe>60:s-=3;notes.append(f'本益比{pe:.0f}倍偏高')
    if f.get('notice'):s-=5;notes.append('注意股扣分')
    if f.get('punish'):s-=15;notes.append('處置股重扣')
    return max(-15,min(8,s)),notes


SIGNALS_PATH=DATA_DIR/'signals.json'
SIGNAL_FORMULA=('評分：產業強勢榜前10（第1名20分遞減）＋題材強勢前5（最高10分）'
  '＋輪動圖所屬類股領先10/轉強12分（轉弱扣10、落後扣5）'
  '＋外資/投信連買3日以上（每類最高15分）＋W底形成中10/已突破頸線15分（M頭扣20）'
  '＋站上月線5分＋技術指標分（乖離率/RSI/MACD/KD/布林/量價，上限±12）＋基本面分（月營收/EPS/本益比，注意處置扣分，上限+8/-15）；漲停（≥9.5%）扣5分。取前5檔且至少2個理由。'
  '退場：原入選理由類別全部消失、或跌破月線、或報酬≤-7%、或持有滿20個交易日，'
  '標記退場並記錄報酬。勝率＝已退場訊號中報酬>0占比，另追蹤入選後5/20日報酬。')

def _signal_candidates(stocks,industry_rank,theme_rank,rotation,inst_streaks,stock_hist,tech_hist=None,fund=None):
    """Score every listed company stock; return {code: candidate}."""
    ind_rank={r['name']:r['rank'] for r in (industry_rank or {}).get('top',[])}
    theme_best={}
    for t in (theme_rank or {}).get('themes',[])[:5]:
        for m in t.get('members',[]):
            if m[0] not in theme_best or t['rank']<theme_best[m[0]][0]:
                theme_best[m[0]]=(t['rank'],t['name'],t['score'])
    quad={}
    for pt in (rotation or {}).get('points',[]):
        quad[pt['name']]=pt['quadrant']
    def quad_of(ind):
        if not ind:return None
        core=ind.replace('工業','').replace('業','')
        for name,q in quad.items():
            if name in ind or core in name:return q
        return None
    streak={}
    for key,label in (('foreign','外資'),('trust','投信')):
        for x in ((inst_streaks or {}).get(key) or {}).get('buy',[]):
            if x['streak']>=3:streak.setdefault(x['code'],[]).append((label,x['streak'],x['net_lots']))
    # early streaks (1-2 days) from accumulated T86 history, for watch list
    early_streak={}
    try:
        _ih=json.loads(INST_HISTORY_PATH.read_text(encoding='utf-8'))
        _dates=sorted(_ih,reverse=True)
        if _dates:
            for code in _ih[_dates[0]]:
                for idx,label in ((1,'外資'),(2,'投信')):
                    st=0;tot=0
                    for dt in _dates:
                        rec=_ih[dt].get(code)
                        if not rec or rec[idx]<=0:break
                        st+=1;tot+=rec[idx]
                    if 1<=st<=2:early_streak.setdefault(code,[]).append((label,st,round(tot/1000,1)))
    except Exception:
        early_streak={}
    ind_all={r['name']:r['rank'] for r in (industry_rank or {}).get('all',[]) if r.get('rank')}
    out={}
    for s in stocks or []:
        ind=s.get('industry')
        if not ind or ind=='管理股票' or not s.get('close'):continue
        score=0;reasons=[];factors=[]
        r=ind_rank.get(ind)
        if r:
            score+=(11-r)*2;reasons.append(f"所屬{ind}強勢榜第{r}名");factors.append('industry')
        tb=theme_best.get(s['code'])
        if tb:
            score+=(6-tb[0])*2;reasons.append(f"題材「{tb[1]}」強勢第{tb[0]}名（{tb[2]}分）");factors.append('theme')
        early=[]
        ra=ind_all.get(ind)
        if ra and 11<=ra<=20:early.append(f"所屬{ind}強勢榜第{ra}名（接近前10）")
        for label,days,lots in early_streak.get(s['code'],[]):
            early.append(f"{label}連買{days}日（累計{lots:+,.0f}張，尚未達3日）")
        q=quad_of(ind)
        if q=='leading':score+=10;reasons.append('輪動圖所屬類股在領先區');factors.append('rotation')
        elif q=='improving':score+=12;reasons.append('輪動圖所屬類股在轉強區');factors.append('rotation');early.append('輪動圖所屬類股在轉強區')
        elif q=='weakening':score-=10
        elif q=='lagging':score-=5
        for label,days,lots in streak.get(s['code'],[]):
            score+=min(15,days*3);reasons.append(f"{label}連買{days}日（累計{lots:+,.0f}張）");factors.append('inst')
        pat=None;ma20=None
        if stock_hist:
            series=[v for v in stock_hist['closes'].get(s['code'],[]) if v]
            if len(series)>=20:ma20=sum(series[-20:])/20
            pat=detect_pattern(stock_hist['closes'].get(s['code'],[]),stock_hist['dates'])
        if pat and pat['type']=='W底':
            score+=15 if pat['status']=='已突破頸線' else 10
            reasons.append(f"W底{pat['status']}（頸線{pat['neckline']}）");factors.append('pattern')
        elif pat and pat['type']=='M頭':
            score-=20
        if ma20 and s['close']>ma20:
            score+=5;reasons.append('站上月線');factors.append('ma20')
        tech=None;tscore=0;tnotes=[]
        if stock_hist:
            series=[v for v in stock_hist['closes'].get(s['code'],[]) if v]
            highs=lows=vols=None
            if tech_hist:
                dates=sorted(tech_hist)
                rows=[tech_hist[d].get(s['code']) for d in dates]
                highs=[r[0] if r else None for r in rows];lows=[r[1] if r else None for r in rows]
                vols=[r[2] if r else None for r in rows]
            tech=tech_indicators(series,highs,lows,vols)
            tscore,tnotes=tech_score(tech,s.get('pct',0))
            score+=tscore
            if tscore>=5:
                reasons.append('技術指標偏多（'+'、'.join(tnotes[:3])+'）');factors.append('tech')
            elif tscore<=-5:
                reasons.append('技術指標過熱扣分（'+'、'.join(tnotes[:3])+'）')
        fscore=0;fnotes=[];frec=(fund or {}).get('by_code',{}).get(s['code'])
        if frec:
            fscore,fnotes=fund_score(frec);score+=fscore
            if fscore>=4:reasons.append('基本面偏多（'+'、'.join(fnotes[:3])+'）');factors.append('fund')
            elif fscore<=-5:reasons.append('基本面警示扣分（'+'、'.join(fnotes[:3])+'）')
        if s.get('pct',0)>=9.5:score-=5
        out[s['code']]={'code':s['code'],'name':s['name'],'close':s['close'],'pct':round(s.get('pct',0),2),
                        'industry':ind,'score':score,'reasons':reasons,'factors':sorted(set(factors)),
                        'early':early,'pattern':pat,'ma20':round(ma20,2) if ma20 else None,'tech':tech,'tech_score':tscore,'tech_notes':tnotes,'fund':frec,'fund_score':fscore,'fund_notes':fnotes}
    return out

def build_signals(stocks,industry_rank,theme_rank,rotation,inst_streaks,stock_hist,trade_date,tech_hist=None,fund=None):
    """Daily focus signals + exit checks + win-rate tracking.

    History lives in docs/data/signals.json and accumulates from launch;
    no past signals are fabricated. Entry price = signal-day official
    close. Returns the summary embedded in latest.json.
    """
    cands=_signal_candidates(stocks,industry_rank,theme_rank,rotation,inst_streaks,stock_hist,tech_hist,fund)
    try:store=json.loads(SIGNALS_PATH.read_text(encoding='utf-8'))
    except Exception:store={'signals':[]}
    sigs=store.get('signals',[])
    watch=store.get('watch',[])
    dates=(stock_hist or {}).get('dates',[])
    def sessions_since(d0):
        if d0 in dates and trade_date in dates:
            return dates.index(trade_date)-dates.index(d0)
        return None
    def close_on(code,idx):
        if not stock_hist or idx<0 or idx>=len(dates):return None
        return stock_hist['closes'].get(code,[None]*len(dates))[idx]
    # daily re-check of active signals from earlier days
    for sig in sigs:
        if sig['status']!='active':continue
        cur=cands.get(sig['code'])
        price=cur['close'] if cur else sig.get('current_price')
        if price:
            sig['current_price']=price
            sig['return_pct']=round((price/sig['entry_price']-1)*100,2)
        sig['last_checked']=trade_date
        held=sessions_since(sig['date'])
        if held is not None:
            sig['held_sessions']=held
            base=dates.index(sig['date'])
            for k in (5,20):
                if held>=k and sig.get(f'ret{k}') is None:
                    px=close_on(sig['code'],base+k)
                    if px:sig[f'ret{k}']=round((px/sig['entry_price']-1)*100,2)
        if sig['date']>=trade_date:continue
        gone=[f for f in sig.get('factors',[]) if not cur or f not in cur['factors']]
        hard=[]
        if cur and cur['ma20'] and cur['close']<cur['ma20']:hard.append('跌破月線')
        if sig.get('return_pct') is not None and sig['return_pct']<=-7:hard.append('報酬達-7%停損界線')
        if held is not None and held>=20:hard.append('持有滿20個交易日')
        all_gone=bool(sig.get('factors')) and len(gone)>=len(sig['factors'])
        if all_gone or hard:
            labels={'industry':'產業掉出強勢榜前10','theme':'題材掉出強勢前5','rotation':'輪動象限轉弱',
                    'inst':'法人連買中斷','pattern':'W底型態失效','ma20':'跌破月線','tech':'技術指標轉弱','fund':'基本面轉弱'}
            sig['status']='exited';sig['exit_date']=trade_date
            sig['exit_price']=price;sig['exit_return']=sig.get('return_pct')
            sig['exit_reasons']=(['理由消失：'+'、'.join(labels.get(f,f) for f in gone)] if all_gone else [])+hard
    # today's picks
    ranked=sorted([c for c in cands.values() if len(c['reasons'])>=2],
                  key=lambda c:(c['score'],c['pct']),reverse=True)[:5]
    active_codes={s['code'] for s in sigs if s['status']=='active'}
    today=[]
    for c in ranked:
        today.append({'code':c['code'],'name':c['name'],'close':c['close'],'pct':c['pct'],
                      'score':c['score'],'reasons':c['reasons'],'industry':c['industry'],
                      'tech':c.get('tech'),'tech_score':c.get('tech_score'),'tech_notes':c.get('tech_notes'),
                      'fund':c.get('fund'),'fund_score':c.get('fund_score'),'fund_notes':c.get('fund_notes')})
        if c['code'] not in active_codes:
            sigs.append({'date':trade_date,'code':c['code'],'name':c['name'],
                         'entry_price':c['close'],'score':c['score'],'reasons':c['reasons'],
                         'factors':c['factors'],'status':'active','last_checked':trade_date,
                         'current_price':c['close'],'return_pct':0.0,'held_sessions':0,
                         'ret5':None,'ret20':None,'exit_date':None,'exit_price':None,
                         'exit_return':None,'exit_reasons':[]})
            active_codes.add(c['code'])
    # ---- watch list: early traces, not yet formal signals (not buy signals) ----
    ranked_codes={c['code'] for c in ranked}
    for w in watch:
        if w['status']!='watching':continue
        cur=cands.get(w['code'])
        price=cur['close'] if cur else w.get('current_price')
        if price:
            w['current_price']=price
            w['return_pct']=round((price/w['entry_price']-1)*100,2)
        w['last_checked']=trade_date
        held=sessions_since(w['date'])
        if held is not None:w['held_sessions']=held
        if w['date']>=trade_date:continue
        if w['code'] in ranked_codes:
            w['status']='upgraded';w['exit_date']=trade_date;w['exit_price']=price
            w['exit_return']=w.get('return_pct');w['exit_reasons']=['升級為今日關注正式訊號']
        elif cur and cur['ma20'] and cur['close']<cur['ma20']:
            w['status']='expired';w['exit_date']=trade_date;w['exit_price']=price
            w['exit_return']=w.get('return_pct');w['exit_reasons']=['跌破月線，跡象失效（假訊號）']
        elif w.get('return_pct') is not None and w['return_pct']<=-7:
            w['status']='expired';w['exit_date']=trade_date;w['exit_price']=price
            w['exit_return']=w.get('return_pct');w['exit_reasons']=['報酬達-7%（假訊號）']
        elif held is not None and held>=5:
            w['status']='expired';w['exit_date']=trade_date;w['exit_price']=price
            w['exit_return']=w.get('return_pct');w['exit_reasons']=['觀察滿5個交易日未升級（假訊號）']
    watching_codes={w['code'] for w in watch if w['status']=='watching'}
    watch_new=[]
    eligible=sorted([c for c in cands.values()
                     if 15<=c['score']<=29 and c.get('early') and len(c['reasons'])>=2
                     and c['ma20'] and c['close']>c['ma20'] and c['pct']<9.5
                     and c['code'] not in ranked_codes and c['code'] not in active_codes
                     and c['code'] not in watching_codes],
                    key=lambda c:(c['score'],c['pct']),reverse=True)
    for c in eligible:
        if len(watch_new)>=5:break
        if sum(1 for w in watch if w['status']=='watching')>=15:break
        rec={'date':trade_date,'code':c['code'],'name':c['name'],'entry_price':c['close'],
             'score':c['score'],'reasons':c['reasons'],'early':c['early'],'industry':c['industry'],
             'status':'watching','last_checked':trade_date,'current_price':c['close'],
             'return_pct':0.0,'held_sessions':0,'exit_date':None,'exit_price':None,
             'exit_return':None,'exit_reasons':[]}
        watch.append(rec);watch_new.append(rec);watching_codes.add(c['code'])
    watch=watch[-300:]
    sigs=sigs[-300:]
    store={'updated':trade_date,'formula':SIGNAL_FORMULA,'signals':sigs,'watch':watch}
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    SIGNALS_PATH.write_text(json.dumps(store,ensure_ascii=False,indent=1),encoding='utf-8')
    closed=[s for s in sigs if s['status']=='exited' and s.get('exit_return') is not None]
    def stat(key,rows):
        vals=[s[key] for s in rows if s.get(key) is not None]
        if not vals:return {'n':0,'win_rate':None,'avg':None}
        return {'n':len(vals),'win_rate':round(sum(1 for v in vals if v>0)/len(vals)*100,1),
                'avg':round(sum(vals)/len(vals),2)}
    active_rows=[s for s in sigs if s['status']=='active']
    sim={'per':10000,'total_n':len(sigs),'invested':len(sigs)*10000,
         'closed_n':len(closed),'closed_pnl':round(sum((s.get('exit_return') or 0)*100 for s in closed)),
         'active_n':len(active_rows),'active_pnl':round(sum((s.get('return_pct') or 0)*100 for s in active_rows))}
    w_closed=[w for w in watch if w['status'] in ('upgraded','expired') and w.get('exit_return') is not None]
    w_up=[w for w in watch if w['status']=='upgraded']
    w_exp=[w for w in watch if w['status']=='expired']
    w_act=[w for w in watch if w['status']=='watching']
    watch_summary={
        'formula':('觀察中＝提前跡象但理由未齊全，不是買進訊號。條件：正式評分15~29分（正式入選約34分起）'
                   '＋早期跡象至少一項（外資/投信連買1~2日、產業強勢榜第11~20名、輪動轉強區）'
                   '＋至少2個理由＋站上月線＋當日未漲停；每日最多新增5檔、同時觀察上限15檔。'
                   '5個交易日內升級正式訊號記升級，跌破月線/-7%/滿5日未升級記假訊號移除。'
                   '每筆1萬假設模擬與正式訊號分開計算，非投資建議、不保證獲利。'),
        'new':watch_new,'watching':w_act[-15:],
        'closed':w_closed[-10:][::-1],
        'stats':{'total':len(watch),'watching':len(w_act),'upgraded':len(w_up),'expired':len(w_exp),
                 'upgrade_rate':round(len(w_up)/(len(w_up)+len(w_exp))*100,1) if (len(w_up)+len(w_exp)) else None},
        'sim':{'per':10000,'total_n':len(watch),'invested':len(watch)*10000,
               'closed_n':len(w_closed),'closed_pnl':round(sum((w.get('exit_return') or 0)*100 for w in w_closed)),
               'active_n':len(w_act),'active_pnl':round(sum((w.get('return_pct') or 0)*100 for w in w_act))}}
    return {'date':trade_date,'formula':SIGNAL_FORMULA,'today':today,'sim':sim,'watch':watch_summary,
            'active':[s for s in sigs if s['status']=='active'][-20:],
            'exited':[s for s in sigs if s['status']=='exited'][-10:][::-1],
            'stats':{'total':len(sigs),'active':sum(1 for s in sigs if s['status']=='active'),
                     'closed':stat('exit_return',closed),'ret5':stat('ret5',sigs),'ret20':stat('ret20',sigs)},
            'note':'訊號自上線日起累積、不回填歷史；入選價為訊號日官方收盤。勝率不保證、非投資建議。'}

def build_inst_flow(stocks,rows,trade_date):
    """Institutional net flow aggregated by TWSE industry.

    Amount per industry = sum(net shares x close) / 1e8 (NT$ 100M, 億),
    an estimate using closing prices; lots = net shares / 1000.
    ETFs and codes without an industry classification are excluded
    (counted in 'excluded'). Source: official T86 + industry map.
    """
    if not rows:return {}
    by_code={s['code']:s for s in stocks}
    agg={};excluded=0
    for r in rows:
        s=by_code.get(r['code']);ind=(s or {}).get('industry')
        if not s or not ind or ind=='管理股票' or not s.get('close'):
            excluded+=1;continue
        a=agg.setdefault(ind,{'name':ind,'foreign':0.0,'trust':0.0,'dealer':0.0,
                              'foreign_lots':0.0,'trust_lots':0.0,'dealer_lots':0.0})
        for k in ('foreign','trust','dealer'):
            a[k]+=r[k]*s['close']/1e8
            a[k+'_lots']+=r[k]/1000
    if not agg:return {}
    out={'date':trade_date,'unit':'億元','excluded':excluded,
         'formula':'金額＝Σ（買賣超股數 × 收盤價）÷ 1 億，為收盤價換算估計；ETF 與無產業分類者不計入'}
    for k in ('foreign','trust','dealer'):
        items=[{'name':a['name'],'amount':round(a[k],2),'lots':round(a[k+'_lots'],1)} for a in agg.values()]
        out[k]=sorted(items,key=lambda x:x['amount'],reverse=True)
    return out

SECTOR_HISTORY_PATH=DATA_DIR/'sector_history.json'
def build_rotation(index,sectors,trade_date):
    """RRG industry rotation vs TAIEX (100/100 center), official sector indices.

    Maintains docs/data/sector_history.json (daily sector pct), backfilled
    from TWSE MI_INDEX to ~90 trading days, retained 120. Published
    approximation of the JdK RRG method (exact JdK normalization is
    proprietary): RS = cumulative relative index of the sector vs TAIEX;
    RS-Ratio = 100 + z-score of RS over up to 60 sessions;
    RS-Momentum = 100 + z-score of the 10-session change in RS-Ratio
    (5-session while history is under 40 days). Quadrants split at
    100/100: leading, improving, weakening, lagging. Not investment advice.
    """
    try:hist=json.loads(SECTOR_HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:hist={}
    hist[trade_date]={'index_pct':index['pct'],'sectors':{s['name']:s['pct'] for s in sectors}}
    if len(hist)<90:
        from datetime import date as _date
        d=_date.fromisoformat(trade_date)
        for back in range(1,175):
            if len(hist)>=90:break
            day=d-timedelta(days=back)
            if day.weekday()>=5 or day.isoformat() in hist:continue
            try:
                idx,sec=load_daily_indices(day.isoformat())
                hist[day.isoformat()]={'index_pct':idx['pct'],'sectors':{s['name']:s['pct'] for s in sec}}
            except Exception:continue
    hist=dict(sorted(hist.items())[-120:])
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    SECTOR_HISTORY_PATH.write_text(json.dumps(hist,ensure_ascii=False),encoding='utf-8')
    dates=sorted(hist)
    def mean(v):return sum(v)/len(v)
    def pstdev(v):
        m=mean(v);return (sum((x-m)**2 for x in v)/len(v))**0.5
    window=min(60,len(dates));lag=10 if len(dates)>=40 else 5
    def rrg_series(name):
        rs=[];v=100.0
        for dt in dates:
            sp=hist[dt]['sectors'].get(name)
            if sp is None:return None
            v*=(1+sp/100)/(1+hist[dt]['index_pct']/100);rs.append(v)
        ratio=[]
        for i in range(len(rs)):
            w=rs[max(0,i-window+1):i+1]
            ratio.append(100+(rs[i]-mean(w))/(pstdev(w) or 1) if len(w)>=15 else None)
        delta=[(ratio[i]-ratio[i-lag]) if ratio[i] is not None and ratio[i-lag] is not None else None for i in range(len(rs))]
        out=[]
        for i in range(len(rs)):
            dv=[x for x in delta[:i+1] if x is not None][-60:]
            if ratio[i] is None or delta[i] is None or len(dv)<5:out.append(None)
            else:out.append((round(ratio[i],2),round(100+(delta[i]-mean(dv))/(pstdev(dv) or 1),2)))
        return out
    def quad_of(x,y):
        return 'leading' if x>=100 and y>=100 else 'improving' if x<100 and y>=100 else 'weakening' if x>=100 else 'lagging'
    points=[];series_by_name={}
    for s in sectors:
        name=s['name'];series=rrg_series(name)
        if not series or series[-1] is None:continue
        x,y=series[-1]
        tail=[list(pt) for pt in series[-6:] if pt is not None]
        short=name.replace('類指數','');series_by_name[short]=series
        points.append({'name':short,'x':x,'y':y,'today_pct':s['pct'],'quadrant':quad_of(x,y),'tail':tail})
    # animation frames: last up to 20 sessions, coordinates per industry
    frames=[]
    for i in range(max(0,len(dates)-20),len(dates)):
        fp={}
        for short,series in series_by_name.items():
            if series[i] is not None:fp[short]=[series[i][0],series[i][1],quad_of(*series[i])]
        if fp:frames.append({'date':dates[i],'points':fp})
    labels={'leading':'領先','improving':'轉強','weakening':'轉弱','lagging':'落後'}
    improving=sorted([p for p in points if p['quadrant']=='improving'],key=lambda p:p['y'],reverse=True)[:5]
    transitions={'window_days':5,'to_leading':[],'to_weakening':[]}
    for short,series in series_by_name.items():
        for i in range(max(1,len(dates)-5),len(dates)):
            if series[i] is None or series[i-1] is None:continue
            prev,cur=quad_of(*series[i-1]),quad_of(*series[i])
            if prev=='improving' and cur=='leading':transitions['to_leading'].append({'name':short,'date':dates[i]})
            elif prev=='leading' and cur=='weakening':transitions['to_weakening'].append({'name':short,'date':dates[i]})
    transitions['to_leading'].sort(key=lambda r:r['date'],reverse=True)
    transitions['to_weakening'].sort(key=lambda r:r['date'],reverse=True)
    full='60日正規化' if window>=60 else f'正規化累積中（目前{window}日，目標60日）'
    return {'method':'rrg-z','days':len(dates),'window':f'RS-Ratio × RS-Momentum（{full}，以加權指數為基準）','labels':labels,'points':points,'improving_watch':improving,'frames':frames,'transitions':transitions}

def load_predictions():
    try:return json.loads(PRED_PATH.read_text(encoding='utf-8'))
    except Exception:return []

HISTORY_PATH=DATA_DIR/'index_history.json'

def load_close_series(target,index):
    """Daily TAIEX closes up to and including target (history file + today's close)."""
    try:h=json.loads(HISTORY_PATH.read_text(encoding='utf-8'))
    except Exception:h={}
    h={d:v for d,v in h.items() if d<target}; h[target]=index['close']
    return [h[d] for d in sorted(h)]

def trend_steps(closes,pct):
    """v3 factor score (deduped): MA5/MA20 cross is the trend signal; close-vs-MA20 is
    shown for reference only (same trend, was double-counted in v2). Momentum is minor.
    Diagnosis 2026-12-30: v2 hit 9/26, no scheme beat a coin flip over last 60/120 days,
    so the score is shrunk by 0.3 in predict_next and presented as neutral."""
    if len(closes)<21:return []
    ma=lambda k:sum(closes[-k:])/k; c=closes[-1]; steps=[]
    m5,m20=ma(5),ma(20)
    steps.append({'key':'ma_cross','name':'短中期趨勢（5日均線 vs 20日均線）','reading':f'5日 {m5:,.0f}／20日 {m20:,.0f}（{"短線強於中線" if m5>m20 else "短線弱於中線"}）','delta':4 if m5>m20 else -4,'why':'趨勢因子（v3 唯一計分的趨勢項）。近 60／120 日回測未穩定贏過擲硬幣，所以只給縮小後的影響。'})
    steps.append({'key':'vs_ma20','name':'收盤 vs 20日均線（僅參考）','reading':f'收盤 {c:,.0f}（{"站上" if c>m20 else "跌破"}月線 {m20:,.0f}）','delta':0,'why':'與上一項是同一個趨勢，v2 重複計分放大信心；v3 改為僅參考、不計分。站上月線代表中期趨勢仍在，跌破則偏弱。'})
    steps.append({'key':'momentum','name':'今日方向（順勢）','reading':f'{pct:+.2f}%','delta':1 if pct>0 else -1 if pct<0 else 0,'why':'隔日延續今日方向的傾向很弱，只給 ±1，且同樣經 0.3 校準縮小。'})
    return steps

def rolling_base(closes):
    """Rolling 120-day up-rate (%) as base, replacing v2's fixed 55%."""
    if len(closes)<31:return 50.0,0
    seg=closes[-121:]
    ups=sum(1 for a,b in zip(seg,seg[1:]) if b>a); n=len(seg)-1
    return round(ups/n*100,1),n

def predict_next(index,market,margin,closes=None):
    """Next-day TAIEX up/down probability, v3 calibrated (2026-12-30).
    prob_up = 50 + 0.3*((rolling120_base-50) + factor_score), clamped 45-55.
    44-56% is labelled neutral: direction is close to a coin flip, both
    up% and down% are shown, never a one-sided 'up' claim."""
    closes=closes or []; pct=index.get('pct') or 0
    base,base_n=rolling_base(closes)
    steps=trend_steps(closes,pct)
    if not steps:steps.append({'key':'move','name':'今日指數漲跌','reading':f'{pct:+.2f}%','delta':0,'why':'歷史資料不足，暫時只用基準機率。'})
    den=market['up']+market['down']; br=market['up']/den if den else .5
    steps.append({'key':'breadth','name':'上漲家數比例（僅參考）','reading':f'{br*100:.0f}%','delta':0,'why':'今天約 '+f'{br*100:.0f}%'+' 的股票上漲。回測沒有顯示它對隔日方向有穩定預測力，所以不計分，只供你判斷市場情緒。'})
    fin=(margin or {}).get('financing_lots') or {}; cp=fin.get('change_pct')
    steps.append({'key':'margin','name':'融資餘額變化（僅參考）','reading':'尚未公布' if cp is None else f'{cp:+.2f}%','delta':0,'why':'融資大增代表槓桿變多、波動風險上升；但歷史上對隔日漲跌沒有穩定關係，所以不計分，只供參考。'})
    score=sum(x['delta'] for x in steps)
    raw=50+0.3*((base-50)+score); p=max(45.0,min(55.0,raw)); prob=round(p)
    label='偏多' if prob>=57 else '偏空' if prob<=43 else '中性（方向接近擲硬幣）'
    f=[f"{x['name']} {x['reading']}：{x['why']} ({x['delta']:+d})" for x in steps]
    return {'prob_up':prob,'prob_down':100-prob,'label':label,'factors':f,'base':base,'base_n':base_n,'score':score,'steps':steps,'raw':round(raw,1),'clamped':raw!=p,'model':'v3-calibrated','inputs':{'pct':pct,'breadth':round(br*100,1),'financing_change_pct':cp}}

MODEL_SPLIT=[('2026-11-12','v1'),('2026-12-29','v2')]  # resolved history tags; values never rewritten
def _model_of(e):
    if e.get('model'):return e['model'].split('-')[0]
    for until,name in MODEL_SPLIT:
        if e['date']<=until:return name
    return 'v3'

def update_prediction_log(target,index,pred):
    log=load_predictions()
    for e in log:
        e.setdefault('model',_model_of(e))
        if not e.get('resolved') and e['date']<target:
            e['resolved']=True; e['actual_up']=index['close']>e['close']; e['hit']=(e['prob_up']>=50)==e['actual_up']
    cur=next((e for e in log if e['date']==target),None)
    if cur is None:log.append({'date':target,'close':index['close'],'prob_up':pred['prob_up'],'prob_down':pred['prob_down'],'model':pred['model'],'resolved':False})
    elif not cur.get('resolved'):cur['prob_up']=pred['prob_up'];cur['prob_down']=pred['prob_down'];cur['model']=pred['model']
    log=log[-120:]
    PRED_PATH.write_text(json.dumps(log,ensure_ascii=False,indent=1),encoding='utf-8')
    done=[e for e in log if e.get('resolved')]
    versions={}
    for name in ('v1','v2','v3'):
        xs=[e for e in done if _model_of(e)==name]
        versions[name]={'n':len(xs),'hits':sum(1 for e in xs if e.get('hit'))}
    return {'n':len(done),'hits':sum(1 for e in done if e.get('hit')),'versions':versions}



def _exdiv_ok(target):
    try:
        _exdiv_cache[target]=build_exdiv(target);return True
    except Exception as e:
        print(f'Exdiv fetch failed: {e}');return False
_exdiv_cache={}
def build_exdiv(trade_date):
    """TWSE ex-rights/ex-dividend forecast (TWT48U_ALL), next 14 days.

    Official forecast table for listed stocks/ETFs. Dates arrive in ROC
    format (e.g. 1160105 = 2027-01-05). Empty cash dividend means the
    amount is not announced yet; it is kept as None, never guessed.
    """
    from datetime import date as _date
    start=_date.fromisoformat(trade_date); end=start+timedelta(days=14)
    items=[]
    for r in records(get_json(ENDPOINTS['exdiv'])):
        raw=str(r.get('Date') or '').strip()
        if len(raw)!=7 or not raw.isdigit():continue
        try:d=_date(int(raw[:3])+1911,int(raw[3:5]),int(raw[5:7]))
        except ValueError:continue
        if not (start<=d<=end):continue
        cash=num(r.get('CashDividend'))
        items.append({'date':d.isoformat(),'code':str(r.get('Code') or '').strip(),
            'name':str(r.get('Name') or '').strip(),'kind':str(r.get('Exdividend') or '').strip(),
            'cash_dividend':cash,'stock_dividend_ratio':num(r.get('StockDividendRatio')),
            'subscription_ratio':num(r.get('SubscriptionRatio')),
            'subscription_price':str(r.get('SubscriptionPricePerShare') or '').strip() or None})
    items.sort(key=lambda x:(x['date'],x['code']))
    return {'source':'TWSE OpenAPI TWT48U_ALL 除權除息預告表','window_days':14,
            'from':start.isoformat(),'to':end.isoformat(),'items':items}

def backfill_missing_fields(trade_date,now=None):
    """Patch late-publishing fields into an already-saved snapshot.

    Margin/credit data and the institutional-investor report tend to
    publish later than price data, and the news endpoint can also be
    temporarily empty. Later scheduled runs therefore retry those fields
    instead of treating the first snapshot as complete.
    """
    if not LATEST_PATH.exists():return 0
    try:payload=json.loads(LATEST_PATH.read_text(encoding='utf-8'))
    except Exception:return 0
    if payload.get('trade_date')!=trade_date:return 0
    changed=[]
    if not payload.get('margin'):
        try:margin=load_daily_margin(trade_date)
        except Exception as e:margin={};print(f'Margin backfill failed: {e}')
        if margin:
            payload['margin']=margin;changed.append('margin')
            try:
                idx=payload['market']['index']; pr=predict_next(idx,payload['market'],margin,load_close_series(trade_date,idx)); pr['track']=update_prediction_log(trade_date,idx,pr); payload['prediction']=pr
            except Exception as e:print(f'Prediction refresh skipped: {e}')
        else:print(f'Margin for {trade_date} still not published yet.')
    if not payload.get('institutional'):
        try:institutional=load_daily_institutional(trade_date)
        except Exception as e:institutional={};print(f'Institutional backfill failed: {e}')
        if institutional:
            payload['institutional']=institutional;changed.append('institutional')
            try:
                rows=load_institutional_rows(trade_date)
                payload['institutional_streaks']=build_institutional_streaks(trade_date,rows)
                for code,q in (payload.get('quotes') or {}).items():
                    r=next((x for x in rows if x['code']==code),None)
                    if r and len(q)>=6:q[3]=round(r['foreign']/1000,1);q[4]=round(r['trust']/1000,1);q[5]=round(r['dealer']/1000,1)
            except Exception as e:print(f'Streak backfill failed: {e}')
        else:print(f'Institutional data for {trade_date} still not published yet.')
    if not payload.get('inst_flow'):
        try:
            rows=load_institutional_rows(trade_date)
            imap=load_industry_map()
            synth=[{'code':code,'close':q[1],'industry':imap.get(code)} for code,q in (payload.get('quotes') or {}).items() if len(q)>=2]
            flow=build_inst_flow(synth,rows,trade_date)
            if flow:payload['inst_flow']=flow;changed.append('inst_flow')
        except Exception as e:print(f'Inst flow backfill failed: {e}')
    if not payload.get('theme_rank') or (payload['theme_rank'].get('total_themes') or 0)<len(THEMES):
        try:
            synth=[{'code':code,'name':q[0],'close':q[1],'pct':q[2],'value':0} for code,q in (payload.get('quotes') or {}).items() if len(q)>=3]
            tr=build_theme_rank(synth,[{**x,'value':0} for x in load_tpex_theme_stocks(trade_date,{x['code'] for x in synth})])
            if tr:payload['theme_rank']=tr;changed.append('theme_rank')
        except Exception as e:print(f'Theme rank backfill failed: {e}')
    if not payload.get('key_levels'):
        try:
            kl=build_key_levels(payload['market']['index'],trade_date)
            if kl and not kl.get('waiting_days'):payload['key_levels']=kl;changed.append('key_levels')
        except Exception as e:print(f'Key levels backfill failed: {e}')
    if not payload.get('group_rank'):
        try:
            gr=build_group_rank()
            if gr and gr.get('groups'):payload['group_rank']=gr;changed.append('group_rank')
        except Exception as e:print(f'Group rank backfill failed: {e}')
    if not payload.get('inst_switch'):
        try:
            sw=build_inst_switch(trade_date)
            if sw and not sw.get('waiting_days'):payload['inst_switch']=sw;changed.append('inst_switch')
        except Exception as e:print(f'Inst switch backfill failed: {e}')
    if not payload.get('signals'):
        try:
            imap=load_industry_map()
            synth=[{'code':code,'name':q[0],'close':q[1],'pct':q[2],'value':0,'industry':imap.get(code)} for code,q in (payload.get('quotes') or {}).items() if len(q)>=3]
            hist=None
            try:
                raw=json.loads(STOCK_HISTORY_PATH.read_text(encoding='utf-8'))
                ds=sorted(raw);hist={'dates':ds,'closes':{code:[raw[dt].get(code) for dt in ds] for code in raw[ds[-1]]}}
            except Exception:hist=None
            sg=build_signals(synth,payload.get('industry_rank'),payload.get('theme_rank'),payload.get('rotation'),payload.get('institutional_streaks'),hist,trade_date)
            if sg and sg.get('today'):payload['signals']=sg;changed.append('signals')
        except Exception as e:print(f'Signals backfill failed: {e}')
    ex=payload.get('exdiv')
    if not ex or ex.get('from')!=trade_date:
        try:
            ex=build_exdiv(trade_date);payload['exdiv']=ex;changed.append('exdiv')
        except Exception as e:print(f'Exdiv backfill failed: {e}')
    if not payload.get('news'):
        try:news=parse_news(get_json(ENDPOINTS['news'],attempts=4))
        except Exception as e:news=[];print(f'News backfill failed: {e}')
        if news:payload['news']=news;changed.append('news')
    if not changed:return 0
    stamp=(now or datetime.now(TAIPEI)).isoformat(); payload['generated_at']=stamp
    status=payload.setdefault('data_status',{}); status['checked_at']=stamp; status.setdefault('state','current'); status['message']='已取得當日官方收盤資料'
    LATEST_PATH.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f"Backfilled {', '.join(changed)} for {trade_date}.")
    return 0

def previous_snapshot_candidate(eff,last_saved):
    """Find the newest prior weekday snapshot that is not older than saved data.

    GitHub can delay a scheduled run into the next trading day. In that case,
    first recover the missed prior trading day (or backfill the saved one)
    instead of failing merely because today's close is not published yet.
    """
    for days_back in range(1,8):
        day=eff-timedelta(days=days_back)
        if day.weekday()>=5:continue
        date=day.isoformat()
        if last_saved and date<last_saved:return None
        try:return load_daily_indices(date)
        except Exception:continue
    return None

def parse_news(payload):
    out=[]
    for r in records(payload):
        title=first_text(r,'title','標題','新聞標題'); link=first_text(r,'link','url','連結'); date=first_text(r,'date','日期','發佈時間')
        if title:out.append({'title':title,'link':link,'date':date})
    return out[:12]

def market_summary(stocks):
    valid=[s for s in stocks if s['close']>0]; up=sum(s['change']>0 for s in valid); down=sum(s['change']<0 for s in valid); return {'stocks':len(valid),'up':up,'down':down,'unchanged':len(valid)-up-down,'turnover':sum(s['value'] for s in valid)}

def trend_analysis(index,market):
    score=50; reasons=[]; den=market['up']+market['down']; breadth=market['up']/den if den else .5
    score += 15 if breadth>=.60 else 8 if breadth>=.52 else -8 if breadth<=.40 else -3 if breadth<=.48 else 0; reasons.append('上漲家數明顯多於下跌家數' if breadth>=.60 else '下跌家數明顯多於上漲家數' if breadth<=.40 else '漲跌家數接近，盤勢分歧')
    if index['pct'] is not None:score += 10 if index['pct']>=1 else 5 if index['pct']>0 else -5 if index['pct']<0 else 0; reasons.append(f"加權指數今日{'上漲' if index['pct']>0 else '下跌' if index['pct']<0 else '持平'} {abs(index['pct']):.2f}%")
    score=max(0,min(100,int(round(score)))); label='偏多' if score>=65 else '稍偏多' if score>=55 else '中性' if score>=45 else '稍偏空' if score>=35 else '偏空'; return {'score':score,'label':label,'reasons':reasons}

def load_latest_trade_date():
    if not LATEST_PATH.exists():return None
    try:return json.loads(LATEST_PATH.read_text(encoding='utf-8')).get('trade_date')
    except Exception:return None

def main():
    now=datetime.now(TAIPEI)
    # Runs after midnight (late scheduled retries) still belong to the previous trading day.
    eff=now.date()-timedelta(days=1) if now.hour<6 else now.date(); today=eff.isoformat()
    if eff.weekday()>=5 and os.getenv('FORCE_RUN')!='1':print(f'Weekend: {today}');return 0
    try:index,sectors=load_daily_indices(today)
    except Exception as e:
        last_saved=load_latest_trade_date(); candidate=previous_snapshot_candidate(eff,last_saved)
        # In the evening, recovering a missed prior day is useful, but merely
        # backfilling yesterday must not mask today's missing close.
        if candidate and (now.hour<18 or now.hour>=22 or not last_saved or candidate[0]['date']>last_saved):
            index,sectors=candidate
            print(f"Daily index for {today} is not available yet; using {index['date']} to recover/backfill the latest snapshot.")
        elif now.hour>=22 or now.hour<6:
            # Still nothing from TWSE this late: most likely a closed day (holiday / typhoon), not an outage.
            print(f'No index data for {today} after 22:00 - treating as a non-trading day: {e}');return 0
        elif now.hour<18:
            # A delayed schedule can land before today's close is published.
            # That is expected, not a workflow failure; later runs will retry.
            print(f'Daily index for {today} is not published yet; a later scheduled run will retry: {e}');return 0
        else:
            print(f'ERROR: Daily index unavailable for {today}: {e}');return 2
    last_saved=load_latest_trade_date()
    if index['date']==last_saved and os.getenv('FORCE_RUN')!='1':
        print(f"No new data yet. TWSE latest={index['date']} is already saved.")
        return backfill_missing_fields(index['date'],now)
    target=index['date']
    try:stocks=load_daily_stocks(target)
    except Exception as e:
        if target==today and 6<=now.hour<18:
            print(f'Stock data for {target} is not published yet; a later scheduled run will retry: {e}');return 0
        print(f'ERROR: Stock data unavailable for {target}: {e}');return 2
    imap=load_industry_map()
    for st in stocks:
        if st['code'] in imap:st['industry']=imap[st['code']]
    market=market_summary(stocks); gainers=sorted(stocks,key=lambda s:s['pct'],reverse=True)[:10]; losers=sorted(stocks,key=lambda s:s['pct'])[:10]; active=sorted(stocks,key=lambda s:s['value'],reverse=True)[:10]; watch=[s for s in stocks if s['code'] in WATCHLIST]; volume_top=sorted(stocks,key=lambda s:s['volume'],reverse=True)[:15]
    try:etfs=build_etfs(get_json(ENDPOINTS['funds'], attempts=4),stocks)
    except Exception as e:print(f'ETF master unavailable: {e}');etfs=[]
    etf_active=sorted(etfs,key=lambda s:s['value'],reverse=True)[:10]; etf_gainers=sorted(etfs,key=lambda s:s['pct'],reverse=True)[:10]; etf_losers=sorted(etfs,key=lambda s:s['pct'])[:10]; positive2=[s for s in etfs if s['is_positive2']]; positive2_rank=sorted(positive2,key=lambda s:s['pct'],reverse=True); positive2_active=sorted(positive2,key=lambda s:s['value'],reverse=True)[:10]
    trend=trend_analysis(index,market)
    try:news=parse_news(get_json(ENDPOINTS['news'], attempts=4))
    except Exception as e:print(f'News unavailable: {e}');news=[]
    try:margin=load_daily_margin(target)
    except Exception as e:print(f'Margin unavailable: {e}');margin={}
    try:inst_rows=load_institutional_rows(target)
    except Exception as e:print(f'Institutional unavailable: {e}');inst_rows=[]
    institutional=load_daily_institutional(target,inst_rows)
    try:inst_streaks=build_institutional_streaks(target,inst_rows) if inst_rows else {}
    except Exception as e:print(f'Institutional streaks unavailable: {e}');inst_streaks={}
    try:stock_hist=build_stock_history(stocks,target)
    except Exception as e:print(f'Stock history unavailable: {e}');stock_hist=None
    try:tech_hist=build_tech_history(stocks,target)
    except Exception as e:print(f'Tech history unavailable: {e}');tech_hist=None
    pred=predict_next(index,market,margin,load_close_series(target,index)); pred['track']=update_prediction_log(target,index,pred)
    ind_rank=build_industry_rank(stocks,stock_hist);theme_rk=build_theme_rank(stocks,load_tpex_theme_stocks(target,{x['code'] for x in stocks}));rotation_rk=build_rotation(index,sectors,target)
    try:fund=build_fundamentals(stocks,target)
    except Exception as e:print(f'Fundamentals unavailable: {e}');fund=None
    sig_summary=build_signals(stocks,ind_rank,theme_rk,rotation_rk,inst_streaks,stock_hist,target,tech_hist,fund)
    payload={'generated_at':now.isoformat(),'trade_date':target,'source':'TWSE official RWD + OpenAPI','data_status':{'state':'current','checked_at':now.isoformat(),'message':'已取得當日官方收盤資料'},'market':{**market,'turnover_billion':market['turnover']/1e8,'index':index},'trend':trend,'watchlist':watch,'gainers':gainers,'losers':losers,'active':active,'stocks':volume_top,'etf_count':len(etfs),'etf_active':etf_active,'etf_gainers':etf_gainers,'etf_losers':etf_losers,'positive2_count':len(positive2),'positive2_rank':positive2_rank,'positive2_active':positive2_active,'industry_rank':ind_rank,'rotation':rotation_rk,'key_levels':build_key_levels(index,target),'group_rank':build_group_rank(stocks,stock_hist),'inst_switch':build_inst_switch(target),'sectors_up':sorted(sectors,key=lambda x:x['pct'],reverse=True)[:8],'sectors_down':sorted(sectors,key=lambda x:x['pct'])[:8],'margin':margin,'institutional':institutional,'institutional_streaks':inst_streaks,'inst_flow':build_inst_flow(stocks,inst_rows,target),'theme_rank':theme_rk,'quotes':build_quotes(stocks,inst_rows,stock_hist),'signals':sig_summary,'tech':build_tech_card(index,target,sig_summary.get('today',[])),'fundamentals':fund,'exdiv':_exdiv_cache.get(target) if _exdiv_ok(target) else None,'prediction':pred,'news':news,'notes':['ETF 排行使用 TWSE 官方基金基本資料與上市日成交資料交叉整理。','正2排行以槓桿型 ETF 中的單日正向兩倍商品分類；槓桿／反向 ETF 是以單日報酬目標設計，長期累積報酬不等於指數累積報酬的簡單兩倍。','趨勢思考為規則式市場統計，不是買賣訊號，也不是投資建議。']}; DATA_DIR.mkdir(parents=True,exist_ok=True); LATEST_PATH.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8'); print(f"Updated {target}: {len(stocks)} securities, {len(etfs)} ETFs, {len(positive2)} positive-2 ETFs, trend={trend['label']}({trend['score']})"); return 0

if __name__=='__main__':sys.exit(main())
