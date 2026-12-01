#!/usr/bin/env python3
"""Turn snapshot.json into a market brief (markdown) in China time + US ET.

Deterministic on purpose: no LLM, no API keys -> runs anywhere (work PC or
GitHub Actions). An LLM layer can read the same markdown afterwards.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CST = timezone(timedelta(hours=8))

# ---- event taxonomy: what a surprise in each release does to equities -------
# (key substring, category, direction-of-good-news for SPX, what to watch)
EVENT_MAP = [
    ("Non Farm Payrolls", "就业", "双向", "强劲=经济好但降息预期降、长端利率上行；弱=降息交易但盈利担忧。看薪资增速配合"),
    ("Unemployment Rate", "就业", "双向", "升破 4.3% 才触发衰退交易；4.1% 附近是中性"),
    ("Average Hourly Earnings", "通胀(薪资)", "负", "超预期上行=滞胀风险，股债双杀"),
    ("CPI", "通胀", "负", "核心环比 >0.3% 利空；<0.2% 利多"),
    ("Core CPI", "通胀", "负", "同上，核心比整体更重要"),
    ("PCE", "通胀", "负", "美联储首选指标；核心 PCE 环比 0.3% 是分水岭"),
    ("PPI", "通胀", "负", "领先 CPI，影响有限但方向一致"),
    ("ISM Manufacturing PMI", "景气", "正", "50 以上且回升=利多周期股；跌破 48 是衰退信号"),
    ("ISM Services PMI", "景气", "正", "美国经济主体；连续两月 <48 = 衰退"),
    ("Michigan", "情绪/通胀预期", "负", "通胀预期分项上行是利率杀手"),
    ("Retail Sales", "消费", "正", "消费韧性是软着陆核心；但过热推高利率"),
    ("GDP", "增长", "正", "看是否伴随通胀分项"),
    ("Durable Goods", "资本开支", "正", "核心资本品订单更能反映投资意愿"),
    ("JOLTs", "就业", "负", "职位空缺下降=降温=降息利多，但过快下降是衰退"),
    ("ADP", "就业", "双向", "对 NFP 有指向性但误差大"),
    ("Initial Jobless Claims", "就业", "负", "四周均值破 26 万才有效；单周噪音大"),
    ("Consumer Confidence", "情绪", "正", "预期分项更重要"),
    ("FOMC", "美联储", "双向", "决议+点阵图+发布会；降息但鹰派措辞常被解读为利空"),
    ("Fed Chair", "美联储讲话", "双向", "主席讲话权重最高"),
    ("Powell", "美联储讲话", "双向", "看是否改变市场对下次会议的定价"),
    ("Treasury", "国债拍卖", "负", "10Y/30Y 拍卖尾部利差走阔=利率上行压力"),
    ("Crude Oil Inventories", "能源", "双向", "影响油价，进而影响能源股与通胀预期"),
    ("Fed Interest Rate Decision", "美联储", "双向", "市场当日最大波动来源"),
]

NOISE = ("Auction Allotted", "Auction Bid-to-Cover", "Auction Total Accepted",
         "Mortgage", "Points", "USDA", "Baker Hughes", "EIA Ethanol",
         "Rig Count", "Money Supply", "Bill Auction", "Truck Sales", "Car Sales",
         "WASDE", "NOPA", "CPI-W", "seasonally adjusted", "Real Average Weekly",
         "Participation Rate", "Goods Trade Balance", "Exports", "Imports",
         "Monthly Budget", "TIC Flows", "Unit Labour Costs", "CPI", "Poultry")

# only these themes make the brief (regex, case-insensitive)
RELEVANT = re.compile(r"non farm payroll|unemployment|average hourly|adp|jobless|jolts|"
                      r"cpi|inflation|pce|ppi|"
                      r"ism|pmi|retail sales|gdp|durable goods|factory orders|"
                      r"michigan|consumer confidence|consumer sentiment|"
                      r"interest rate|fomc|federal funds|fed |powell|"
                      r"existing home|new home|housing|building permits|"
                      r"crude oil stocks|treasury|refund|"
                      r"personal income|personal spending|trade balance|"
                      r"empire state|philly fed|chicago pmi|industrial production",
                      re.I)


def classify(title):
    t = title.lower()
    if "inflation rate" in t or "core inflation" in t:
        return "通胀", "负", "核心环比 >0.3% 利空；<0.2% 利多（这是 CPI，别与 PCE 混淆）"
    if t.startswith("interest rate") or "federal funds" in t or "rate projection" in t:
        return "美联储", "双向", "FOMC 决议+点阵图：降息但鹰派措辞常被读成利空"
    for key, cat, good, note in EVENT_MAP:
        if key.lower() in title.lower():
            return cat, good, note
    return "其它", "中性", ""


def fmt(v, nd=2):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:,.{nd}f}"
    return f"{v:,}"


def fv(v):
    """value or '-' for a missing series."""
    return "-" if v is None else v


def sgn(v, nd=2):
    """signed number or '-' when the source series is missing (never raises)."""
    return f"{v:+.{nd}f}" if isinstance(v, (int, float)) else "-"


def pct(v, nd=2):
    return f"{v:.{nd}f}%" if isinstance(v, (int, float)) else "-"


def flag(cond, text):
    return f"**{text}**" if cond else text


FRED_SERIES_HINT = 15


def main():
    with open(os.path.join(HERE, "snapshot.json"), encoding="utf-8") as f:
        s = json.load(f)
    P, F, R = s["prices"], s["fred"], s["regime"]
    now_utc = datetime.fromisoformat(s["asof_utc"])
    now_cst = now_utc.astimezone(CST)
    now_et = now_utc.astimezone(timezone(timedelta(hours=-5)))

    def p(k, f="last"):
        return P.get(k, {}).get(f)

    def fr(k, f="last"):
        return F.get(k, {}).get(f)

    L = []
    A = L.append
    A(f"# 市场雷达 · {now_cst:%Y-%m-%d %H:%M} CST ({now_et:%H:%M} ET)\n")
    A("```")
    A("Data & Sources")
    A(f"  As of:      {now_utc:%Y-%m-%dT%H:%MZ}")
    A("  Source:     Yahoo Finance (price), FRED/stlouisfed (yields, credit, dollar),")
    A("              TradingView economic calendar, federalreserve.gov (FOMC dates)")
    A("  Retrieval:  web/tool retrieval")
    A(f"  Confidence: {'HIGH' if not s['errors'] else 'MEDIUM'}  (fetch errors: {len(s['errors'])})")
    A("```")
    if s["errors"]:
        A("")
        A("> ⚠️ 数据缺口（以下源本次抓取失败，相关指标的判断请以盘中实时值复核）："
          + "; ".join(s["errors"][:6]))
    if len(F) < 8:
        A("")
        A(f"> ⚠️ 本次仅取到 {len(F)}/{FRED_SERIES_HINT} 个宏观序列，打分是在缺失输入上算的，只作方向参考。")
    A("")

    # ---------------- regime
    A(f"## 1) 市场位置：{R['regime']}  —  {R['score']}/10\n")
    A("| 维度 | 打分 | 读数 |")
    A("|---|---|---|")
    comp = R["components"]
    A(f"| 趋势 | {comp['trend']:+d} | SPX {fmt(p('spx'))}，距 50 日线 {pct(p('spx','vs50'))}，距 200 日线 {pct(p('spx','vs200'))}；NDX 距 200 日线 {pct(p('ndx','vs200'))} |")
    A(f"| 波动率 | {comp['vol']:+d} | VIX {fmt(p('vix'))}（1年区间 {fv(fr('VIXCLS','min_1y'))}~{fv(fr('VIXCLS','max_1y'))}），VIX/VIX3M={fmt((p('vix') or 0)/(p('vix3m') or 1))}，MOVE {fmt(p('move'))} |")
    A(f"| 信用 | {comp['credit']:+d} | 高收益债 OAS {fv(fr('BAMLH0A0HYM2'))}%（1月 {sgn(fr('BAMLH0A0HYM2','m1_chg'))}pp），投资级 OAS {fv(fr('BAMLC0A0CM'))}% |")
    A(f"| 利率 | {comp['rates']:+d} | 10Y {fr('DGS10') if fr('DGS10') is not None else '-'}%，实际利率(10Y TIPS) {fr('DFII10') if fr('DFII10') is not None else '-'}%，2s10s {fr('T10Y2Y') if fr('T10Y2Y') is not None else '-'}% |")
    A(f"| 美元/商品 | {comp['dollar_cmdty']:+d} | DXY {fmt(p('dxy'))}（1月 {pct(p('dxy','m1'))}），WTI {fmt(p('wti'))}（1月 {pct(p('wti','m1'))}），铜 {fmt(p('copper'))}（1月 {pct(p('copper','m1'))}） |")
    A(f"| 广度 | {comp['breadth']:+d} | RSP/SPY 比值 1 月变化：等权 vs 市值权；IWM 距 200 日线 {pct(p('iwm','vs200'))} |")
    A("")

    # ---------------- dashboard
    A("## 2) 关键数据看板\n")
    A("| 指标 | 最新 | 1日 | 1月 | 相对 50 日 | 相对 200 日 | 距 52 周高 |")
    A("|---|---|---|---|---|---|---|")
    rows = [("spx", "标普 500"), ("ndx", "纳斯达克 100"), ("rut", "罗素 2000"),
            ("vix", "VIX 恐慌指数"), ("vix3m", "VIX 3M"), ("move", "MOVE 债市波动"),
            ("dxy", "美元指数 DXY"), ("wti", "WTI 原油"), ("gold", "黄金"),
            ("copper", "铜"), ("us10y", "^TNX 10Y 收益率×"), ("us30y", "^TYX 30Y×")]
    for k, name in rows:
        if k not in P:
            continue
        v = P[k]
        A(f"| {name} | {fmt(v['last'])} | {v['d1']}% | {v['m1']}% | {v['vs50']}% | {v['vs200']}% | {v['off_52wh']}% |")
    A("")
    A("| FRED 宏观 | 最新 | 截至 | 1日变化 | 1月变化 | 1年区间 |")
    A("|---|---|---|---|---|---|")
    for k, name in [("DGS2", "2Y 国债"), ("DGS10", "10Y 国债"), ("DGS30", "30Y 国债"),
                    ("DFII10", "10Y 实际利率"), ("T10Y2Y", "2s10s 利差"),
                    ("T10Y3M", "3M10Y 利差(衰退指标)"), ("BAMLH0A0HYM2", "HY OAS"),
                    ("BAMLC0A0CM", "IG OAS"), ("ICSA", "初请失业金"), ("UNRATE", "失业率")]:
        if k not in F:
            continue
        v = F[k]
        stale = " ⚠️缓存" if v.get("src") == "cache" else ""
        A(f"| {name} | {fmt(v['last'], 3 if abs(v['last'] or 0) < 100 else 0)}{stale} | {v['asof']} | "
          f"{v['d1_chg']} | {v['m1_chg']} | {fv(v['min_1y'])}~{fv(v['max_1y'])} |")
    A("")

    # ---------------- events
    A("## 3) 未来两周事件日历（美国，时间已换算为北京时间）\n")
    horizon = now_utc + timedelta(days=15)
    evs = []
    for e in s["calendar"]:
        if any(n in e["title"] for n in NOISE):
            continue
        if not RELEVANT.search(e["title"]):
            continue
        try:
            t = datetime.fromisoformat(e["utc"].replace("Z", "+00:00"))
        except ValueError:
            continue
        if not (now_utc - timedelta(hours=6) <= t <= horizon):
            continue
        evs.append((t, e))
    evs.sort(key=lambda x: x[0])
    A("| 北京时间 | 美东 | 事件 | 重要度 | 预期 | 前值 | 类别 | 对股市含义 |")
    A("|---|---|---|---|---|---|---|---|")
    for t, e in evs:
        cat, good, note = classify(e["title"])
        A(f"| {t.astimezone(CST):%m-%d %H:%M} | {t.astimezone(timezone(timedelta(hours=-5))):%m-%d %H:%M} | "
          f"{e['title']} | {e['impact']} | {fmt(e['forecast'])} | {fmt(e['previous'])} | {cat} | {note} |")
    A("")
    fomc_future = [d for d in s["fomc_dates"] if d >= now_utc.strftime("%Y-%m-%d")][:4]
    A(f"**FOMC 会议日（决议日）**：{', '.join(fomc_future) if fomc_future else 'n/a'}\n")

    # ---------------- read
    A("## 4) 判断与操作提示\n")
    A(f"- 当前位置：**{R['regime']}**（{R['score']}/10，原始分 {int(R['raw']):+d}）")
    sp200 = p('spx', 'vs200') or -99
    A(f"- 趋势：SPX 距 200 日线 {sp200}%，NDX {pct(p('ndx','vs200'))} —— "
      + ("仍在 200 日线上方，属高位回调" if sp200 > 1 else
         "贴近 200 日线，多空分水岭（跌破则趋势转空）" if sp200 > -2 else
         "已跌破 200 日线，中期趋势转弱"))
    A(f"- 信用：HY OAS 1 月变化 {sgn(fr('BAMLH0A0HYM2','m1_chg'))}pp —— "
      f"{'信用市场未确认下跌，股债背离' if (fr('BAMLH0A0HYM2','m1_chg') or 0) < 0.25 else '信用在同步走阔，风险偏高'}")
    A(f"- 利率：实际利率 {fv(fr('DFII10'))}% —— "
      f"{'对高估值成长股构成持续压制' if (fr('DFII10') or 0) > 2 else '估值压力可控'}")
    A(f"- 美元：DXY {fmt(p('dxy'))}（1月 {pct(p('dxy','m1'))}）—— "
      f"{'强美元压制跨国公司盈利与新兴市场' if (p('dxy','m1') or 0) > 1 else '美元走弱利多风险资产'}")
    A("")
    A("**失效条件（What would change my mind）**")
    A(f"- 转多的触发：HY OAS 回落至 3.3% 下方 + SPX 收复 50 日线（当前 {pct(p('spx','vs50'))}）+ VIX 回落 17 以下")
    A(f"- 转空的触发：HY OAS 突破 4.0% + 10Y 突破 5.3%（1年高点）+ SPX 失守 200 日线")
    A("")
    A("_Education only, not investment advice._")

    out = os.path.join(HERE, "brief.md")
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print("\n".join(L[:24]))
    print(f"\n... written {out} ({len(evs)} events)")


if __name__ == "__main__":
    main()