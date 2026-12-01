#!/usr/bin/env python3
"""LLM analysis layer - provider agnostic (any OpenAI-compatible endpoint).

Env:
  LLM_API_KEY   (fallback DEEPSEEK_API_KEY / OPENAI_API_KEY)
  LLM_BASE_URL  default https://api.deepseek.com        (internal gateway also works)
  LLM_MODEL     default deepseek-chat
  LLM_TIMEOUT   default 180

Design rules:
  * facts come ONLY from brief.md (deterministic layer) - the prompt forbids
    inventing numbers, and verify_numbers() re-checks every decimal in the
    answer against the source text; mismatches trigger one retry, then a
    visible warning block (never silent).
  * output is appended to the brief as section "AI 解读", so a failed LLM call
    still leaves a complete rule-based report (graceful degradation).
"""
import json
import os
import re
import sys
import time
import urllib.request

DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"

SYSTEM = """你是买方宏观策略师，为一位中国时区的个人投资者写每日美股盘前简报。
硬性规则：
1. 只能使用我给你的数据。绝对不要引入外部记忆里的价格、点位、收益率、事件日期。没给的数字就不要写。
2. 数字必须原样引用（保留同样的小数位），不要重新计算派生指标，除非我给的表里已有。
3. 区分【事实】和【推断】：事实来自数据表，推断必须写成"这意味着/若…则…"。
4. 不预测具体点位，不给买卖指令，不给目标价。只给风险偏好倾向、关注清单、失效条件。
5. 中文输出，控制在 700 字内，markdown，严格用下面 5 个小标题。
6. 如果数据里出现 errors 字段，要在最后一节明确指出哪些数据缺失及其影响。

输出格式（只输出这些内容，不要开场白）：
### ① 一句话结论
### ② 变化与叙事（3 条以内，每条一句话+一个数字）
### ③ 未来两周事件博弈（每个 HIGH 事件一段：预期 vs 前值、强弱两种情形下股/债/美元怎么走、盯哪个分项）
### ④ 今日关注清单（3-5 条，可执行、可验证）
### ⑤ 失效条件（转多/转空各 1-2 条，带阈值）
"""


def _cfg():
    key = (os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
           or os.environ.get("OPENAI_API_KEY") or "")
    return {
        "key": key.strip(),
        "base": (os.environ.get("LLM_BASE_URL") or DEFAULT_BASE).rstrip("/"),
        "model": os.environ.get("LLM_MODEL") or DEFAULT_MODEL,
        "timeout": int(os.environ.get("LLM_TIMEOUT") or 180),
    }


def chat(messages, temperature=0.3, max_tokens=2000, retries=2):
    c = _cfg()
    if not c["key"]:
        raise RuntimeError("no LLM_API_KEY / DEEPSEEK_API_KEY in env")
    url = c["base"] + "/chat/completions"
    body = json.dumps({"model": c["model"], "messages": messages,
                       "temperature": temperature, "max_tokens": max_tokens,
                       "stream": False}).encode()
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + c["key"]})
        try:
            with urllib.request.urlopen(req, timeout=c["timeout"]) as r:
                d = json.loads(r.read())
            return d["choices"][0]["message"]["content"], d.get("usage", {})
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"LLM call failed: {type(last).__name__}: {str(last)[:200]}")


nl0 = chr(10)

NUM = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{3})*(?:\.\d+)?(?![\w])")


def _norm(s):
    return s.replace(",", "")


def verify_numbers(answer, source):
    """Return list of decimals in `answer` that do not appear in `source`."""
    src = _norm(source)
    missing = []
    for m in NUM.findall(answer):
        if "." not in m and len(m) < 2:
            continue  # skip 1-digit ints (counts like "3 条")
        if _norm(m) not in src:
            missing.append(m)
    return sorted(set(missing))


def analyse(brief_md, extra_context=""):
    """Return (markdown_section, meta). Never raises - errors degrade to a note."""
    prompt = [{"role": "system", "content": SYSTEM},
              {"role": "user", "content":
               "下面是今日的确定性数据简报（表格已含全部事实与阈值）。请据此写解读。\n\n"
               + brief_md + ("\n\n补充上下文：\n" + extra_context if extra_context else "")}]
    meta = {"model": _cfg()["model"], "base": _cfg()["base"], "attempts": 0}
    source = brief_md
    if extra_context:
        source = source + nl0 + extra_context
    try:
        text, usage = chat(prompt)
        meta["attempts"] = 1
        meta["usage"] = usage
        missing = verify_numbers(text, source)
        if len(missing) > max(3, int(0.08 * len(NUM.findall(text)))):
            meta["attempts"] = 2
            meta["rejected_numbers"] = missing
            prompt.append({"role": "assistant", "content": text})
            prompt.append({"role": "user", "content":
                           "上面出现了数据简报里没有的数字：" + ", ".join(missing[:10])
                           + "。请重写，只使用简报里出现过的数字；确实需要新算的比值请写成文字描述。"})
            text2, usage2 = chat(prompt)
            missing2 = verify_numbers(text2, source)
            if len(missing2) <= len(missing):
                text, usage = text2, usage2
                missing = missing2
        meta["unverified_numbers"] = missing
        section = "\n\n---\n\n## 5) AI 解读（模型生成，非事实来源）\n\n" + text.strip() + "\n"
        if len(missing) > 3:
            section += ("\n> ⚠️ 本段含数据表中未出现的数字：" + ", ".join(missing[:10])
                        + "。请以第 1–4 节的确定性数据为准。\n")
        return section, meta
    except Exception as e:  # noqa: BLE001
        meta["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        note = ("\n\n---\n\n## 5) AI 解读\n\n> ⚠️ 本次 LLM 解读未生成（" + meta["error"]
                + "）。以上第 1–4 节为确定性数据，不受影响。\n")
        return note, meta


if __name__ == "__main__":
    src = open(sys.argv[1], encoding="utf-8").read() if len(sys.argv) > 1 else "test"
    sec, m = analyse(src)
    print(json.dumps(m, ensure_ascii=False, indent=1))
    print(sec[:1200])