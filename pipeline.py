#!/usr/bin/env python3
"""Pipeline orchestrator: guard -> radar -> report -> LLM -> deliver -> archive.

Modes
  am   北京 07:00 早报（隔夜美股收盘 + 未来两周日历）
  pre  美东 08:00 盘前（开盘前 1h，含盘后/隔夜消息面与当日事件）
  auto 由当前时间自动判定（GitHub Actions 用这个：cron 多触发，守卫决定跑不跑）
  now  跳过守卫与休市判断，强制跑（本地调试用）

Exit codes: 0 ran, 3 skipped by guard (workflow treats as success).

Guards are deliberately conservative - a wrong "skip" costs one brief, a wrong
"run" spams both channels at 2am.
"""
import json
import os
import re
import sys
import time
import traceback
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CST = timezone(timedelta(hours=8))

# Windows has no IANA tz database; prefer zoneinfo, fall back to the US DST rule.
try:
    from zoneinfo import ZoneInfo
    ET_ZONE = ZoneInfo("America/New_York")
except Exception:  # noqa: BLE001
    ET_ZONE = None


# ------------------------------------------------------------------- clocks
def _nth_weekday(year, month, weekday, n):
    """weekday: 0=Mon .. 6=Sun; n: 1-based (negative = from end)."""
    d = date(year, month, 1)
    if n > 0:
        off = (weekday - d.weekday()) % 7
        return d + timedelta(days=off + 7 * (n - 1))
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    off = (d.weekday() - weekday) % 7
    return d - timedelta(days=off + 7 * (-n - 1))


def _easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _observed(d):
    """Sat -> Fri before, Sun -> Mon after (US federal rule)."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def nyse_holidays(year):
    days = {
        _observed(date(year, 1, 1)),          # New Year
        _nth_weekday(year, 1, 0, 3),          # MLK
        _nth_weekday(year, 2, 0, 3),          # Presidents
        _easter(year) - timedelta(days=2),    # Good Friday
        _nth_weekday(year, 5, 0, -1),         # Memorial
        _observed(date(year, 6, 19)),         # Juneteenth
        _observed(date(year, 7, 4)),          # Independence
        _nth_weekday(year, 9, 0, 1),          # Labor
        _nth_weekday(year, 11, 3, 4),         # Thanksgiving
        _observed(date(year, 12, 25)),        # Christmas
    }
    return {d.isoformat() for d in days}


def is_trading_day(d):
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in nyse_holidays(d.year)


def ny_now():
    if ET_ZONE is not None:
        return datetime.now(timezone.utc).astimezone(ET_ZONE)
    utc = datetime.now(timezone.utc)
    y = utc.year
    dst = _nth_weekday(y, 3, 6, 2) <= utc.date() < _nth_weekday(y, 11, 6, 1)
    return utc.astimezone(timezone(timedelta(hours=-4 if dst else -5)))


# ------------------------------------------------------------------- guards
AM_WINDOW = (7, 0, 11, 0)     # 北京 07:00-11:00（晚到也算，靠归档去重防重复）
PRE_WINDOW = (7, 40, 9, 20)   # 美东 07:40-09:20（容忍 Actions cron 排队延迟）


def _in_window(dt, win):
    cur = dt.hour * 60 + dt.minute
    return win[0] * 60 + win[1] <= cur < win[2] * 60 + win[3]


def last_session(day):
    d = day
    for _ in range(12):
        if is_trading_day(d):
            return d
        d -= timedelta(days=1)
    return day


def archive_path(eff, et, cst):
    """am 按北京日期命名（读者看的那天），pre 按美东日期命名。"""
    day = cst.date() if eff == "am" else et.date()
    root = os.environ.get("REPORT_DIR") or "reports"  # 本地试跑用 reports-local，避免和 Actions 的台账冲突
    return os.path.join(HERE, root, f"{day:%Y}", f"{day:%m}", f"{day}-{eff}.md")


def decide(mode):
    et = ny_now()
    cst = datetime.now(timezone.utc).astimezone(CST)
    if mode == "now":
        eff = "pre"
        return True, f"forced run ({eff})", eff
    if mode == "am":
        eff = "am"
    elif mode == "pre":
        eff = "pre"
    else:
        if _in_window(cst, AM_WINDOW):
            eff = "am"
        elif _in_window(et, PRE_WINDOW):
            eff = "pre"
        else:
            return False, f"outside windows (CST {cst:%H:%M}, ET {et:%H:%M})", None
    # 1) 休市判断：pre 看"今天美东"是否开市；am 看"最近一次收盘距今是否过久"
    if eff == "pre":
        if not is_trading_day(et.date()):
            return False, f"NYSE closed {et.date()}", eff
    else:
        ls = last_session(et.date())
        if (et.date() - ls).days > 4:
            return False, f"no session since {ls} (long holiday gap)", eff

    # 2) 去重：同一天同一模式只发一次（多条 cron 都触发时靠它兜住）；now 模式不拦
    path = archive_path(eff, et, cst)
    if mode != "now" and os.path.exists(path):
        return False, f"already delivered: {os.path.relpath(path, HERE)}", eff

    return True, f"{eff} window ok (CST {cst:%H:%M}, ET {et:%H:%M})", eff


# ------------------------------------------------------------------ helpers
def prev_regime():
    """Pull the regime line from the newest archived report, for day-over-day Δ."""
    reps = os.path.join(HERE, os.environ.get("REPORT_DIR") or "reports")
    if not os.path.isdir(reps):
        return ""
    files = []
    for root, _, fs in os.walk(reps):
        files += [os.path.join(root, f) for f in fs if f.endswith(".md")]
    if not files:
        return ""
    latest = max(files, key=os.path.getmtime)
    try:
        txt = open(latest, encoding="utf-8").read()
        m = re.search(r"## 1\) 市场位置：(.+)", txt)
        return f"昨日报告（{os.path.basename(latest)}）：{m.group(1).strip()}" if m else ""
    except Exception:  # noqa: BLE001
        return ""


def subject_for(eff, score, regime, brief):
    hi = re.search(r"\| (\d{2}-\d{2}) \d{2}:\d{2} \| [\d\-]+ [\d:]+ \| ([^|]+)\| HIGH", brief)
    tag = hi.group(2).strip() if hi else ""
    head = "盘前" if eff == "pre" else "早报"
    et = ny_now()
    return (f"[MarketRadar] {datetime.now(CST):%m-%d} {head} | "
            f"{regime.split('(')[0].strip()} {score}/10"
            + (f" | 今日: {tag}" if tag else ""))


def prune_html(keep=10):
    """Chart-heavy HTML is a few hundred KB; keep only the last N so the repo stays small."""
    base = os.path.join(HERE, os.environ.get("REPORT_DIR") or "reports")
    found = []
    for dirpath, _, files in os.walk(base):
        found += [os.path.join(dirpath, f) for f in files if f.endswith(".html")]
    found.sort(key=os.path.getmtime, reverse=True)
    for old in found[keep:]:
        try:
            os.remove(old)
            print(f"[archive] pruned {os.path.relpath(old, HERE)}")
        except OSError:
            pass

def report_url(eff, et, cst):
    """Link for humans (WeCom/email). Priority:

    1. PAGES_BASE  -> a static host (GitHub Pages etc). Renders HTML, no login.
    2. PUBLIC=1    -> GitHub blob URL (renders source only - last resort).
    3. otherwise   -> "" (no useless link)
    """
    day = cst.date() if eff == "am" else et.date()
    root = os.environ.get("REPORT_DIR") or "reports"
    rel = f"{root}/{day:%Y}/{day:%m}/{day}-{eff}.html"
    base = (os.environ.get("PAGES_BASE") or "").rstrip("/")
    if base:
        return f"{base}/{rel}"
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo and os.environ.get("REPORT_PUBLIC", "").lower() in ("1", "true", "yes"):
        return f"https://github.com/{repo}/blob/main/{rel}"
    return ""

def wecom_digest(snap, full_md, url=""):
    """WeCom renders markdown only - send a compact digest, not the whole report."""
    px = snap.get("prices", {})
    fr = snap.get("fred", {})

    def p(k):
        v = (px.get(k) or {}).get("last")
        return "-" if v is None else f"{v:,.2f}"

    def m1(k):
        v = (px.get(k) or {}).get("m1")
        return "" if v is None else f"({v:+.1f}%/1m)"

    hy = (fr.get("BAMLH0A0HYM2") or {}).get("last")
    hy_txt = "-" if hy is None else f"{hy:.2f}%"
    reg = snap.get("regime", {})
    lines = [
        f"**{reg.get('regime', '').split(chr(40))[0].strip()} · {reg.get('score')}/10**",
        "",
        f"标普 {p('spx')} {m1('spx')} · 纳指 {p('ndx')} {m1('ndx')}",
        f"VIX {p('vix')} · 10Y {(fr.get('DGS10') or {}).get('last', '-')}% · DXY {p('dxy')}",
        f"WTI {p('wti')} · 金 {p('gold')} · HY OAS {hy_txt}",
        "",
    ]
    # next high-impact events
    evs = [e for e in (snap.get("calendar") or []) if e.get("impact") == "HIGH"][:5]
    if evs:
        lines.append("**关键事件（北京时间）**")
        for e in evs:
            try:
                t = datetime.fromisoformat(e["utc"].replace("Z", "+00:00")).astimezone(CST)
                fc = e.get("forecast") if e.get("forecast") is not None else "-"
                pv = e.get("previous") if e.get("previous") is not None else "-"
                lines.append(f"- {t:%m-%d %H:%M} {e['title']}（预期 {fc} / 前值 {pv}）")
            except Exception:  # noqa: BLE001
                continue
    # AI one-liner
    sec = full_md.split("### ①")
    if len(sec) > 1:
        one = sec[1].split("###")[0].strip().lstrip("一句话结论").strip()
        lines += ["", "**结论**", one[:300]]
    if url:
        lines += ["", f"[完整图表版报告（含 6 张图表）]({url})"]
    return "\n".join(lines)

def main(argv):
    mode = "auto"
    args = [a for a in argv[1:]]
    for i, a in enumerate(args):
        if a in ("--mode", "-m") and i + 1 < len(args):
            mode = args[i + 1]
        elif a.startswith("--mode="):
            mode = a.split("=", 1)[1]
        elif not a.startswith("-") and a in ("auto", "am", "pre", "now"):
            mode = a
    dry = os.environ.get("DRY_RUN") in ("1", "true", "yes")
    t0 = time.time()

    ok, why, eff = decide(mode)
    print(f"[guard] {ok} - {why}")
    if not ok:
        print("[guard] skipping")
        return 3

    import radar
    import report
    import llm
    import notify

    nl = "\n"

    def bail(stage):
        """A hard failure must still reach the user - silence is the worst outcome."""
        import traceback
        tb = traceback.format_exc()[-1500:]
        msg = (f"> ⚠️ 流水线在 **{stage}** 阶段失败，今日没有完整日报。" + nl + nl
               + "```" + nl + tb + nl + "```")
        try:
            res = notify.send_all("⚠️ [MarketRadar] 流水线失败", msg)
            print("[notify]", json.dumps(res, ensure_ascii=False)[:400])
        except Exception:
            traceback.print_exc()
        sys.exit(1)

    print("[1/6] fetching data ...")
    try:
        radar.main()
    except Exception:
        bail("抓数")

    print("[2/6] building deterministic brief ...")
    try:
        report.main()
    except Exception:
        bail("生成简报")

    brief_path = os.path.join(HERE, "brief.md")
    brief = open(brief_path, encoding="utf-8").read()
    hdr = (f"> 模式：{'盘前（美东开盘前）' if eff == 'pre' else '早报（北京早晨看隔夜）'} "
           f"· 生成于 {datetime.now(CST):%Y-%m-%d %H:%M} CST" + nl)
    brief = brief.replace("\n\n## 1)", "\n\n" + hdr + "\n## 1)", 1)

    print("[3/6] LLM analysis ...")
    ctx = prev_regime()
    section, meta = llm.analyse(brief, ctx)
    print("[llm]", json.dumps(meta, ensure_ascii=False)[:400])
    full = brief + section

    snap = json.load(open(os.path.join(HERE, "snapshot.json"), encoding="utf-8"))
    snap["mode"] = eff
    regime = snap["regime"]["regime"]
    score = snap["regime"]["score"]
    subj = subject_for(eff, score, regime, brief)

    print("[4/6] charts + HTML ...")
    chart_list = []
    html_email = html_file = None
    try:
        import charts
        import report_html
        chart_list = charts.build(snap)
        url = report_url(eff, ny_now(), datetime.now(CST))
        html_email = report_html.build(full, snap, chart_list, mode="email")
        html_file = report_html.build(full, snap, chart_list, mode="file", report_url=url)
        print(f"[charts] {len(chart_list)} charts, {sum(len(c[2]) for c in chart_list) // 1024} KB png")
    except Exception:
        print("[charts] skipped:", traceback.format_exc()[-300:])

    print("[5/6] delivering ...")
    if dry:
        os.environ["DRY_RUN"] = "1"
    digest = wecom_digest(snap, full, report_url(eff, ny_now(), datetime.now(CST)))
    print("[wecom-digest]", digest.replace(chr(10), " | ")[:800])
    results = notify.send_all(subj, full, html_body=html_email,
                              images=[(k, png) for k, _, png in chart_list],
                              wecom_md=digest)
    print("[notify]", json.dumps(results, ensure_ascii=False)[:600])

    print("[6/6] archiving ...")
    et = ny_now()
    cst = datetime.now(CST)
    out = archive_path(eff, et, cst)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(full)
    print(f"[archive] {out}")
    if html_file:
        html_out = out.replace(".md", ".html")
        with open(html_out, "w", encoding="utf-8") as f:
            f.write(html_file)
        print(f"[archive] {html_out} ({len(html_file) // 1024} KB)")
        prune_html(int(os.environ.get("HTML_KEEP") or 10))
    print(f"[done] {time.time() - t0:.1f}s")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit(1)