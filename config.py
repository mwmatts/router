import os
from pathlib import Path

TELEGRAM_BOT_TOKEN = os.environ["ROUTER_TELEGRAM_BOT_TOKEN"]
CORTEXSHELL_URL = os.environ.get("CORTEXSHELL_URL", "http://localhost:8100")
KIOS_DB_PATH = Path(os.environ.get("KIOS_DB_PATH", "/data/kios.db"))
KIOS_SOURCE = os.environ.get("KIOS_SOURCE", "/kios")
LEDGER_SOURCE = os.environ.get("LEDGER_SOURCE", "/ledger")

# KIOS module compatibility — db.py, evaluator.py, tis_runner.py import these from 'config'
DB_PATH = KIOS_DB_PATH
EVAL_MODEL = os.environ.get("EVAL_MODEL", "claude-sonnet-4-20250514")
CONTEXT_NOTION_PAGE_ID = "3289a095-90a3-816f-af52-cd07b54d627d"
