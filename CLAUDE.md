# Router
# Claude Code Project File

## What Router Is

Router is the single Telegram entry point for SovereignClaw. It replaces
@KIOSClaw_bot and @CortexOperatorBot with one unified bot: @SovereignClawSystem_Bot.

Router does NOT contain agent logic of its own. It routes messages to the
right agent and absorbs existing bot functionality until each agent is built.

---

## Scope

Router handles:
1. **YouTube URLs** — triggers KIOS evaluation pipeline (absorbs @KIOSClaw_bot)
2. **Ops commands** — /status, /stats, /recent, /pending, /approve, /deny, /broadcast
   (absorbs @CortexOperatorBot / Operator agent)
3. **Agent stubs** — /research (Scout), /build (Builder), /recall (Ledger)
   These return "not yet built" until each agent is implemented

Router does NOT:
- Contain evaluation logic (imports KIOS modules via bind mount)
- Run its own DB (shares kios_data volume read/write for KIOS operations)
- Store agent state of its own

---

## Files

| File | Purpose |
|---|---|
| main.py | Poll loop + dispatch + all command handlers |
| config.py | Token, CortexShell URL, KIOS DB path, KIOS source path |
| requirements.txt | Dependencies |
| Dockerfile | Container build |
| docker-compose.yml | Service definition |
| .env.example | Environment variable template |

---

## Environment Variables

ROUTER_TELEGRAM_BOT_TOKEN  — Telegram bot token (@SovereignClawSystem_Bot)
CORTEXSHELL_URL            — CortexShell base URL (default: http://localhost:8100)
KIOS_DB_PATH               — Path to KIOS SQLite DB (default: /data/kios.db)
KIOS_SOURCE                — Path to KIOS source directory (default: /kios)

---

## Docker Notes

- `kios_data` volume: shared named volume (created by KIOS docker-compose)
- `/home/matt/alte/kios` bind-mounted as `/kios` (read-only) — Router imports
  KIOS Python modules (db, evaluator, transcript, gcal, tis_runner) from here
- `network_mode: host` — reaches CortexShell on localhost:8100
- `kios_data` is `external: true` — not created by this compose file

---

## KIOS Module Import

Router imports KIOS modules at runtime via sys.path:

    sys.path.insert(0, KIOS_SOURCE)  # /kios (bind mount)
    import db, evaluator, transcript, gcal, tis_runner

This avoids duplicating KIOS logic. Any update to KIOS modules is immediately
reflected in Router without a rebuild.

---

## Telegram Bot

@SovereignClawSystem_Bot — add token to .env as ROUTER_TELEGRAM_BOT_TOKEN

---

## Agent Roster

| Agent | Status |
|---|---|
| Router (this) | Live |
| Operator (@CortexOperatorBot) | Live — will be retired once Router is verified |
| Scout | Not built — /research returns stub |
| Builder | Not built — /build returns stub |
| Ledger | Not built — /recall returns stub |
