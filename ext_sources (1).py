"""Extra sources for the cloned app (Swing Desk Plus).

 * BSE India through the open-source `bse` package (BseIndiaApi): results calendar, company filings, dividends/splits/bonuses.
   The filings digest follows the idea of the stock-news tool (a watch-list of symbols, noise filtered out) but is written fresh here.
 * nsepython: ONE polite attempt for FII/DII flows and the NSE event list. No retries, no cookie tricks. If NSE refuses a cloud server, it is skipped.
 * PKScreener-style scanners (PKScreener is MIT licensed): a few of its well-known scan ideas, run on the price history we already download.

Everything here is guarded: a failure never stops the daily build. It only shows up in Data health and the Inbox.
"""
import datetime as dt, os, re, threading, time

NOISE = re.compile(r'(trading window|book closure|record date|investor meet|analyst|newspaper|loss of share|duplicate share|certificate under|compliance certificate|reg(ulation)?\.? ?74|reg(ulation)?\.? ?40|intimation of (?:schedule|closure)|\bcopy of)', re.I)
RISK = re.compile(r'\b(fraud\w*|default\w*|insolven\w*|nclt|winding[- ]up|penalt\w*|show[- ]cause|sebi order|search and seizure|raid\w*|resign\w*|auditor|pledge\w*|invocation|fire|shutdown|suspension|downgrad\w*|delay\w*|disruption|cyber|ban(?:ned)?|arrest\w*|investigat\w*)\b', re.I)
GOOD = re.compile(r'\b(order (?:win|received)|bags? order|wins? order|new order|contract awarded|upgrade\w*|dividend declared|buyback|bonus issue)\b', re.I)

def _g(row, *names):
    """Case-insensitive lookup of the first non-empty value among several possible field names."""
    if not isinstance(row, dict): return None
    low = {str(k).lower(): v for k, v in row.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, '', [], {}): return v
    return None

def _shape(o, depth=0):
    if isinstance(o, dict): return '{' + ', '.join(str(k) for k in list(o.keys())[:14]) + '}'
    if isinstance(o, list): return '[%d]' % len(o) + (_shape(o[0], depth + 1) if o and depth < 1 else '')
    return ''

def _as_dt(d): return dt.datetime.combine(d, dt.time())

def _rows(x, key='Table'):
    if isinstance(x, dict):
        x = x.get(key) if isinstance(x.get(key), list) else next((v for v in x.values() if isinstance(v, list)), [])
    return [r for r in (x or []) if isinstance(r, dict)]

def _date_in_row(row, keys, parse):
    v = _g(row, *keys)
    d = parse(v) if v else None
    if d: return d
    for val in row.values():                       # fall back to any date-looking value
        if isinstance(val, str) and re.search(r'\d{4}|\d{1,2}[-/ ][A-Za-z]{3}', val):
            d = parse(val.split('T')[0] if re.match(r'\d{4}-\d{2}-\d{2}T', val) else val)
            if d: return d
    return None

# ------------------------------------------------------------------------------------------ BSE (BseIndiaApi)
class Bse:
    def __init__(self, folder, log=print):
        self.log = log; self.err = []; self.shapes = {}; self.calls = 0; self.fails = 0; self.codes = {}
        from bse import BSE                                     # pip install bse
        os.makedirs(folder, exist_ok=True)
        try: self.b = BSE(download_folder=folder)
        except TypeError: self.b = BSE()
    def close(self):
        try: self.b.exit()
        except Exception: pass
    def _call(self, name, *a, **k):
        self.calls += 1
        try: return getattr(self.b, name)(*a, **k)
        except TypeError:                                       # some versions want plain dates instead of datetimes
            k2 = {kk: (vv.date() if isinstance(vv, dt.datetime) else vv) for kk, vv in k.items()}
            return getattr(self.b, name)(*a, **k2)
    def code(self, sym):
        if sym in self.codes: return self.codes[sym]
        c = None
        try:
            r = self.b.lookup(sym)
            if isinstance(r, dict): c = _g(r, 'bse_code', 'scripcode', 'code')
        except Exception: pass
        if not c:
            try: c = self.b.getScripCode(sym)
            except Exception: c = None
        self.codes[sym] = str(c) if c else None
        return self.codes[sym]
    def results(self, code, today, parse, days=60):
        j = self._call('resultCalendar', from_date=_as_dt(today), to_date=_as_dt(today + dt.timedelta(days=days)), scripcode=code)
        rows = _rows(j) if not isinstance(j, list) else [r for r in j if isinstance(r, dict)]
        if rows and 'results' not in self.shapes: self.shapes['results'] = _shape(rows[0])
        out = []
        for r in rows:
            d = _date_in_row(r, ('meeting_date', 'meetingdate', 'board_meeting_date', 'date', 'dt'), parse)
            if d: out.append({'d': d.isoformat(), 'what': str(_g(r, 'purpose', 'long_name', 'remarks', 'details') or 'Results / board meeting')[:140]})
        return out
    def actions(self, code, today, parse, days=45):
        j = self._call('actions', from_date=_as_dt(today), to_date=_as_dt(today + dt.timedelta(days=days)), scripcode=code, by_date='ex')
        rows = j if isinstance(j, list) else _rows(j)
        rows = [r for r in rows if isinstance(r, dict)]
        if rows and 'actions' not in self.shapes: self.shapes['actions'] = _shape(rows[0])
        out = []
        for r in rows:
            d = _date_in_row(r, ('ex_date', 'exdate', 'ex date'), parse)
            if d and d >= today: out.append({'d': d.isoformat(), 'what': str(_g(r, 'purpose', 'Purpose') or '')[:90]})
        return sorted(out, key=lambda x: x['d'])
    def filings(self, code, today, parse, days=7):
        j = self._call('announcements', page_no=1, from_date=_as_dt(today - dt.timedelta(days=days)), to_date=_as_dt(today), scripcode=code)
        rows = _rows(j, 'Table')
        if rows and 'filings' not in self.shapes: self.shapes['filings'] = _shape(rows[0])
        out = []
        for r in rows[:25]:
            sub = str(_g(r, 'NEWSSUB', 'HEADLINE', 'SUBJECT', 'NEWS_SUB') or '').strip()
            if not sub or NOISE.search(sub): continue
            d = _date_in_row(r, ('NEWS_DT', 'DissemDT', 'DT_TM', 'News_submission_dt'), parse)
            att = _g(r, 'ATTACHMENTNAME')
            tag = 'risk' if RISK.search(sub) else 'good' if GOOD.search(sub) else ''
            out.append({'d': d.isoformat() if d else '', 't': sub[:150], 'cat': str(_g(r, 'CATEGORYNAME', 'CATEGORY', 'SUBCATNAME') or '')[:40], 'k': tag,
                        'u': ('https://www.bseindia.com/xml-data/corpfiling/AttachLive/' + str(att)) if att else ''})
        return out

def apply_bse(ideas, vetoed, today, helpers, folder, log=print, max_ideas=40, budget_s=420):
    """For the day's ideas: official results date, last week's filings, upcoming ex-dates. Returns (ideas kept, info)."""
    info = {'ok': 0, 'tried': 0, 'errors': [], 'shape': '', 'risk': 0, 'note': ''}
    parse, ev_from_date, in_season = helpers['parse'], helpers['ev_from_date'], helpers['in_season']
    try: B = Bse(folder, log)
    except Exception as e:
        info['note'] = 'Could not start the BSE library (%s)' % str(e)[:80]; info['errors'].append(info['note']); return ideas, info
    t0 = time.time(); keep = []; consecutive = 0; dead = False
    try:
        for n, i in enumerate(ideas):
            if dead or n >= max_ideas or time.time() - t0 > budget_s: keep.append(i); continue
            info['tried'] += 1; sym = i['t']
            try:
                code = B.code(sym)
                if not code: raise RuntimeError('no BSE code for ' + sym)
                res = B.results(code, today, parse)
                try: fil = B.filings(code, today, parse)
                except Exception as e: fil = None; info['errors'].append('filings %s: %s' % (sym, str(e)[:60]))
                try: act = B.actions(code, today, parse)
                except Exception as e: act = None; info['errors'].append('actions %s: %s' % (sym, str(e)[:60]))
                info['ok'] += 1; consecutive = 0
            except Exception as e:
                info['errors'].append('%s: %s' % (sym, str(e)[:80])); consecutive += 1
                if consecutive >= 4 and info['ok'] == 0: dead = True
                keep.append(i); time.sleep(0.4); continue
            # --- results date (official source: beats headline guesses)
            nxt = None
            for r in sorted(res, key=lambda x: x['d']):
                d = dt.date.fromisoformat(r['d'])
                if d >= today - dt.timedelta(days=1): nxt = (d, r); break
            ev = None
            if nxt: ev = ev_from_date(nxt[0], today, i['wk'], 'bse', 'BSE')
            elif in_season(today): ev = {'lvl': 'warn', 'src': 'bse', 'season': True, 'text': 'BSE lists no results date yet, but it is results season. Companies announce the date only about a week ahead, so check before acting.'}
            else: ev = {'lvl': 'none', 'src': 'bse', 'text': 'BSE lists no results date in the next 60 days.'}
            if ev['lvl'] == 'veto':
                if not any(v['t'] == sym for v in vetoed): vetoed.append({'t': sym, 'n': i['n'], 'why': ev['text']})
                time.sleep(0.4); continue
            i['ev'] = ev
            if ev['lvl'] == 'warn' and i['tier'] == 1 and not ev.get('season'): i['tier'] = 2
            # --- filings of the last 7 days
            if fil:
                i['bse'] = fil[:5]
                risky = [f for f in fil if f['k'] == 'risk']
                if risky:
                    info['risk'] += 1; i['bad'].append('BSE filing: ' + risky[0]['t'][:48])
                    if i['tier'] == 1 and any(f['d'] >= (today - dt.timedelta(days=3)).isoformat() for f in risky): i['tier'] = 2
                if any(f['k'] == 'good' for f in fil): i['chk'].append('Positive BSE filing this week')
            # --- upcoming ex-dates (dividend, split, bonus)
            if act:
                a = act[0]; days = (dt.date.fromisoformat(a['d']) - today).days
                low = a['what'].lower()
                note = 'Ex-date %s (in %d days): %s.' % (dt.date.fromisoformat(a['d']).strftime('%d %b'), days, a['what'] or 'corporate action')
                if ('split' in low or 'bonus' in low) and days <= 10: i['bad'].append('Split/bonus ex-date in %d days' % days); note += ' Prices are adjusted on that day, so the chart will look different.'
                i['act'] = note
            time.sleep(0.4)
            keep.append(i)
    finally:
        B.close()
    info['shape'] = ' | '.join('%s %s' % (k, v) for k, v in B.shapes.items())[:380]
    info['note'] = 'Checked %d of %d ideas on BSE' % (info['ok'], info['tried']) if info['tried'] else 'No ideas today, nothing to look up'
    return keep, info

# ------------------------------------------------------------------------------------------ nsepython (one polite attempt)
def _with_timeout(fn, secs):
    box = {}
    def run():
        try: box['v'] = fn()
        except Exception as e: box['e'] = e
    t = threading.Thread(target=run, daemon=True); t.start(); t.join(secs)
    if t.is_alive(): raise RuntimeError('timed out after %ds' % secs)
    if 'e' in box: raise box['e']
    return box.get('v')

def _records(x):
    if x is None: return []
    if hasattr(x, 'to_dict'):
        try: return x.to_dict('records')
        except Exception: return []
    return [r for r in x if isinstance(r, dict)] if isinstance(x, list) else []

def nse_extras(parse, log=print):
    """Returns (flows or None, events dict or None, note). A single try for each; nothing is retried."""
    try:
        try: import nsepythonserver as npy
        except ImportError: import nsepython as npy
    except Exception as e: return None, None, 'nsepython is not installed (%s)' % str(e)[:50]
    flows = events = None; notes = []
    try:
        rows = _records(_with_timeout(lambda: npy.nse_fiidii(), 45)); out = {}
        for r in rows:
            cat = str(_g(r, 'category') or '').upper()
            try: net = float(str(_g(r, 'netValue', 'net') or '').replace(',', ''))
            except Exception: continue
            if cat.startswith('FII'): out['fii'] = net
            elif cat.startswith('DII'): out['dii'] = net
            out['date'] = str(_g(r, 'date') or '')
        flows = out if ('fii' in out or 'dii' in out) else None
        notes.append('FII/DII ' + ('read' if flows else 'empty'))
    except Exception as e: notes.append('FII/DII failed: ' + str(e)[:60])
    try:
        rows = _records(_with_timeout(lambda: npy.nse_events(), 45)); ev = {}
        for r in rows:
            sym = str(_g(r, 'symbol') or '').strip().upper(); d = _date_in_row(r, ('date', 'bm_date', 'boardMeetingDate'), parse)
            if not sym or not d: continue
            what = ' '.join(str(_g(r, k) or '') for k in ('purpose', 'bm_purpose', 'bm_desc', 'desc'))
            ev.setdefault(sym, []).append({'d': d.isoformat(), 'res': 'result' in what.lower(), 'what': what.strip()[:140]})
        events = ev or None
        notes.append('event list: %d companies' % len(ev) if ev else 'event list empty')
    except Exception as e: notes.append('event list failed: ' + str(e)[:60])
    return flows, events, '; '.join(notes)

# ------------------------------------------------------------------------------------------ PKScreener-style scanners
def _sma(a, n, end=None):
    end = len(a) if end is None else end
    return sum(a[end - n:end]) / n if end >= n else None
def _ema(a, n):
    k = 2 / (n + 1); out = [a[0]]
    for x in a[1:]: out.append(out[-1] + k * (x - out[-1]))
    return out
def _rsi(c, n=14):
    if len(c) < n + 2: return None
    g = l = 0.0
    for k in range(1, n + 1):
        d = c[k] - c[k - 1]; g += max(d, 0); l += max(-d, 0)
    g /= n; l /= n
    for k in range(n + 1, len(c)):
        d = c[k] - c[k - 1]; g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)

def scan_one(b):
    """Names of the scans this stock passes today. b has lists o,h,l,c,v (oldest first)."""
    c, h, lo, v = b['c'], b['h'], b['l'], b['v']; n = len(c); hits = []
    if n < 60 or c[-1] <= 0: return hits
    avg_tv = sum(c[-k] * v[-k] for k in range(1, 21)) / 20
    if avg_tv < 3e7: return hits                                   # skip thin stocks (under about 3 crore traded a day)
    va20 = sum(v[-21:-1]) / 20 or 1
    trend = False
    if n >= 230:
        s50, s150, s200, s200_ago = _sma(c, 50), _sma(c, 150), _sma(c, 200), _sma(c, 200, n - 20)
        hi52, lo52 = max(h[-250:]), min(lo[-250:])
        trend = c[-1] > s150 > s200 and s200 > s200_ago and c[-1] > s50 > s150 and c[-1] >= 1.3 * lo52 and c[-1] >= 0.75 * hi52
        if trend: hits.append('Minervini trend template')
        if c[-1] >= max(c[-251:-1]) and v[-1] >= 1.5 * va20: hits.append('Fresh 52-week high on volume')
    rng = [h[-k] - lo[-k] for k in range(1, 42)]
    if trend and sum(rng[:5]) / 5 < 0.7 * (sum(rng[20:41]) / 21) and sum(v[-5:]) / 5 < sum(v[-50:]) / 50 and c[-1] >= 0.92 * max(h[-50:]): hits.append('VCP-style tightening')
    if rng[0] < min(rng[1:4]) and c[-1] >= 0.95 * max(h[-20:]): hits.append('NR4 near 20-day high')
    pre_hi, pre_lo = max(h[-16:-1]), min(lo[-16:-1])
    if pre_lo > 0 and (pre_hi - pre_lo) / pre_lo <= 0.08 and c[-1] > pre_hi and v[-1] >= 1.3 * va20: hits.append('Breakout from a tight 3-week range')
    e12, e26 = _ema(c[-120:], 12), _ema(c[-120:], 26); macd = [a - b2 for a, b2 in zip(e12, e26)]; sig = _ema(macd, 9)
    hist = [m - s for m, s in zip(macd, sig)]; rs = _rsi(c[-120:])
    if len(hist) > 2 and hist[-2] <= 0 < hist[-1] and rs and 50 <= rs <= 70: hits.append('MACD cross with RSI 50-70')
    return hits

def pk_scans(bars, uni, idea_syms, log=print, top=15):
    """Runs the scans over every downloaded stock. Returns (radar list for stocks that are not already ideas, hits by symbol, counts by scan)."""
    by_sym = {}; counts = {}
    for sym, b in bars.items():
        try: hs = scan_one(b)
        except Exception: continue
        if hs:
            by_sym[sym] = hs
            for x in hs: counts[x] = counts.get(x, 0) + 1
    radar = []
    for sym, hs in by_sym.items():
        if sym in idea_syms: continue
        b = bars[sym]; chg = (b['c'][-1] / b['c'][-2] - 1) * 100 if len(b['c']) > 1 and b['c'][-2] else 0
        radar.append({'t': sym, 'n': (uni.get(sym) or {}).get('name', sym), 'sec': (uni.get(sym) or {}).get('sec', ''), 'hits': hs, 'px': round(b['c'][-1], 2), 'chg': round(chg, 1)})
    radar.sort(key=lambda r: (-len(r['hits']), -r['chg']))
    return radar[:top], by_sym, counts

def radar_list(bars, uni, by_sym, idea_syms, notes, near=None, top=15):
    near = near or {}
    """Scanner hits that did not become suggestions, each with the reason it was held back."""
    radar = []
    for sym, hs in by_sym.items():
        if sym in idea_syms or sym not in bars: continue
        b = bars[sym]; chg = (b['c'][-1] / b['c'][-2] - 1) * 100 if len(b['c']) > 1 and b['c'][-2] else 0
        radar.append({'t': sym, 'n': (uni.get(sym) or {}).get('name', sym), 'sec': (uni.get(sym) or {}).get('sec', ''), 'hits': hs, 'px': round(b['c'][-1], 2), 'chg': round(chg, 1), 'why': notes.get(sym) or 'Needs more history or has no entry plan', 'near': sym in near})
    radar.sort(key=lambda r: (near.get(r['t'], 9), -len(r['hits']), -r['chg']))
    return radar[:top]
