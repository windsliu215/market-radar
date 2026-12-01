#!/usr/bin/env python3
"""Delivery layer: email (SMTP) + 企业微信 group robot. Both optional, both env-driven.

Env:
  MAIL_TO, MAIL_FROM, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS   [email]
  WECOM_WEBHOOK                                                    [企业微信群机器人]
  WECOM_WEBHOOK_MENTION (optional, e.g. "@all")
  DRY_RUN=1 -> render only, send nothing

Graceful: a failing channel never blocks the other one; both failures are
reported back to the caller (which turns them into a workflow annotation).
"""
import base64
import html
import json
import os
import re
import smtplib
import ssl
import time
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, formatdate

DRY = os.environ.get("DRY_RUN") in ("1", "true", "yes")


# --------------------------------------------------------------- md -> html
def _inline(t):
    t = html.escape(t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    t = re.sub(r"\[(.+?)\]\((.+?)\)", r'<a href="\2">\1</a>', t)
    t = t.replace("⚠️", "⚠️")
    return t


def md_to_html(md):
    out, i = [], 0
    lines = md.split("\n")
    in_code = False
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            in_code = not in_code
            out.append("<pre style='background:#f6f8fa;padding:10px;border-radius:6px;font-size:12px;overflow:auto'>" if in_code else "</pre>")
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
            out.append("<table style='border-collapse:collapse;width:100%;font-size:12px;margin:8px 0'>")
            out.append("<tr>" + "".join(
                f"<th style='border:1px solid #d0d7de;background:#eef2f6;padding:5px;text-align:left'>{_inline(c)}</th>"
                for c in head) + "</tr>")
            for r in body:
                out.append("<tr>" + "".join(
                    f"<td style='border:1px solid #d0d7de;padding:5px'>{_inline(c)}</td>" for c in r) + "</tr>")
            out.append("</table>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", ln)
        if m:
            lvl = len(m.group(1))
            size = {1: 20, 2: 17, 3: 15, 4: 14}[lvl]
            out.append(f"<h{lvl} style='font-size:{size}px;margin:16px 0 6px'>{_inline(m.group(2))}</h{lvl}>")
        elif ln.startswith("> "):
            out.append(f"<blockquote style='border-left:3px solid #d0d7de;margin:8px 0;padding-left:10px;color:#57606a'>{_inline(ln[2:])}</blockquote>")
        elif ln.strip() == "---":
            out.append("<hr style='border:none;border-top:1px solid #d0d7de;margin:14px 0'>")
        elif re.match(r"^[-*]\s+", ln):
            out.append(f"<div style='margin:3px 0'>• {_inline(ln[2:])}</div>")
        elif ln.strip() == "":
            out.append("")
        else:
            out.append(f"<p style='margin:6px 0;line-height:1.55'>{_inline(ln)}</p>")
        i += 1
    return ("<div style=\"font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
            "max-width:900px;color:#1f2328\">" + "\n".join(out) + "</div>")


# -------------------------------------------------------------------- email
def send_email(subject, md_body, cfg=None):
    cfg = cfg or {
        "to": os.environ.get("MAIL_TO", ""),
        "frm": os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER", ""),
        "host": os.environ.get("SMTP_HOST", ""),
        "port": int(os.environ.get("SMTP_PORT") or 465),
        "user": os.environ.get("SMTP_USER", ""),
        "pwd": os.environ.get("SMTP_PASS", ""),
    }
    if not (cfg["to"] and cfg["host"] and cfg["user"] and cfg["pwd"]):
        return {"channel": "email", "status": "skipped", "reason": "SMTP_*/MAIL_TO not configured"}
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Market Radar", cfg["frm"] or cfg["user"]))
    msg["To"] = cfg["to"]
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(md_body)
    msg.add_alternative(md_to_html(md_body), subtype="html")
    if DRY:
        return {"channel": "email", "status": "dry-run", "to": cfg["to"], "bytes": len(md_body)}
    try:
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"],
                                  context=ssl.create_default_context(), timeout=30) as s:
                s.login(cfg["user"], cfg["pwd"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=30) as s:
                s.ehlo()
                s.starttls(context=ssl.create_default_context())
                s.login(cfg["user"], cfg["pwd"])
                s.send_message(msg)
        return {"channel": "email", "status": "sent", "to": cfg["to"]}
    except Exception as e:  # noqa: BLE001
        return {"channel": "email", "status": "error", "reason": f"{type(e).__name__}: {str(e)[:160]}"}


# ------------------------------------------------------------------- wecom
def _chunks(md, limit=3800):
    parts, cur = [], ""
    for ln in md.split("\n"):
        if len((cur + ln + "\n").encode()) > limit:
            if cur:
                parts.append(cur)
            cur = ln + "\n"
        else:
            cur += ln + "\n"
    if cur.strip():
        parts.append(cur)
    return parts or [md]


def send_wecom(subject, md_body, webhook=None, mention=None, limit=3600):
    webhook = webhook or os.environ.get("WECOM_WEBHOOK", "")
    mention = mention if mention is not None else os.environ.get("WECOM_WEBHOOK_MENTION", "")
    if not webhook:
        return {"channel": "wecom", "status": "skipped", "reason": "WECOM_WEBHOOK not configured"}
    chunks = _chunks(md_body, limit)
    results = []
    for idx, part in enumerate(chunks, 1):
        content = f"**{subject}**\n" + (f"({idx}/{len(chunks)})\n" if len(chunks) > 1 else "\n") + part
        if mention and idx == 1:
            content += f"\n{mention}"
        payload = json.dumps({"msgtype": "markdown", "markdown": {"content": content}},
                             ensure_ascii=False).encode("utf-8")
        if DRY:
            results.append({"status": "dry-run", "bytes": len(payload)})
            continue
        try:
            req = urllib.request.Request(webhook, data=payload,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as r:
                d = json.loads(r.read())
            results.append({"status": "sent" if d.get("errcode") == 0 else "error",
                            "errcode": d.get("errcode"), "errmsg": d.get("errmsg")})
        except Exception as e:  # noqa: BLE001
            results.append({"status": "error", "reason": f"{type(e).__name__}: {str(e)[:120]}"})
        time.sleep(1.0)
    ok = all(r["status"] in ("sent", "dry-run") for r in results)
    state = "dry-run" if DRY else ("sent" if ok else "error")
    return {"channel": "wecom", "status": state, "messages": len(chunks), "detail": results}


def send_all(subject, md_body):
    res = []
    for fn in (send_email, send_wecom):
        try:
            res.append(fn(subject, md_body))
        except Exception as e:  # noqa: BLE001
            res.append({"channel": fn.__name__, "status": "error", "reason": str(e)[:160]})
    return res


if __name__ == "__main__":
    md = open("brief.md", encoding="utf-8").read()
    print(json.dumps(send_all("测试 - MarketRadar", md), ensure_ascii=False, indent=1))