#!/usr/bin/env python3
"""Market radar v2 - fast, dependency-free macro/market snapshot + regime score.

Design notes
  * stdlib only (runs on the Windows box AND on a GitHub Actions runner)
  * threaded fetch, short timeouts, per-host transport preference
  * FRED: ONE request for ~12 series (multi-id returns a zip), then
    last-non-null extraction per column -> resilient to holiday gaps
  * prices: Yahoo chart API; FRED: fredgraph.csv; calendar: ForexFactory json;
    FOMC dates: federalreserve.gov calendar page (parsed, never hardcoded)

Usage
  python radar.py                 # print dashboard, write snapshot.json
  RADAR_PROXY=off python radar.py # no proxy (e.g. GitHub Actions / US runner)
"""
import io
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

UA = {"User-Agent": "Mozilla/5.0"}
PROXY = os.environ.get("RADAR_PROXY", "http://127.0.0.1:1235")
if PROXY.lower() in ("off", "", "none"):
    PROXY = None

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

TICKERS = {
    "spx": "^GSPC", "ndx": "^NDX", "rut": "^RUT", "dji": "^DJI",
    "vix": "^VIX", "vix3m": "^VIX3M", "move": "^MOVE",
    "dxy": "DX-Y.NYB", "wti": "CL=F", "brent": "BZ=F",
    "gold": "GC=F", "copper": "HG=F",
    "us5y": "^FVX", "us10y": "^TNX", "us30y": "^TYX",
    "hyg": "HYG", "lqd": "LQD", "tlt": "TLT",
    "spy": "SPY", "rsp": "RSP", "iwm": "IWM",
    "smh": "SMH", "xle": "XLE", "xlf": "XLF", "xlu": "XLU", "xlp": "XLP",
    "gld": "GLD", "uso": "USO",
}

FRED_SERIES = ["DGS2", "DGS10", "DGS30", "DFII10", "T10Y2Y", "T10Y3M",
               "BAMLH0A0HYM2", "BAMLC0A0CM", "VIXCLS", "DCOILWTICO",
               "DTWEXBGS", "ICSA", "UNRATE", "CPIAUCSL", "T5YIE"]

ERRORS = []


def _open(url, use_proxy, timeout=9, headers=None):
    handler = urllib.request.ProxyHandler(
        {"http": PROXY, "https": PROXY} if use_proxy and PROXY else {})
    opener = urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=CTX))
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with opener.open(req, timeout=timeout) as r:
        return r.read()



def _curl(url, use_proxy, timeout=35):
    """Last-resort transport.

    Some WAFs (FRED behind theirs) stall urllib from cloud IPs and reject
    HTTP/2 via curl; plain HTTP/1.1 with curl's own UA is what survives.
    """
    import shutil
    import subprocess
    exe = shutil.which("curl")
    if not exe:
        raise RuntimeError("curl not available")
    variants = ([], ["-A", "Mozilla/5.0", "--http1.1"])
    last = None
    for extra in variants:
        cmd = [exe, "-sS", "--http1.1", "--max-time", str(timeout)] + extra
        if use_proxy and PROXY:
            cmd += ["-x", PROXY]
        cmd.append(url)
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=timeout + 10)
            if out.returncode == 0 and out.stdout:
                return out.stdout
            last = RuntimeError(out.stderr.decode("utf-8", "replace")[:120])
        except Exception as e:  # noqa: BLE001
            last = e
    raise last or RuntimeError("curl failed")

def fetch(url, proxy_first=True, tries=2, timeout=9, headers=None, prefer_curl=False):
    if prefer_curl:  # 某些 CDN 只对 curl 友好（FRED 的 WAF 就是）
        for use_proxy in ((True, False) if proxy_first else (False, True)):
            if use_proxy and not PROXY:
                continue
            try:
                return _curl(url, use_proxy, timeout=max(timeout, 25))
            except Exception as e:  # noqa: BLE001
                last = e
    mode = proxy_first
    for _ in range(tries):
        try:
            return _open(url, mode, timeout, headers)
        except Exception as e:  # noqa: BLE001
            last = e
            mode = not mode
    # urllib 全军覆没 -> 试 curl（云 IP 上 FRED 这类 CDN 经常只对 curl 友好）
    for use_proxy in ((True, False) if proxy_first else (False, True)):
        if use_proxy and not PROXY:
            continue
        try:
            data = _curl(url, use_proxy)
            LOG.append(("ok", "curl" + ("+proxy" if use_proxy else ""), url))
            return data
        except Exception as e:  # noqa: BLE001
            last = e
    ERRORS.append(f"{url.split('/')[2]}: {str(last)[:60]}")
    return None


# ---------------------------------------------------------------- prices
def yahoo(sym, rng="2y"):
    raw = None
    path = f"v8/finance/chart/{urllib.parse.quote(sym, safe='')}?range={rng}&interval=1d"
    for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
        raw = fetch(f"https://{host}/{path}", proxy_first=True, tries=3)
        if raw:
            break
    if not raw:
        return sym, None
    try:
        res = json.loads(raw)["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        ts = res.get("timestamp") or []
        rows = [(t, c) for t, c in zip(ts, q.get("close", [])) if c is not None]
        closes = [c for _, c in rows]
        dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d") for t, _ in rows]
        meta = res.get("meta", {})
        return sym, {"closes": closes, "dates": dates,
                     "last": meta.get("regularMarketPrice") or (closes[-1] if closes else None)}
    except Exception:  # noqa: BLE001
        return sym, None


def pct_ret(closes, n):
    if not closes or len(closes) <= n:
        return None
    return round((closes[-1] / closes[-1 - n] - 1) * 100, 2)


def sma(closes, n):
    return sum(closes[-n:]) / n if len(closes) >= n else None


def load_prices():
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = dict(ex.map(lambda kv: (kv[0], yahoo(kv[1])[1]), TICKERS.items()))
    out = {}
    for key, d in res.items():
        if not d or not d["closes"]:
            ERRORS.append(f"price missing: {TICKERS[key]}")
            continue
        c = d["closes"]
        s50, s200 = sma(c, 50), sma(c, 200)
        out[key] = {
            "symbol": TICKERS[key],
            "last": round(d["last"], 3) if d["last"] else None,
            "d1": pct_ret(c, 1), "m1": pct_ret(c, 21), "m3": pct_ret(c, 63),
            "vs50": round((c[-1] / s50 - 1) * 100, 2) if s50 else None,
            "vs200": round((c[-1] / s200 - 1) * 100, 2) if s200 else None,
            "off_52wh": round((c[-1] / max(c) - 1) * 100, 2),
            "series": c[-520:],
            "dates": (d.get("dates") or [])[-520:],
        }
    return out


# ------------------------------------------------------------------ fred
def _parse_fred_frames(raw):
    """multi-series FRED response = zip of csvs; single-series = one csv."""
    frames = []
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        frames = [z.read(n).decode("utf-8", "replace") for n in z.namelist()
                  if n.lower().endswith(".csv")]
    except zipfile.BadZipFile:
        frames = [raw.decode("utf-8", "replace")]
    cols = {}
    for text in frames:
        rows = text.strip().splitlines()
        if not rows:
            continue
        head = rows[0].split(",")
        for line in rows[1:]:
            parts = line.split(",")
            if len(parts) != len(head):
                continue
            for h, v in zip(head[1:], parts[1:]):
                try:
                    cols.setdefault(h, []).append((parts[0], float(v)))
                except ValueError:
                    pass
    out = {}
    for h, series in cols.items():
        if not series:
            continue
        vals = [v for _, v in series]
        out[h] = {
            "src": "fred",
            "series": [[d, v] for d, v in series[-260:]],
            "asof": series[-1][0],
            "last": vals[-1],
            "d1_chg": round(vals[-1] - vals[-2], 4) if len(vals) > 1 else None,
            "m1_chg": round(vals[-1] - vals[-22], 4) if len(vals) > 22 else None,
            "min_1y": round(min(vals[-260:]), 3),
            "max_1y": round(max(vals[-260:]), 3),
        }
    return out


def load_fred():
    """One multi-series request first; per-series fallback if FRED throttles us."""
    url = ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + ",".join(FRED_SERIES))
    out = {}
    raw = fetch(url, proxy_first=False, tries=2, timeout=20, prefer_curl=True)
    if raw:
        out = _parse_fred_frames(raw)
    missing = [s for s in FRED_SERIES if s not in out]
    if missing:
        def one(sid):
            r = fetch(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}",
                      proxy_first=False, tries=1, timeout=12, prefer_curl=True)
            if not r:
                return {}
            return _parse_fred_frames(r)
        with ThreadPoolExecutor(max_workers=4) as ex:
            for part in ex.map(one, missing[:12]):
                out.update(part)
        ERRORS.append(f"fred fallback used for {len(missing)} series"
                      if len(out) > len(FRED_SERIES) - len(missing) else
                      f"fred incomplete ({len(missing)} series missing)")
    # 财政部官网兜底：FRED 在某些云 IP 上不可达
    need = [k for k in ("DGS2", "DGS10", "DGS30", "DFII10", "T10Y2Y") if k not in out]
    if need:
        try:
            tb = load_treasury()
            filled = [k for k in need if k in tb]
            for k in filled:
                out[k] = tb[k]
            if filled:
                ERRORS.append("treasury.gov filled: " + ",".join(filled))
        except Exception as e:  # noqa: BLE001
            ERRORS.append(f"treasury fallback failed: {type(e).__name__}")
    _cache_save(out)
    return _cache_fill(out)

# ------------------------------------------------- treasury (FRED fallback)
def _series_from_pairs(pairs, src="treasury"):
    """pairs: [(date_str, value)] -> same shape as a FRED entry."""
    pairs = [(d, v) for d, v in pairs if v is not None]
    if not pairs:
        return None
    pairs.sort(key=lambda x: x[0])
    vals = [v for _, v in pairs]
    return {
        "src": src,
        "asof": pairs[-1][0],
        "last": vals[-1],
        "d1_chg": round(vals[-1] - vals[-2], 4) if len(vals) > 1 else None,
        "m1_chg": round(vals[-1] - vals[-22], 4) if len(vals) > 22 else None,
        "min_1y": round(min(vals[-260:]), 3),
        "max_1y": round(max(vals[-260:]), 3),
    }


def load_treasury():
    """home.treasury.gov daily yield CSVs (nominal + real).

    Independent of FRED, which is unreachable from some cloud IPs.
    Supplies the whole rates block: 2Y/10Y/30Y, real 10Y, 2s10s."""
    year = datetime.now(timezone.utc).year

    def csv(kind):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/"
               f"interest-rates/daily-treasury-rates.csv/{year}/all?type={kind}"
               f"&field_tdr_date_value={year}&_format=csv")
        raw = fetch(url, proxy_first=False, tries=2, timeout=25)
        return raw.decode("utf-8", "replace") if raw else None

    def parse(text, colmap):
        if not text:
            return {}
        rows = [r for r in text.strip().splitlines() if r.strip()]
        if len(rows) < 3:
            return {}
        head = [h.strip().strip('"') for h in rows[0].split(',')]
        idx = {h: head.index(h) for h in colmap if h in head}
        cols = {colmap[h]: [] for h in idx}
        for line in rows[1:]:
            parts = [c.strip().strip('"') for c in line.split(',')]
            if len(parts) < len(head):
                continue
            try:
                d = datetime.strptime(parts[0], "%m/%d/%Y").strftime("%Y-%m-%d")
            except ValueError:
                continue
            for h, dst in colmap.items():
                if h in idx:
                    try:
                        cols[dst].append((d, float(parts[idx[h]])))
                    except (ValueError, IndexError):
                        pass
        return cols

    out = {}
    out.update(parse(csv("daily_treasury_yield_curve"),
                     {"2 Yr": "DGS2", "10 Yr": "DGS10", "30 Yr": "DGS30"}))
    out.update(parse(csv("daily_treasury_real_yield_curve"), {"10 YR": "DFII10"}))

    res = {k: _series_from_pairs(v) for k, v in out.items()}
    res = {k: v for k, v in res.items() if v}
    if "DGS10" in res and "DGS2" in res:
        spread = dict(res["DGS10"])
        spread["last"] = round(res["DGS10"]["last"] - res["DGS2"]["last"], 3)
        spread["min_1y"], spread["max_1y"] = None, None  # 派生值不继承单腿区间
        res["T10Y2Y"] = spread
    return res

# --------------------------------------------------------------- cache
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
CACHE_FILE = os.path.join(CACHE_DIR, "fred.json")


def _cache_load():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


def _cache_save(fred):
    if os.environ.get("RADAR_CACHE", "").lower() in ("off", "0", "no"):
        return  # 本地试跑不要覆盖云端台账里的缓存
    """Persist last-good values so a dead source degrades to stale, not to a hole."""
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        merged = _cache_load()
        for k, v in fred.items():
            if isinstance(v, dict) and v.get("src") == "fred":
                merged[k] = v
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=1)
    except Exception as e:  # noqa: BLE001
        ERRORS.append(f"cache write: {type(e).__name__}")


def _cache_fill(fred):
    used = []
    for k, v in _cache_load().items():
        if k not in fred and isinstance(v, dict) and v.get("last") is not None:
            item = dict(v)
            item["src"] = "cache"
            fred[k] = item
            used.append(k + "(" + str(v.get("asof")) + ")")
    if used:
        ERRORS.append("cache filled: " + ", ".join(sorted(used)[:6]))
    return fred
# -------------------------------------------------------------- calendar
def load_calendar(days=21):
    """TradingView economic calendar (free, JSON, importance 1=high 0=med -1=low)."""
    now = datetime.now(timezone.utc)
    frm = now.strftime("%Y-%m-%dT00:00:00.000Z")
    to = (now + timedelta(days=days)).strftime("%Y-%m-%dT00:00:00.000Z")
    url = (f"https://economic-calendar.tradingview.com/events?from={frm}&to={to}&countries=US")
    raw = fetch(url, proxy_first=True, tries=3,
                headers={"Origin": "https://www.tradingview.com",
                         "Referer": "https://www.tradingview.com/"})
    if not raw:
        return []
    out = []
    try:
        for e in json.loads(raw).get("result", []):
            imp = e.get("importance")
            if imp is None or imp < 0:
                continue
            out.append({
                "utc": e.get("date", ""),
                "impact": {1: "HIGH", 0: "MED"}.get(imp, "MED"),
                "title": e.get("title", ""),
                "period": e.get("period") or e.get("referencePeriod") or "",
                "forecast": e.get("forecast"), "previous": e.get("previous"),
                "actual": e.get("actual"), "src": e.get("source", ""),
            })
    except Exception as e:  # noqa: BLE001
        ERRORS.append(f"calendar: {e}")
    out.sort(key=lambda x: x["utc"])
    return out


def load_fomc():
    raw = fetch("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                proxy_first=False, tries=3)
    if not raw:
        return []
    html = raw.decode("utf-8", "replace")
    out = []
    for ym in re.finditer(r'<h4><a id="\d+">(\d{4}) FOMC Meetings</a></h4>(.*?)(?=<h4><a id="\d+">\d{4} FOMC|<footer)', html, re.S):
        year, block = ym.group(1), ym.group(2)
        for mm in re.finditer(r'fomc-meeting__month[^>]*>\s*<strong>(\w+)</strong>.*?fomc-meeting__date[^>]*>\s*([\d\-\*]+)', block, re.S):
            day = mm.group(2).replace("*", "").split("-")[-1]
            try:
                dt = datetime.strptime(f"{year} {mm.group(1)} {day}", "%Y %B %d")
                out.append(dt.strftime("%Y-%m-%d"))
            except ValueError:
                pass
    year_now = datetime.now().year
    return sorted({d for d in out if int(d[:4]) >= year_now})


# --------------------------------------------------------------- signals
def score(px, fr):
    def gp(k, f="last"):
        return px.get(k, {}).get(f)

    def gf(k, f="last"):
        return fr.get(k, {}).get(f)

    comp = {}
    # 1 trend
    s = 0
    spx = gp("spx", "vs200")
    if spx is not None:
        s += 1 if spx > 2 else (-1 if spx > -2 else -2)
    sp50 = gp("spx", "vs50")
    if sp50 is not None:
        s += 1 if sp50 > 0 else -1
    ndx = gp("ndx", "vs200")
    if ndx is not None and ndx < 0:
        s -= 1
    comp["trend"] = max(-3, min(3, s))

    # 2 volatility / risk appetite
    s = 0
    vix = gp("vix")
    vix3 = gp("vix3m")
    if vix is not None:
        s += 1 if vix < 16 else (0 if vix < 20 else (-1 if vix < 26 else -2))
    if vix and vix3:
        ratio = vix / vix3
        s += 1 if ratio < 0.92 else (-1 if ratio > 1.0 else 0)
    move = gp("move")
    if move is not None and move > 110:
        s -= 1
    comp["vol"] = max(-3, min(3, s))

    # 3 credit
    s = 0
    hy = gf("BAMLH0A0HYM2")
    if hy is not None:
        s += 1 if hy < 3.2 else (0 if hy < 3.5 else (-1 if hy < 4.5 else -2))
    hychg = fr.get("BAMLH0A0HYM2", {}).get("m1_chg")
    if hychg is not None:
        s += -1 if hychg > 0.2 else (1 if hychg < -0.1 else 0)
    comp["credit"] = max(-3, min(3, s))

    # 4 rates
    s = 0
    y10 = gf("DGS10")
    if y10 is not None:
        s += 1 if y10 < 4.0 else (0 if y10 < 4.5 else (-1 if y10 < 5.0 else -2))
    y10chg = fr.get("DGS10", {}).get("m1_chg")
    if y10chg is not None:
        s += -1 if y10chg > 0.25 else (1 if y10chg < -0.2 else 0)
    real = gf("DFII10")
    if real is not None and real > 2.0:
        s -= 1
    comp["rates"] = max(-3, min(3, s))

    # 5 dollar / commodities
    s = 0
    dxy = gp("dxy", "m1")
    if dxy is not None:
        s += -1 if dxy > 1.5 else (1 if dxy < -1.5 else 0)
    wti = gp("wti", "m1")
    if wti is not None and wti < -10:
        s += 1  # oil collapse = disinflation tailwind, mild plus
    cu = gp("copper", "m1")
    if cu is not None:
        s += 1 if cu > 3 else (-1 if cu < -5 else 0)
    comp["dollar_cmdty"] = max(-3, min(3, s))

    # 6 breadth
    s = 0
    if px.get("rsp") and px.get("spy"):
        r = pct_ret(px["rsp"]["series"], 21)
        p = pct_ret(px["spy"]["series"], 21)
        if r is not None and p is not None:
            s += 1 if r - p > 0.5 else (-1 if r - p < -1.5 else 0)
    if px.get("iwm", {}).get("vs200") is not None and px["iwm"]["vs200"] < -3:
        s -= 1
    comp["breadth"] = max(-3, min(3, s))

    total = sum(comp.values())
    lo, hi = -18, 18
    sc = round((total - lo) / (hi - lo) * 10, 1)
    if sc >= 7:
        label = "RISK-ON (expansion, add risk on pullbacks)"
    elif sc >= 5.5:
        label = "CONSTRUCTIVE (uptrend intact, mild caution)"
    elif sc >= 4:
        label = "NEUTRAL / CHOPPY (range, be selective)"
    elif sc >= 2.5:
        label = "DEFENSIVE (late-cycle, trim leverage, raise quality)"
    else:
        label = "RISK-OFF (capital preservation, hedge)"
    return {"components": comp, "raw": total, "score": sc, "regime": label}


def main():
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=4) as ex:
        f_px = ex.submit(load_prices)
        f_fr = ex.submit(load_fred)
        f_cal = ex.submit(load_calendar)
        f_fomc = ex.submit(load_fomc)
        px, fr, cal, fomc = f_px.result(), f_fr.result(), f_cal.result(), f_fomc.result()

    sc = score(px, fr)
    snap = {"asof_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "proxy": PROXY, "prices": px, "fred": fr, "calendar": cal,
            "fomc_dates": fomc, "regime": sc, "errors": sorted(set(ERRORS)),
            "elapsed_s": round(time.time() - t0, 1)}

    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "snapshot.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=1)

    P, F = px, fr

    def p(k, f="last"):
        return P.get(k, {}).get(f)

    def fr_(k, f="last"):
        return F.get(k, {}).get(f)

    print(f"== SNAPSHOT {snap['asof_utc']}  (fetch {snap['elapsed_s']}s, proxy={PROXY})")
    print(f"{'':8s}{'last':>11}{'d1%':>8}{'1m%':>8}{'3m%':>8}{'vs50d%':>9}{'vs200d%':>9}{'off52wH%':>10}")
    for k in ["spx", "ndx", "rut", "dji", "vix", "vix3m", "move", "dxy",
              "wti", "gold", "copper", "us5y", "us10y", "us30y"]:
        if k in P:
            v = P[k]
            print(f"{k:8s}{v['last']:>11}{v['d1']:>8}{v['m1']:>8}{v['m3']:>8}"
                  f"{v['vs50']:>9}{v['vs200']:>9}{v['off_52wh']:>10}")
    print("-- FRED")
    for k in ["DGS2", "DGS10", "DFII10", "T10Y2Y", "T10Y3M", "BAMLH0A0HYM2",
              "BAMLC0A0CM", "VIXCLS", "T5YIE", "UNRATE", "ICSA"]:
        if k in F:
            v = F[k]
            print(f"{k:14s}{v['last']:>9}  asof {v['asof']}  1d {v['d1_chg']}  1m {v['m1_chg']}  1y {v['min_1y']}..{v['max_1y']}")
    print(f"-- REGIME  score {sc['score']}/10 (raw {sc['raw']})  {sc['regime']}")
    print("   " + "  ".join(f"{k}={v:+d}" for k, v in sc["components"].items()))
    print("-- FOMC dates:", ", ".join(fomc[:10]))
    print("-- Calendar (USD high/medium, UTC):")
    for e in cal[:40]:
        print(f"   {e['utc'][:16]}  {e['impact']:5s} {e['title'][:42]:42s} fc={e['forecast']} prev={e['previous']}")
    if snap["errors"]:
        print("-- errors:", "; ".join(snap["errors"][:10]))


if __name__ == "__main__":
    main()