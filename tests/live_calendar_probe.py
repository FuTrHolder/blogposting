"""Read-only public endpoint smoke probe, never calls posting or API keys."""
import logging
import sys
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from market_calendar import load_market_calendar, market_schedule_text, MarketCalendarUnavailable
from macro_calendar import fetch_secondary, verify_candidates, KST
from fact_reference import fetch_macro_calendar

logging.basicConfig(level=logging.INFO)
now = datetime.now(timezone.utc)
success = True
try:
    calendar = load_market_calendar(now)
    print("Exchange calendar verified:", market_schedule_text(calendar.reference(now)), flush=True)
except MarketCalendarUnavailable as e:
    print("::warning::Exchange calendar unavailable:", str(e), flush=True)
    success = False
rows = fetch_secondary(now)
print("Macro issuer/vendor parsed row counts:", dict(Counter(source for _, _, source in rows)), flush=True)
current = datetime.now(KST)
dashboard = fetch_macro_calendar(current)
accepted = verify_candidates(dashboard, rows, current)
print("Dashboard candidates:", len(dashboard), "Schedule statuses:",
      dict(Counter(event["verification_status"] for event in accepted)), flush=True)
if not dashboard:
    print("::warning::No usable public dashboard rows", flush=True)
if not rows:
    print("::warning::No macro source was parsed", flush=True)
    success = False
sys.exit(0 if success else 1)
