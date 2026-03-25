"""
main.py — Router: single Telegram entry point for SovereignClaw.

Routes:
  YouTube URL            → KIOS evaluation pipeline
  /status /stats /recent → ops (KIOS DB + CortexShell)
  /pending /approve /deny → CortexShell authorization management
  /broadcast             → governed broadcast (CortexShell auth required)
  /research              → Scout (stub)
  /build                 → Builder (stub)
  /recall                → Ledger (stub)
  /help                  → command reference

Bot: @SovereignClawSystem_Bot
"""

import json
import logging
import os
import re
import sys
import time
import asyncio
import sqlite3

import requests
from datetime import datetime, timezone

from config import CORTEXSHELL_URL, KIOS_DB_PATH, KIOS_SOURCE, LEDGER_SOURCE, TELEGRAM_BOT_TOKEN

# ── KIOS module imports (via bind-mounted source) ─────────────────────────────
sys.path.insert(0, KIOS_SOURCE)
import db
import evaluator
import transcript
import gcal
import tis_runner

# ── Ledger module import (via bind-mounted source) ────────────────────────────
sys.path.insert(0, LEDGER_SOURCE)
import ledger as ledger_module

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

TG_API = "https://api.telegram.org/bot{token}/{method}"

YOUTUBE_RE = re.compile(
    r"(https?://)?(www\.)?(youtube\.com/watch\?v=|youtu\.be/)[\w\-]+"
)

TIER_EMOJI = {
    "deep_watch": "🟢",
    "skim": "🟡",
    "summary_only": "🟠",
    "skip": "⚫",
    "DISCARD": "🔴",
}

HELP_TEXT = (
    "<b>SovereignClaw — Command Reference</b>\n\n"
    "<b>Content Evaluation</b>\n"
    "  Paste a YouTube URL — KIOS evaluates it\n\n"
    "<b>Status</b>\n"
    "  /status          — system health\n"
    "  /stats           — KIOS tier distribution\n"
    "  /recent [n]      — last n evaluations (default 5)\n\n"
    "<b>CortexShell</b>\n"
    "  /pending         — list pending auth requests\n"
    "  /approve &lt;id&gt;    — approve a pending action\n"
    "  /deny &lt;id&gt;       — deny a pending action\n\n"
    "<b>Governed Actions</b>\n"
    "  /broadcast &lt;msg&gt; — send message to all channels\n"
    "                     (requires CortexShell authorization)\n\n"
    "<b>Ledger</b>\n"
    "  /recall &lt;query&gt;  — search past KIOS evaluations\n"
    "  /channels        — top channels by evaluation count\n\n"
    "<b>Agents (coming soon)</b>\n"
    "  /research &lt;query&gt; — Scout: deep research\n"
    "  /build &lt;task&gt;    — Builder: execute a task\n"
)


# ── Telegram helpers ──────────────────────────────────────────────────────────

def tg(method: str, **kwargs) -> dict:
    url = TG_API.format(token=TELEGRAM_BOT_TOKEN, method=method)
    resp = requests.post(url, json=kwargs, timeout=15)
    resp.raise_for_status()
    return resp.json()


def send(chat_id: int, text: str, reply_markup=None) -> None:
    kwargs = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        kwargs["reply_markup"] = reply_markup
    tg("sendMessage", **kwargs)


# ── CortexShell helpers ───────────────────────────────────────────────────────

def cs_get(path: str) -> dict:
    resp = requests.get(f"{CORTEXSHELL_URL}{path}", timeout=10)
    resp.raise_for_status()
    return resp.json()


def cs_post(path: str, payload: dict) -> dict:
    resp = requests.post(f"{CORTEXSHELL_URL}{path}", json=payload, timeout=10)
    resp.raise_for_status()
    return resp.json()


# ── URL helpers ───────────────────────────────────────────────────────────────

def normalize_url(url: str) -> str:
    from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
    STRIP_PARAMS = {"si", "feature", "pp", "ab_channel", "utm_source",
                    "utm_medium", "utm_campaign", "utm_term", "utm_content"}
    parsed = urlparse(url)
    if parsed.netloc in ("www.youtube.com", "youtube.com") and parsed.path == "/watch":
        qs = parse_qs(parsed.query, keep_blank_values=True)
        clean_qs = {k: v for k, v in qs.items() if k not in STRIP_PARAMS}
        return urlunparse(parsed._replace(query=urlencode(clean_qs, doseq=True)))
    elif parsed.netloc in ("youtu.be",):
        return urlunparse(parsed._replace(query="", netloc="youtu.be"))
    return url


# ── KIOS message formatters ───────────────────────────────────────────────────

def build_spotcheck_section(item: dict) -> str:
    query = item.get("spotcheck_query", "")
    sources = item.get("spotcheck_sources", [])
    if not query and not sources:
        return ""
    lines = ["\n🔍 <b>Spot-Check</b>"]
    if query:
        lines.append(f"Query: <i>{query}</i>")
    if sources:
        lines.append(f"Sources found: {len(sources)}")
        for s in sources[:3]:
            title = s.get("title", "")
            url = s.get("url", "")
            if title and url:
                lines.append(f'• <a href="{url}">{title}</a>')
    return "\n".join(lines)


def build_process_message(item: dict, url: str = None) -> str:
    tier = item.get("tier", "unknown")
    tier_emoji = TIER_EMOJI.get(tier, "⚪")
    title = item.get("title", item.get("url", "Unknown"))
    channel = item.get("channel", "Unknown")
    evidence = item.get("evidence_density", "—")
    depth = item.get("depth_score", "—")
    bias = item.get("bias_score", "—")
    spotcheck = item.get("claim_spotcheck", "—")
    summary = item.get("summary", "—")
    reasoning = item.get("reasoning", "—")
    fallacies = item.get("fallacies_detected", [])
    fallacy_str = f"\n⚠️ Fallacies: {', '.join(fallacies)}" if isinstance(fallacies, list) and fallacies else ""
    source_link = f'\n🔗 <a href="{url}">Watch source</a>' if url else ""
    return (
        f"🧠 <b>KIOS — Gate Decision</b>\n\n"
        f"📌 <b>{title}</b>\n"
        f"📺 {channel}  |  {tier_emoji} <b>{tier}</b>\n"
        f"📊 Evidence: {evidence} | Depth: {depth} | Bias: {bias} | Spot-Check: {spotcheck}"
        f"{fallacy_str}\n\n"
        f"💡 {summary}\n\n"
        f"⚡ <i>{reasoning}</i>\n"
        f"{build_spotcheck_section(item)}"
        f"{source_link}\n\n"
        f"─────────────────────────"
    )


def build_discard_message(item: dict, url: str = None) -> str:
    title = item.get("title", item.get("url", "Unknown"))
    channel = item.get("channel", "Unknown")
    evidence = item.get("evidence_density", "—")
    depth = item.get("depth_score", "—")
    bias = item.get("bias_score", "—")
    spotcheck = item.get("claim_spotcheck", "—")
    reasoning = item.get("reasoning", "—")
    source_link = f'\n🔗 <a href="{url}">Watch source</a>' if url else ""
    return (
        f"🧠 <b>KIOS — Gate Decision: DISCARD</b>\n\n"
        f"📌 <b>{title}</b>\n"
        f"📺 {channel}\n"
        f"🔴 DISCARD  |  Evidence: {evidence} | Depth: {depth} | Bias: {bias} | Spot-Check: {spotcheck}\n\n"
        f"⚠️ {reasoning}\n"
        f"{build_spotcheck_section(item)}"
        f"{source_link}\n\n"
        f"─────────────────────────"
    )


def build_skim_message(item: dict, url: str = None) -> str:
    title = item.get("title", item.get("url", "Unknown"))
    channel = item.get("channel", "Unknown")
    evidence = item.get("evidence_density", "—")
    depth = item.get("depth_score", "—")
    bias = item.get("bias_score", "—")
    spotcheck = item.get("claim_spotcheck", "—")
    summary = item.get("summary", "—")
    source_link = f'\n🔗 <a href="{url}">Watch source</a>' if url else ""
    return (
        f"🧠 <b>KIOS — Gate Decision</b>\n\n"
        f"📌 <b>{title}</b>\n"
        f"📺 {channel}  |  🟡 <b>skim</b>\n"
        f"📊 Evidence: {evidence} | Depth: {depth} | Bias: {bias} | Spot-Check: {spotcheck}\n\n"
        f"💡 {summary}\n\n"
        f"🤖 <i>Skim-tier content — no executable action. Promote to deep_watch to extract.</i>\n"
        f"{source_link}\n\n"
        f"─────────────────────────"
    )


def build_keyboard(tier: str, url: str) -> dict | None:
    if tier == "DISCARD":
        return None
    elif tier == "deep_watch":
        buttons = [[
            {"text": "✅ Implement", "callback_data": f"implement|{url}"},
            {"text": "📅 Defer", "callback_data": f"defer|{url}"},
            {"text": "❌ Decline", "callback_data": f"decline|{url}"},
        ]]
    elif tier == "skim":
        buttons = [[
            {"text": "📅 Defer", "callback_data": f"defer|{url}"},
            {"text": "❌ Decline", "callback_data": f"decline|{url}"},
            {"text": "⬆️ Promote", "callback_data": f"promote|{url}"},
        ]]
    else:
        buttons = [[
            {"text": "📅 Defer", "callback_data": f"defer|{url}"},
            {"text": "❌ Decline", "callback_data": f"decline|{url}"},
        ]]
    return {"inline_keyboard": buttons}


def classify_signal_strength(item: dict) -> str | None:
    if item.get("tier") != "deep_watch":
        return None
    strong = (
        item.get("evidence_density") == "Dense"
        and item.get("depth_score") == "Deep"
        and item.get("bias_score") in ("Balanced", "Leaning")
        and item.get("claim_spotcheck") in ("Verified", "Not applicable")
    )
    return "strong" if strong else "ambiguous"


# ── KIOS pipeline ─────────────────────────────────────────────────────────────

def handle_url(chat_id: int, url: str) -> None:
    send(chat_id, f"⏳ Evaluating...\n<code>{url}</code>")
    db.init_db()

    existing = db.get_item(url)
    if existing:
        log.info("Duplicate URL — returning cached result: %s", url)
        send(chat_id, "ℹ️ Already evaluated — returning cached result.")
        item = existing
    else:
        try:
            meta = transcript.get_transcript(url)
        except Exception as exc:
            send(chat_id, f"❌ Transcript error: {exc}")
            return

        try:
            result = evaluator.evaluate(
                url=url,
                title=meta["title"],
                channel=meta["channel"],
                duration_sec=meta["duration_sec"],
                transcript=meta["transcript"],
            )
        except Exception as exc:
            send(chat_id, f"❌ Evaluation error: {exc}")
            return

        record = {"url": url, **meta, **result, "raw_eval": json.dumps(result)}
        db.upsert_item(record)
        item = record

    tier = item.get("tier", "unknown")

    if tier == "DISCARD":
        send(chat_id, build_discard_message(item, url))

    elif tier == "deep_watch":
        signal = classify_signal_strength(item)
        if signal == "strong":
            kios_gate_data = {
                "tier": tier,
                "evidence": item.get("evidence_density", "—"),
                "depth": item.get("depth_score", "—"),
                "bias": item.get("bias_score", "—"),
                "spot_check": item.get("claim_spotcheck", "—"),
                "reasoning": item.get("reasoning", ""),
            }
            try:
                asyncio.run(tis_runner.run_tis(url, kios_gate_data))
            except Exception as exc:
                log.error("TIS runner failed for %s: %s", url, exc)
                send(chat_id, f"⚠️ TIS extraction failed for <b>{item.get('title', url)}</b>.\nError logged.")
        else:
            send(chat_id, build_process_message(item, url), reply_markup=build_keyboard(tier, url))

    elif tier == "skim":
        _create_skim_output_page(item, url)
        send(chat_id, build_skim_message(item, url), reply_markup=build_keyboard(tier, url))

    else:
        send(chat_id, build_process_message(item, url), reply_markup=build_keyboard(tier, url))


def _create_skim_output_page(item: dict, url: str) -> bool:
    notion_token = os.environ.get("NOTION_API_KEY")
    if not notion_token:
        log.error("NOTION_API_KEY not set — cannot create skim output page.")
        return False

    title = item.get("title", url)
    channel = item.get("channel", "—")
    evidence = item.get("evidence_density", "—")
    depth = item.get("depth_score", "—")
    bias = item.get("bias_score", "—")
    spotcheck = item.get("claim_spotcheck", "—")
    reasoning = item.get("reasoning", "—")
    summary = item.get("summary", "—")

    page_content = (
        f"## 📊 KIOS Gate\n\n"
        f"**Tier:** skim\n"
        f"**Evidence Density:** {evidence}\n"
        f"**Depth and Reasoning Quality:** {depth}\n"
        f"**Bias and Framing:** {bias}\n"
        f"**Claim Spot-Check:** {spotcheck}\n"
        f"**Reasoning:** {reasoning}\n\n"
        f"---\n\n"
        f"## 🧠 Thesis\n\n"
        f"{summary}\n\n"
        f"---\n\n"
        f"## 🎯 Classification\n\n"
        f"**KIOS Attention Tier:** skim\n"
        f"**Gate Decision:** PROCESS\n"
        f"**Source:** {url}\n"
        f"**Channel:** {channel}\n"
    )

    INTELLIGENCE_OUTPUT_DS = "347b4855-e2ac-42cf-98a1-b9fb01303e49"
    headers = {
        "Authorization": f"Bearer {notion_token}",
        "Notion-Version": "2022-06-28",
        "Content-Type": "application/json",
    }

    dashboard_payload = {
        "parent": {"type": "data_source_id", "data_source_id": INTELLIGENCE_OUTPUT_DS},
        "properties": {
            "Source URL": {"title": [{"text": {"content": url}}]},
            "Content Title": {"rich_text": [{"text": {"content": title}}]},
            "Gate Decision": {"select": {"name": "PROCESS"}},
            "Activation Status": {"select": {"name": "Proposed"}},
            "Source Type": {"select": {"name": "YouTube"}},
            "Date Processed": {"date": {"start": datetime.now(timezone.utc).date().isoformat()}},
        },
    }

    try:
        resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=dashboard_payload, timeout=15)
        if resp.status_code == 200:
            dashboard_page_id = resp.json().get("id", "")
            child_payload = {
                "parent": {"page_id": dashboard_page_id},
                "properties": {"title": [{"text": {"content": f"[Skim] {title}"}}]},
                "children": [{"object": "block", "type": "paragraph", "paragraph": {
                    "rich_text": [{"type": "text", "text": {"content": page_content}}]
                }}],
            }
            child_resp = requests.post("https://api.notion.com/v1/pages", headers=headers, json=child_payload, timeout=15)
            if child_resp.status_code == 200:
                log.info("Skim output page created for: %s", title)
                return True
        log.error("Skim page error: %s", resp.text)
        return False
    except Exception as exc:
        log.error("Skim output page creation failed: %s", exc)
        return False


# ── Callback handler (inline buttons) ────────────────────────────────────────

def handle_callback(callback: dict) -> None:
    chat_id = callback["message"]["chat"]["id"]
    msg_id = callback["message"]["message_id"]
    raw_data = callback.get("data", "")

    if "|" in raw_data:
        data, url = raw_data.split("|", 1)
    else:
        data, url = raw_data, None

    db.init_db()

    if data == "decline":
        if url:
            db.set_override(url, "declined")
        reply = "❌ Declined. Entry logged."

    elif data == "defer":
        if url:
            db.set_override(url, "deferred")
            item = db.get_item(url)
            title = item.get("title", url) if item else url
            db.set_pending(chat_id, "defer_date", url, title)
        reply = "📅 When do you want to review this?\n\nExamples: <i>tomorrow, Friday, March 28, next week</i>"

    elif data == "promote":
        if url:
            with db._connect() as conn:
                conn.execute(
                    "UPDATE content_items SET tier = 'deep_watch', user_override = 'promoted' WHERE url = ?",
                    (url,),
                )
        reply = "⬆️ Promoted to deep_watch. Run full TIS extraction in next session."

    elif data == "implement":
        item = db.get_item(url) if url else None
        if item and item.get("user_override") == "implemented":
            reply = "ℹ️ Already implemented — skipping duplicate."
        elif item:
            try:
                notion_token = os.environ["NOTION_API_KEY"]
                payload = {
                    "parent": {"type": "data_source_id", "data_source_id": "c09c14dd-84f7-462c-b3cf-75fba66a42e7"},
                    "properties": {
                        "Action Title": {"title": [{"text": {"content": item.get("title", url)}}]},
                        "Action Type": {"select": {"name": "External Tool"}},
                        "Status": {"select": {"name": "Queued"}},
                        "Confidence": {"select": {"name": "Medium"}},
                        "Source URL": {"rich_text": [{"text": {"content": url}}]},
                        "Session Added": {"rich_text": [{"text": {"content": "SovereignClaw Router"}}]},
                        "Notes": {"rich_text": [{"text": {"content": f"Channel: {item.get('channel', '—')} | Tier: {item.get('tier', '—')}\n{item.get('summary', '')}"}}]},
                        "Date Added": {"date": {"start": datetime.now(timezone.utc).date().isoformat()}},
                    },
                }
                resp = requests.post(
                    "https://api.notion.com/v1/pages",
                    headers={
                        "Authorization": f"Bearer {notion_token}",
                        "Notion-Version": "2022-06-28",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=15,
                )
                if resp.status_code == 200:
                    db.set_override(url, "implemented")
                    reply = "✅ Added to Implementation Queue in Notion."
                else:
                    log.error("Notion API error: %s %s", resp.status_code, resp.text)
                    reply = f"❌ Notion error {resp.status_code}: {resp.json().get('message', 'unknown')}"
            except Exception as exc:
                log.error("Notion create failed: %s", exc)
                reply = f"❌ Failed to create Notion entry: {exc}"
        else:
            reply = "❌ Could not find item in DB to queue."

    else:
        reply = f"Unknown action: {data}"

    tg("answerCallbackQuery", callback_query_id=callback["id"], text=reply)
    tg("editMessageReplyMarkup", chat_id=chat_id, message_id=msg_id, reply_markup={"inline_keyboard": []})
    send(chat_id, reply)


# ── Ops command handlers ──────────────────────────────────────────────────────

def cmd_status(chat_id: int) -> None:
    lines = ["<b>SovereignClaw — System Status</b>\n"]
    try:
        data = cs_get("/health")
        lines.append(f"✅ CortexShell  <code>{data.get('time', '')[:19]}</code>")
    except Exception as exc:
        lines.append(f"❌ CortexShell  {exc}")
    try:
        with sqlite3.connect(KIOS_DB_PATH) as conn:
            n = conn.execute("SELECT COUNT(*) FROM content_items").fetchone()[0]
        lines.append(f"✅ KIOS DB  {n} items")
    except Exception as exc:
        lines.append(f"❌ KIOS DB  {exc}")
    send(chat_id, "\n".join(lines))


def cmd_stats(chat_id: int) -> None:
    if not KIOS_DB_PATH.exists():
        send(chat_id, "KIOS DB not found.")
        return
    with sqlite3.connect(KIOS_DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        total = conn.execute("SELECT COUNT(*) FROM content_items").fetchone()[0]
        rows = conn.execute(
            "SELECT tier, COUNT(*) as n FROM content_items GROUP BY tier ORDER BY n DESC"
        ).fetchall()
        cost = conn.execute("SELECT SUM(eval_cost_est) FROM content_items").fetchone()[0] or 0.0
    lines = [f"<b>KIOS Stats</b>  ({total} items evaluated)\n"]
    for r in rows:
        lines.append(f"  {r['tier'] or 'unknown'}: {r['n']}")
    lines.append(f"\nTotal cost: ${cost:.4f}")
    send(chat_id, "\n".join(lines))


def cmd_recent(chat_id: int, args: str) -> None:
    try:
        limit = int(args.strip()) if args.strip() else 5
    except ValueError:
        limit = 5
    limit = min(max(limit, 1), 20)
    if not KIOS_DB_PATH.exists():
        send(chat_id, "KIOS DB not found.")
        return
    with sqlite3.connect(KIOS_DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT title, channel, tier, summary, created_at "
            "FROM content_items ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    if not rows:
        send(chat_id, "No evaluations in DB yet.")
        return
    lines = [f"<b>Recent {limit} evaluations</b>\n"]
    for r in rows:
        emoji = TIER_EMOJI.get(r["tier"], "⚪")
        summary = (r["summary"] or "—")[:120]
        date = (r["created_at"] or "")[:10]
        lines.append(
            f"{emoji} <b>{r['title'] or 'Unknown'}</b>\n"
            f"   {r['channel'] or 'Unknown'}  |  {date}\n"
            f"   {summary}"
        )
    send(chat_id, "\n\n".join(lines))


def cmd_pending(chat_id: int) -> None:
    try:
        items = cs_get("/pending")
    except Exception as exc:
        send(chat_id, f"❌ CortexShell error: {exc}")
        return
    if not items:
        send(chat_id, "✅ No pending authorization requests.")
        return
    lines = [f"<b>Pending auth requests ({len(items)})</b>\n"]
    for item in items:
        lines.append(
            f"<code>{item['id']}</code>\n"
            f"  Agent: {item['agent']}  |  Action: {item['action']}\n"
            f"  {item.get('description', '')}\n"
            f"  Use /approve {item['id']} or /deny {item['id']}"
        )
    send(chat_id, "\n\n".join(lines))


def cmd_approve(chat_id: int, action_id: str) -> None:
    if not action_id:
        send(chat_id, "Usage: /approve &lt;action_id&gt;")
        return
    try:
        cs_post(f"/confirm/{action_id}", {"decision": "approved", "decided_by": "router_telegram"})
        send(chat_id, f"✅ Approved: <code>{action_id}</code>")
    except Exception as exc:
        send(chat_id, f"❌ Approve failed: {exc}")


def cmd_deny(chat_id: int, action_id: str) -> None:
    if not action_id:
        send(chat_id, "Usage: /deny &lt;action_id&gt;")
        return
    try:
        cs_post(f"/confirm/{action_id}", {"decision": "denied", "decided_by": "router_telegram"})
        send(chat_id, f"❌ Denied: <code>{action_id}</code>")
    except Exception as exc:
        send(chat_id, f"❌ Deny failed: {exc}")


def cmd_broadcast(chat_id: int, message: str) -> None:
    if not message.strip():
        send(chat_id, "Usage: /broadcast &lt;message&gt;")
        return
    try:
        auth = cs_post("/authorize", {
            "agent": "router",
            "action": "broadcast",
            "payload": {"message": message, "target": "all_channels"},
            "description": f"Broadcast to all channels: \"{message[:80]}\"",
        })
    except Exception as exc:
        send(chat_id, f"❌ CortexShell unreachable: {exc}")
        return
    action_id = auth["action_id"]
    send(
        chat_id,
        f"⏳ Authorization requested from CortexShell.\n"
        f"Action ID: <code>{action_id}</code>\n\n"
        f"Approve with: /approve {action_id}\n"
        f"Deny with:    /deny {action_id}",
    )
    for _ in range(60):
        time.sleep(5)
        try:
            status = cs_get(f"/pending/{action_id}")
        except Exception:
            continue
        decision = status.get("status")
        if decision == "approved":
            send(chat_id, f"📢 <b>Broadcast</b>\n{message}")
            return
        elif decision in ("denied", "expired"):
            send(chat_id, f"🚫 Broadcast {decision}: <code>{action_id}</code>")
            return
    send(chat_id, f"⏰ Broadcast timed out: <code>{action_id}</code>")


# ── Agent stubs ───────────────────────────────────────────────────────────────

def cmd_research(chat_id: int, args: str) -> None:
    send(chat_id, "🔬 <b>Scout</b> — deep research agent\n\n<i>Not yet built. Coming in a future build.</i>")


def cmd_build(chat_id: int, args: str) -> None:
    send(chat_id, "🔨 <b>Builder</b> — task execution agent\n\n<i>Not yet built. Coming in a future build.</i>")


def cmd_recall(chat_id: int, args: str) -> None:
    result = ledger_module.recall(args, KIOS_DB_PATH)
    send(chat_id, result)


def cmd_channels(chat_id: int) -> None:
    result = ledger_module.stats_by_channel(KIOS_DB_PATH)
    send(chat_id, result)


# ── Dispatch ──────────────────────────────────────────────────────────────────

def dispatch(chat_id: int, text: str) -> None:
    # Pending state check first (e.g. awaiting defer date)
    db.init_db()
    pending = db.get_pending(chat_id)
    if pending and pending["action"] == "defer_date":
        db.clear_pending(chat_id)
        defer_dt = gcal.parse_defer_date(text)
        if defer_dt is None:
            send(chat_id, "❓ Couldn't parse that date. Try: <i>tomorrow, Friday, March 28, next week</i>")
            db.set_pending(chat_id, "defer_date", pending["url"], pending["title"])
        else:
            link = gcal.create_defer_event(pending["title"], pending["url"], defer_dt)
            if link:
                send(
                    chat_id,
                    f"✅ Calendar event created for <b>{defer_dt.strftime('%A, %B %-d at %-I:%M %p')}</b>\n"
                    f"📌 {pending['title']}\n"
                    f'<a href="{link}">View in Google Calendar</a>',
                )
            else:
                send(
                    chat_id,
                    f"⚠️ Deferred to {defer_dt.strftime('%A, %B %-d')} but calendar event failed — "
                    f"check gcal OAuth setup (<code>python gcal.py --setup</code>).",
                )
        return

    # YouTube URL detection
    match = YOUTUBE_RE.search(text)
    if match:
        url = match.group(0)
        if not url.startswith("http"):
            url = "https://" + url
        url = normalize_url(url)
        handle_url(chat_id, url)
        return

    # Command dispatch
    if not text.startswith("/"):
        send(chat_id, "Paste a YouTube URL to evaluate it, or send /help for commands.")
        return

    parts = text.split(None, 1)
    cmd = parts[0].lower().split("@")[0]
    args = parts[1] if len(parts) > 1 else ""

    handlers = {
        "/help": lambda: send(chat_id, HELP_TEXT),
        "/start": lambda: send(chat_id, HELP_TEXT),
        "/status": lambda: cmd_status(chat_id),
        "/stats": lambda: cmd_stats(chat_id),
        "/recent": lambda: cmd_recent(chat_id, args),
        "/pending": lambda: cmd_pending(chat_id),
        "/approve": lambda: cmd_approve(chat_id, args.strip()),
        "/deny": lambda: cmd_deny(chat_id, args.strip()),
        "/broadcast": lambda: cmd_broadcast(chat_id, args),
        "/research": lambda: cmd_research(chat_id, args),
        "/build": lambda: cmd_build(chat_id, args),
        "/recall": lambda: cmd_recall(chat_id, args),
        "/channels": lambda: cmd_channels(chat_id),
    }

    handler = handlers.get(cmd)
    if handler:
        handler()
    else:
        send(chat_id, f"Unknown command: {cmd}\nSend /help for the command list.")


# ── Poll loop ─────────────────────────────────────────────────────────────────

def poll() -> None:
    offset = None
    log.info("SovereignClaw Router started. Polling for messages...")

    while True:
        try:
            params: dict = {"timeout": 30, "allowed_updates": ["message", "callback_query"]}
            if offset:
                params["offset"] = offset

            resp = requests.get(
                TG_API.format(token=TELEGRAM_BOT_TOKEN, method="getUpdates"),
                params=params,
                timeout=40,
            )
            resp.raise_for_status()
            updates = resp.json().get("result", [])

            for update in updates:
                offset = update["update_id"] + 1

                if "message" in update:
                    msg = update["message"]
                    chat_id = msg["chat"]["id"]
                    text = msg.get("text", "").strip()
                    if chat_id and text:
                        dispatch(chat_id, text)

                elif "callback_query" in update:
                    handle_callback(update["callback_query"])

        except KeyboardInterrupt:
            log.info("Router stopped.")
            break
        except Exception as exc:
            log.error("Poll error: %s", exc)
            time.sleep(5)


if __name__ == "__main__":
    poll()
