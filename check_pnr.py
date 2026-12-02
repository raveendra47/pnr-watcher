"""Standalone PNR alert runner for GitHub Actions and scheduled jobs."""

import json
import os
import re
import sys

from pnr_alert import (
    build_notifier,
    check_pnr_once,
    parse_notify_channels,
    send_test_alert,
)
from pnr_lookup import PNRLookup


def _is_truthy(val: str | None) -> bool:
    return str(val or "").strip().lower() in {"1", "true", "yes", "on"}


def main() -> int:
    pnr = os.environ.get("PNR_NUMBER", "").strip()
    if not re.fullmatch(r"\d{10}", pnr):
        print("Error: PNR_NUMBER must be a 10-digit number.", file=sys.stderr)
        return 2

    trigger = (os.environ.get("PNR_TRIGGER") or "periodic").strip()
    notify_raw = (os.environ.get("PNR_NOTIFY") or "console,telegram").strip()
    state_file = (os.environ.get("PNR_STATE_FILE") or "pnr_state.json").strip()
    test_alert = _is_truthy(os.environ.get("TEST_ALERT"))
    periodic = _is_truthy(os.environ.get("PNR_PERIODIC"))

    channels = parse_notify_channels(notify_raw)
    pl = PNRLookup()

    if test_alert:
        notifier = build_notifier(channels, raise_on_error=True)
        curr = send_test_alert(pl, pnr, notifier)
        clean = {k: v for k, v in curr.items() if k != "raw_html"}
        print(json.dumps({"test_alert_sent": channels, "pnr": pnr, "data": clean}, indent=2, default=str))
        return 0

    notifier = build_notifier(channels, raise_on_error=True)
    summary = check_pnr_once(pl, pnr, state_file=state_file, trigger=trigger, notify=notifier, periodic=periodic)
    if isinstance(summary.get("data"), dict):
        summary["data"] = {k: v for k, v in summary["data"].items() if k != "raw_html"}
    print(json.dumps(summary, indent=2, default=str))

    if not summary.get("found"):
        print("Error: PNR lookup failed or PNR not found.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
