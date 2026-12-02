#!/usr/bin/env python3
"""Brief -> self-contained HTML report (charts embedded).

Two embed modes:
  file  : <img src="data:image/png;base64,...">  -> one portable .html file
  email : <img src="cid:KEY">                    -> paired with real attachments
"""
import base64
import html
import re

CSS = """
:root{--ink:#1f2328;--mut:#57606a;--line:#d0d7de;--bg:#fff;--soft:#f6f8fa;
      --good:#1a7f37;--bad:#cf222e;--warn:#9a6700;--acc:#1f6feb}
*{box-sizing:border-box}
body{margin:0;padding:0;background:#eef1f4;font-family:-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--ink)}
.wrap{max-width:940px;margin:0 auto;padding:18px}
.card{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin:0 0 14px}
h1{font-size:20px;margin:0 0 4px}
h2{font-size:16px;margin:26px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--soft)}
h3{font-size:13.5px;margin:18px 0 6px;color:#24292f}
h4{font-size:12.5px;margin:14px 0 4px}
p{margin:7px 0;line-height:1.6;font-size:13.5px}
table{border-collapse:collapse;width:100%;font-size:12px;margin:8px 0 12px;background:#fff}
th,td{border:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{background:var(--soft);font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}
pre{background:var(--soft);padding:10px;border-radius:6px;font-size:11.5px;overflow:auto;line-height:1.5}
code{background:var(--soft);padding:1px 4px;border-radius:4px;font-size:12px}
blockquote{margin:10px 0;padding:8px 12px;border-left:3px solid var(--line);color:var(--mut);background:#fbfcfd;font-size:12.5px}
hr{border:none;border-top:1px solid var(--line);margin:18px 0}
img{max-width:100%;height:auto;border:1px solid var(--line);border-radius:8px;margin:8px 0;display:block}
.hero{display:flex;gap:14px;align-items:stretch;flex-wrap:wrap}
.score{min-width:150px;border-radius:10px;padding:14px;color:#fff;display:flex;flex-direction:column;justify-content:center;text-align:center}
.score .v{font-size:30px;font-weight:700;line-height:1}
.score .l{font-size:11px;opacity:.9;margin-top:4px}
.strip{flex:1;min-width:320px;display:grid;grid-template-columns:repeat(auto-fit,minmax(112px,1fr));gap:8px}
.tile{border:1px solid var(--line);border-radius:8px;padding:8px 10px;background:#fff}
.tile .k{font-size:10.5px;color:var(--mut);letter-spacing:.02em}
.tile .n{font-size:15px;font-weight:600;font-variant-numeric:tabular-nums}
.tile .d{font-size:10.5px}
.up{color:var(--good)}.down{color:var(--bad)}.flat{color:var(--mut)}
.meta{font-size:11px;color:var(--mut);line-height:1.6}
.badge{display:inline-block;font-size:10.5px;padding:2px 7px;border-radius:999px;background:var(--soft);border:1px solid var(--line);color:var(--mut);margin-right:6px}
.foot{font-size:10.5px;color:var(--mut);text-align:center;padding:8px 0 24px}
.link{word-break:break-all;font-size:12px}
"""


def md_to_html(md, noclass=False):
    """Tiny markdown -> html: headings, tables, lists, bold, code, quotes, hr."""
    def inline(t):
        t = html.escape(t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
        t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
        t = re.sub(r"\[(.+?)\]\((.+?)\)", r'<a href="\2">\1</a>', t)
        return t

    out, i, lines = [], 0, md.split("\n")
    in_code = False
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            in_code = not in_code
            out.append("<pre>" if in_code else "</pre>")
            i += 1
            continue
        if in_code:
            out.append(html.escape(ln))
            i += 1
            continue
        if re.match(r"^\|.*\|$", ln) and i + 1 < len(lines) and re.match(r"^\|[\s:\-|]+\|$", lines[i + 1]):
            head = [c.strip() for c in ln.strip("|").split("|")]
            i += 2
            body = []
            while i < len(lines) and lines[i].startswith("|"):
                body.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            out.append("<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr>")
            for r in body:
                cells = []
                for c in r:
                    cls = ' class="num"' if re.fullmatch(r"[-+−]?[\d,.]+%?|-|—", c.strip()) else ""
                    cells.append(f"<td{cls}>{inline(c)}</td>")
                out.append("<tr>" + "".join(cells) + "</tr>")
            out.append("</table>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", ln)
        if m:
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>")
        elif ln.startswith("> "):
            out.append(f"<blockquote>{inline(ln[2:])}</blockquote>")
        elif ln.strip() == "---":
            out.append("<hr>")
        elif re.match(r"^[-*]\s+", ln):
            out.append(f"<p style='margin:3px 0'>• {inline(ln[2:])}</p>")
        elif ln.strip() == "":
            out.append("")
        else:
            out.append(f"<p>{inline(ln)}</p>")
        i += 1
    return "\n".join(out)


def _img(key, charts, mode):
    hit = [c for c in charts if c[0] == key]
    if not hit:
        return ""
    _, title, png = hit[0]
    if mode == "email":
        src = f"cid:{key}"
    else:
        src = "data:image/png;base64," + base64.b64encode(png).decode()
    return (f"<img src='{src}' alt='{html.escape(title)}'>"
            f"<div class='meta'>{html.escape(title)}</div>")


def _tile(label, value, delta=None, invert=False):
    cls = "flat"
    if delta is not None:
        try:
            d = float(str(delta).replace("%", ""))
            good = d > 0
            if invert:
                good = not good
            cls = "up" if good else "down" if d != 0 else "flat"
        except ValueError:
            cls = "flat"
    dhtml = f"<div class='d {cls}'>{html.escape(str(delta))}</div>" if delta is not None else ""
    return (f"<div class='tile'><div class='k'>{html.escape(label)}</div>"
            f"<div class='n'>{html.escape(str(value))}</div>{dhtml}</div>")


def _score_color(score):
    if score >= 6.5:
        return "#1a7f37"
    if score >= 4.5:
        return "#2da44e"
    if score >= 3.5:
        return "#9a6700"
    if score >= 2.5:
        return "#bc4c00"
    return "#cf222e"


def build(brief_md, snap, charts, mode="file", report_url=None, extra_footer=""):
    """Compose the full HTML page."""
    px = snap.get("prices", {})
    def p(k, f="last"):
        v = (px.get(k) or {}).get(f)
        return v

    def num(v, nd=2):
        if v is None:
            return "-"
        return f"{v:,.{nd}f}"

    regime = snap.get("regime", {})
    score = regime.get("score", 0)
    label = regime.get("regime", "")
    asof_raw = snap.get("asof_utc", "")
    asof = asof_raw
    try:
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        _cst = _tz(_td(hours=8))
        asof = _dt.fromisoformat(asof_raw.replace("Z", "+00:00")).astimezone(_cst).strftime("%Y-%m-%d %H:%M CST")
    except Exception:  # noqa: BLE001
        pass

    tiles = "".join([
        _tile("S&P 500", num(p("spx")), f"{p('spx','d1')}%" if p("spx", "d1") is not None else None),
        _tile("Nasdaq 100", num(p("ndx")), f"{p('ndx','d1')}%" if p("ndx", "d1") is not None else None),
        _tile("VIX", num(p("vix")), f"{p('vix','d1')}%" if p("vix", "d1") is not None else None, invert=True),
        _tile("10Y", num(p("us10y")), f"{p('us10y','d1')}%" if p("us10y", "d1") is not None else None, invert=True),
        _tile("DXY", num(p("dxy")), f"{p('dxy','d1')}%" if p("dxy", "d1") is not None else None, invert=True),
        _tile("WTI", num(p("wti")), f"{p('wti','d1')}%" if p("wti", "d1") is not None else None, invert=True),
        _tile("Gold", num(p("gold")), f"{p('gold','d1')}%" if p("gold", "d1") is not None else None, invert=True),
        _tile("HY OAS %", num((snap.get("fred", {}).get("BAMLH0A0HYM2") or {}).get("last")), (f"{(snap.get('fred', {}).get('BAMLH0A0HYM2') or {}).get('m1_chg'):+.2f}pp/1m"  if (snap.get("fred", {}).get("BAMLH0A0HYM2") or {}).get("m1_chg") is not None else None)),
    ])

    hero = (
        "<div class='card'><div class='hero'>"
        f"<div class='score' style='background:{_score_color(score)}'>"
        f"<div class='v'>{score}</div><div class='l'>/10 · {html.escape(label.split('(')[0].strip())}</div></div>"
        f"<div class='strip'>{tiles}</div></div>"
        f"<div class='meta' style='margin-top:12px'>数据截至 {html.escape(asof or '-')} · "
        f"抓取错误 {len(snap.get('errors') or [])} 项 · 图表由确定性代码生成，文字解读由模型生成</div></div>"
    )

    # split the markdown brief into "## n)" sections and interleave charts
    parts = re.split(r"^(## .*)$", brief_md, flags=re.M)
    body, seen_h1 = [], False
    inject = {
        "1)": ["regime"],
        "2)": ["equity", "vol", "rates", "credit", "macro"],
        "3)": [],
        "4)": [],
        "5)": [],
    }
    for chunk in parts:
        if not chunk.strip():
            continue
        if chunk.startswith("## "):
            if not seen_h1:
                body.append(hero)
                seen_h1 = True
            key = chunk[3:].split("市场位置")[0].strip()
            match = next((k for k in inject if chunk[3:].startswith(k)), None)
            body.append(md_to_html(chunk))
            for ckey in inject.get(match or "", []):
                body.append(_img(ckey, charts, mode))
        elif not seen_h1 and chunk.lstrip().startswith("# "):
            # keep everything after the page title: Data & Sources block + gap warnings
            rest = chunk.split("\n", 1)[1] if "\n" in chunk else ""
            if rest.strip():
                body.append("<div class='card'>" + md_to_html(rest) + "</div>")
        else:
            body.append(md_to_html(chunk))

    link = (f"<div class='card'><div class='meta'>完整图表版报告：<span class='link'>"
            f"<a href='{html.escape(report_url)}'>{html.escape(report_url)}</a></span></div></div>"
            if report_url else "")

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>市场雷达 {html.escape(snap.get('asof_utc','')[:10])}</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<div class="card"><h1>市场雷达 · 每日简报</h1>
<div class="meta"><span class="badge">{html.escape(snap.get('mode','') or 'daily')}</span>
<span class="badge">确定性数据 + 模型解读</span>
{html.escape(asof)}</div></div>
{''.join(body)}
{link}
<div class="foot">Educational analysis only, not investment advice.{html.escape(extra_footer)}</div>
</div></body></html>"""


def save(path, html_text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(html_text)
    return path