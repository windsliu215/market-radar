#!/usr/bin/env python3
"""Delivery layer: email (SMTP, HTML + inline charts) + 企业微信群机器人.

Env:
  MAIL_TO, MAIL_FROM, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS
  WECOM_WEBHOOK, WECOM_WEBHOOK_MENTION
  DRY_RUN=1 -> render only, send nothing

A failing channel never blocks the other one; both outcomes are reported back.
"""
import html as _html
import json
import os
import re
import smtplib
import ssl
import time
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, formatdate

try:  # shared converter (same styling as the HTML report)
    from report_html import md_to_html  # noqa: F401
except Exception:  # noqa: BLE001
    md_to_html = None

DRY = os.environ.get("DRY_RUN") in ("1", "true", "yes")


def _fallback_md_to_html(md):
    """Used only if report_html is missing (keeps delivery self-contained)."""
    out = []
    for ln in md.split("\n"):
        m = re.match(r"^(#{1,4})\s+(.*)$", ln)
        if m:
            out.append(f"<h{len(m.group(1))}>{_html.escape(m.group(2))}</h{len(m.group(1))}>")
        elif ln.strip():
            txt = _html.escape(ln)
            txt = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", txt)
            out.append(f"<p>{txt}</p>")
    return "<div>" + "\n".join(out) + "</div>"


def md(markdown_text):
    fn = md_to_html or _fallback_md_to_html
    return fn(markdown_text)


# -------------------------------------------------------------------- email
def send_email(subject, text_body, html_body=None, images=None, cfg=None):
    cfg = cfg or {
        "to": os.environ.get("MAIL_TO", ""),
        "frm": os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER", ""),
        "host": os.environ.get("SMTP_HOST", ""),
        "port": int(os.environ.get("SMTP_PORT") or 465),
        "user": os.environ.get("SMTP_USER", ""),
        "pwd": os.environ.get("SMTP_PASS", ""),
    }
    missing = [k for k in ("to", "host", "user", "pwd") if not cfg[k]]
    if missing:
        return {"channel": "email", "status": "skipped",
                "reason": "missing " + ",".join(missing).upper()}
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Market Radar", cfg["frm"] or cfg["user"]))
    msg["To"] = cfg["to"]
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
        if images:
            part = msg.get_payload()[-1]  # the text/html part
            for key, png in images:
                part.add_related(png, maintype="image", subtype="png",
                                 cid=f"<{key}>", filename=f"{key}.png")
    if DRY:
        return {"channel": "email", "status": "dry-run", "to": cfg["to"],
                "bytes": len(text_body), "images": len(images or [])}
    try:
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"],
                                  context=ssl.create_default_context(), timeout=40) as s:
                s.login(cfg["user"], cfg["pwd"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=40) as s:
                s.ehlo()
                s.starttls(context=ssl.create_default_context())
                s.login(cfg["user"], cfg["pwd"])
                s.send_message(msg)
        return {"channel": "email", "status": "sent", "to": cfg["to"], "images": len(images or [])}
    except Exception as e:  # noqa: BLE001
        return {"channel": "email", "status": "error",
                "reason": f"{type(e).__name__}: {str(e)[:200]}"}


# ------------------------------------------------------------------- wecom
def _chunks(text, limit=3600):
    parts, cur = [], ""
    for ln in text.split("\n"):
        if len((cur + ln + "\n").encode()) > limit:
            if cur:
                parts.append(cur)
            cur = ln + "\n"
        else:
            cur += ln + "\n"
    if cur.strip():
        parts.append(cur)
    return parts or [text]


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


def send_all(subject, text_body, html_body=None, images=None, wecom_md=None):
    """Email gets the HTML (+charts); WeCom gets markdown (it cannot render images)."""
    out = []
    try:
        out.append(send_email(subject, text_body, html_body, images))
    except Exception as e:  # noqa: BLE001
        out.append({"channel": "email", "status": "error", "reason": str(e)[:200]})
    try:
        out.append(send_wecom(subject, wecom_md or text_body))
    except Exception as e:  # noqa: BLE001
        out.append({"channel": "wecom", "status": "error", "reason": str(e)[:200]})
    return out


if __name__ == "__main__":
    body = open("brief.md", encoding="utf-8").read()
    print(json.dumps(send_all("测试 - MarketRadar", body, md(body)), ensure_ascii=False, indent=1))