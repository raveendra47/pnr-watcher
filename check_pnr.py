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


_PNR_ENV_RE = re.compile(r"^PNR_NUMBER(?:_(\d+))?$")


def _is_truthy(val: str | None) -> bool:
    return str(val or "").strip().lower() in {"1", "true", "yes", "on"}


def _get_pnrs() -> list[str]:
    """Read PNR_NUMBER and any numbered PNR_NUMBER_N environment variables."""
    configured = []
    for name, value in os.environ.items():
        match = _PNR_ENV_RE.fullmatch(name)
        if match and value.strip():
            order = 0 if match.group(1) is None else int(match.group(1))
            configured.append((order, name, value.strip()))

    configured.sort(key=lambda item: item[0])
    if not configured:
        raise ValueError("Set at least one PNR_NUMBER secret.")

    pnrs = []
    seen = set()
    for _, name, pnr in configured:
        if not re.fullmatch(r"\d{10}", pnr):
            raise ValueError(f"{name} must be a 10-digit number.")
        if pnr not in seen:
            pnrs.append(pnr)
            seen.add(pnr)
    return pnrs


def main() -> int:
    try:
        pnrs = _get_pnrs()
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    trigger = (os.environ.get("PNR_TRIGGER") or "periodic").strip()
    notify_raw = (os.environ.get("PNR_NOTIFY") or "console,telegram").strip()
    state_file = (os.environ.get("PNR_STATE_FILE") or "pnr_state.json").strip()
    test_alert = _is_truthy(os.environ.get("TEST_ALERT"))
    periodic = _is_truthy(os.environ.get("PNR_PERIODIC"))

    channels = parse_notify_channels(notify_raw)
    pl = PNRLookup()
    notifier = build_notifier(channels, raise_on_error=True)
    summaries = []
    had_error = False

    for pnr in pnrs:
        try:
            if test_alert:
                curr = send_test_alert(pl, pnr, notifier)
                clean = {k: v for k, v in curr.items() if k != "raw_html"}
                summaries.append({"test_alert_sent": channels, "pnr": pnr, "data": clean})
                continue

            summary = check_pnr_once(
                pl,
                pnr,
                state_file=state_file,
                trigger=trigger,
                notify=notifier,
                periodic=periodic,
            )
            if isinstance(summary.get("data"), dict):
                summary["data"] = {
                    k: v for k, v in summary["data"].items() if k != "raw_html"
                }
            summaries.append(summary)
        except Exception as exc:
            had_error = True
            print(f"Error processing PNR {pnr}: {exc}", file=sys.stderr)
            summaries.append({"pnr": pnr, "found": False, "error": str(exc)})

    print(json.dumps({"pnrs": summaries}, indent=2, default=str))

    if had_error:
        return 1
    if not test_alert and any(not summary.get("found") for summary in summaries):
        print("Error: One or more PNR lookups failed or were not found.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
