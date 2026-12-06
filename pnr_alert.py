from email.message import EmailMessage
import html
import json
import os
from pathlib import Path
import smtplib
import socket
import sys
import time
import requests
import urllib3.util.connection as urllib3_cn

from pnr_lookup import CAN, CNF, RAC, UNKNOWN, WL, norm_kind, norm_status

_TRIGGERS = ("rac_to_cnf", "to_cnf", "any_change", "periodic")
_CHANNELS = ("console", "telegram", "email")
_OPEN_KINDS = {RAC, WL}


def status_map(data: dict) -> dict:
    if not data or not data.get("found"):
        return {}
    passengers = data.get("passengers") or []
    if passengers:
        out = {}
        for i, p in enumerate(passengers):
            key = f"p{p.get('number') if p.get('number') is not None else i}"
            kind = p.get("kind") or norm_kind(p.get("current_status"))
            out[key] = kind
        return out
    out = {}
    for i, s in enumerate(data.get("statuses") or []):
        kind = norm_kind(s)
        if kind != UNKNOWN:
            out[str(i)] = kind
    return out


def detail_map(data: dict) -> dict:
    """Return normalized exact passenger statuses (e.g. 'RAC 10', 'WL 15', 'CNF')."""
    if not data or not data.get("found"):
        return {}
    passengers = data.get("passengers") or []
    if passengers:
        out = {}
        for i, p in enumerate(passengers):
            key = f"p{p.get('number') if p.get('number') is not None else i}"
            cur = norm_status(p.get("current_status") or p.get("kind") or "")
            if cur:
                out[key] = cur
        return out
    return {str(i): norm_status(s) for i, s in enumerate(data.get("statuses") or []) if s}


def find_transitions(
    prev_map: dict,
    curr_map: dict,
    trigger: str = "rac_to_cnf",
    prev_details: dict | None = None,
    curr_details: dict | None = None,
) -> list:
    events = []
    for key, cur in curr_map.items():
        old = prev_map.get(key)
        if old is None:
            continue
        if old != cur:
            fire = False
            if trigger == "rac_to_cnf":
                fire = old == RAC and cur == CNF
            elif trigger == "to_cnf":
                fire = old in _OPEN_KINDS and cur == CNF
            elif trigger in ("any_change", "periodic"):
                fire = cur != UNKNOWN
            if fire:
                events.append({"key": key, "from": old, "to": cur})
        elif trigger in ("any_change", "periodic") and prev_details and curr_details:
            old_det = prev_details.get(key)
            cur_det = curr_details.get(key)
            if old_det and cur_det and old_det != cur_det and cur != UNKNOWN:
                events.append({"key": key, "from": old_det, "to": cur_det})
    return events


def is_done(data: dict, curr_map: dict) -> bool:
    if not data.get("found") or not curr_map:
        return False
    return not (set(curr_map.values()) & _OPEN_KINDS)


def _fmt_station(station: str | None) -> str:
    if not station:
        return "?"
    parts = [p.strip() for p in str(station).split("|") if p.strip()]
    if len(parts) == 2:
        return f"{parts[0]} ({parts[1]})"
    return str(station).strip()


def _status_emoji(kind: str | None) -> str:
    return {
        CNF: "✅",
        RAC: "🟡",
        WL: "🔴",
        CAN: "❌",
    }.get(kind or "", "ℹ️")


def format_alert_message(event: dict) -> tuple[str, str]:
    """Format a PNR alert event into a plain-text (subject, body) pair."""
    pnr = event.get("pnr", "")
    key = event.get("key", "")
    is_test = bool(event.get("test"))
    is_periodic = bool(event.get("periodic"))
    data = event.get("data") or {}

    if is_test:
        subject = f"PNR Test Alert: {pnr}"
        lines = [f"[PNR TEST ALERT] {pnr}"]
    elif is_periodic:
        subject = f"PNR Periodic Update: {pnr}"
        lines = [f"[PNR PERIODIC UPDATE] {pnr}"]
    else:
        subject = f"PNR Status {pnr}: {key} {event.get('from')} -> {event.get('to')}"
        lines = [f"[PNR ALERT] {pnr} {key}: {event.get('from')} -> {event.get('to')}"]

    lines.append("-" * 32)
    tnum = data.get("train_number") or ""
    tname = data.get("train_name") or ""
    if tnum or tname:
        lines.append(f"Train : {f'{tnum} {tname}'.strip()}")
    frm = data.get("source_station")
    to = data.get("destination_station")
    if frm or to:
        lines.append(f"Route : {_fmt_station(frm)} -> {_fmt_station(to)}")
    if data.get("journey_date"):
        lines.append(f"Date  : {data['journey_date']}")
    if data.get("travel_class"):
        lines.append(f"Class : {data['travel_class']}")
    if data.get("chart_prepared") is not None:
        lines.append(f"Chart : {'Prepared' if data['chart_prepared'] else 'Not Prepared'}")

    passengers = data.get("passengers") or []
    if passengers:
        lines.append("")
        for i, p in enumerate(passengers, 1):
            num = p.get("number") if p.get("number") is not None else i
            cur = p.get("current_status") or p.get("kind") or "?"
            cb = "/".join(x for x in (p.get("coach"), p.get("berth")) if x)
            extra = f" ({cb})" if cb else ""
            lines.append(f"Passenger {num}: {cur}{extra}")

    return subject, "\n".join(lines)


def format_telegram_html(event: dict) -> str:
    """Format a PNR alert event as a mobile-friendly Telegram HTML card."""
    esc = lambda v: html.escape(str(v), quote=False)
    pnr = esc(event.get("pnr", ""))
    key = event.get("key", "")
    is_test = bool(event.get("test"))
    is_periodic = bool(event.get("periodic"))
    data = event.get("data") or {}

    if is_test:
        header = "🚆 <b>PNR TEST ALERT</b>"
    elif is_periodic:
        header = "⏱️ <b>PNR PERIODIC UPDATE</b>"
    elif event.get("to") == CNF:
        header = f"🎉 <b>PNR CONFIRMED!</b>  <code>{esc(key)}: {esc(event.get('from'))} ➜ {esc(event.get('to'))}</code>"
    else:
        header = f"🚆 <b>PNR STATUS UPDATE</b>  <code>{esc(key)}: {esc(event.get('from'))} ➜ {esc(event.get('to'))}</code>"

    lines = [
        header,
        "━━━━━━━━━━━━━━━━━━━━",
        f"<b>PNR:</b> <code>{pnr}</code>",
    ]

    tnum = data.get("train_number") or ""
    tname = data.get("train_name") or ""
    if tnum or tname:
        train_lbl = f"{tnum} · {tname}".strip(" ·") if tnum and tname else (tnum or tname)
        lines.append(f"<b>Train:</b> {esc(train_lbl)}")

    frm = data.get("source_station")
    to = data.get("destination_station")
    if frm or to:
        lines.append(f"<b>Route:</b> {esc(_fmt_station(frm))} ➜ {esc(_fmt_station(to))}")

    date_part = f"<b>Date:</b> {esc(data['journey_date'])}" if data.get("journey_date") else ""
    cls_part = f"<b>Class:</b> {esc(data['travel_class'])}" if data.get("travel_class") else ""
    if date_part and cls_part:
        lines.append(f"{date_part}  |  {cls_part}")
    elif date_part or cls_part:
        lines.append(date_part or cls_part)

    if data.get("chart_prepared") is not None:
        chart_lbl = "✅ Prepared" if data["chart_prepared"] else "⏳ Not Prepared"
        lines.append(f"<b>Chart:</b> {chart_lbl}")

    passengers = data.get("passengers") or []
    if passengers:
        lines.append("")
        lines.append("<b>Passengers</b>")
        for i, p in enumerate(passengers, 1):
            num = p.get("number") if p.get("number") is not None else i
            cur = p.get("current_status") or p.get("kind") or "?"
            kind = p.get("kind") or norm_kind(cur)
            badge = _status_emoji(kind)
            details = []
            if p.get("booking_status"):
                details.append(f"Booked: {esc(p['booking_status'])}")
            cb = " · ".join(esc(x) for x in (p.get("coach"), p.get("berth")) if x)
            if cb:
                details.append(cb)
            extra = f"  <i>({', '.join(details)})</i>" if details else ""
            lines.append(f"• P{num}: {badge} <b>{esc(cur)}</b>{extra}")

    return "\n".join(lines)


def console_notify(event: dict) -> None:
    _, body = format_alert_message(event)
    print(body, flush=True)
    try:
        import winsound
        winsound.Beep(1000, 300)
    except Exception:
        pass


def _post_json(
    url: str,
    payload: dict,
    timeout: int = 15,
    force_ipv4: bool = False,
) -> requests.Response:
    if not force_ipv4:
        return requests.post(url, json=payload, timeout=timeout)
    orig_gai = urllib3_cn.allowed_gai_family
    urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
    try:
        return requests.post(url, json=payload, timeout=timeout)
    finally:
        urllib3_cn.allowed_gai_family = orig_gai


def send_telegram(
    message: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
    parse_mode: str | None = "HTML",
    max_attempts: int = 4,
    timeout: int = 15,
) -> None:
    """Send a notification message via Telegram Bot API with retries and IPv4 fallback."""
    token = (bot_token or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
    cid = (chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
    if not token or not cid:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set for Telegram alerts.")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": cid, "text": message}
    if parse_mode:
        payload["parse_mode"] = parse_mode

    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        # Attempt 1 uses default routing; retries force IPv4 to avoid IPv6 TLS resets on CI runners
        force_ipv4 = attempt > 1
        try:
            resp = _post_json(url, payload, timeout=timeout, force_ipv4=force_ipv4)
            status_code = getattr(resp, "status_code", None)
            if status_code in (429, 500, 502, 503, 504):
                last_exc = requests.HTTPError(
                    f"Telegram HTTP {status_code}: {getattr(resp, 'text', '')}",
                    response=resp,
                )
                if attempt < max_attempts:
                    headers = getattr(resp, "headers", None) or {}
                    try:
                        retry_after = float(headers.get("Retry-After", 0))
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    time.sleep(max(retry_after, float(2 ** attempt)))
                    continue
                raise last_exc
            if isinstance(status_code, int) and status_code >= 400:
                raise requests.HTTPError(
                    f"Telegram HTTP {status_code}: {getattr(resp, 'text', '')}",
                    response=resp,
                )
            resp.raise_for_status()
            return
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            last_exc = exc
            if attempt < max_attempts:
                time.sleep(2 ** attempt)

    assert last_exc is not None
    raise last_exc


def send_email(
    subject: str,
    body: str,
    smtp_host: str | None = None,
    smtp_port: int | None = None,
    smtp_user: str | None = None,
    smtp_pass: str | None = None,
    to_addr: str | None = None,
) -> None:
    """Send an email notification via SMTP (SSL on 465 or STARTTLS on 587)."""
    host = (smtp_host or os.environ.get("SMTP_HOST", "smtp.gmail.com")).strip()
    port = int(smtp_port if smtp_port is not None else os.environ.get("SMTP_PORT", "465"))
    user = (smtp_user or os.environ.get("SMTP_USER", "")).strip()
    password = (smtp_pass or os.environ.get("SMTP_PASS", "")).strip()
    recipient = (to_addr or os.environ.get("ALERT_EMAIL_TO", "") or user).strip()

    if not user or not password or not recipient:
        raise ValueError("SMTP_USER, SMTP_PASS, and ALERT_EMAIL_TO (or SMTP_USER) must be set for Email alerts.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = recipient
    msg.set_content(body)

    if port == 587:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP_SSL(host, port, timeout=20) as server:
            server.login(user, password)
            server.send_message(msg)


def parse_notify_channels(raw: str | None) -> list[str]:
    if not raw:
        return ["console"]
    tokens = [t.strip().lower() for t in raw.split(",") if t.strip()]
    if not tokens:
        return ["console"]
    channels: list[str] = []
    for tok in tokens:
        if tok == "all":
            for c in _CHANNELS:
                if c not in channels:
                    channels.append(c)
        elif tok in _CHANNELS:
            if tok not in channels:
                channels.append(tok)
        else:
            raise ValueError(f"Invalid notify channel '{tok}'. Valid: {', '.join(_CHANNELS)}, all")
    return channels


def build_notifier(
    channels: list[str] | tuple[str, ...] = ("console",),
    raise_on_error: bool = False,
):
    """Build a multi-channel notify(event) callback."""
    selected = list(channels) or ["console"]

    def _notify(event: dict) -> None:
        subject, body = format_alert_message(event)
        errors: list[Exception] = []
        for ch in selected:
            try:
                if ch == "console":
                    console_notify(event)
                elif ch == "telegram":
                    send_telegram(format_telegram_html(event), parse_mode="HTML")
                elif ch == "email":
                    send_email(subject, body)
            except Exception as exc:
                errors.append(exc)
                print(f"[PNR ALERT ERROR] {ch} failed: {exc}", file=sys.stderr, flush=True)
        if errors and raise_on_error:
            raise errors[0]

    return _notify


def check_pnr_once(
    pnr_lookup,
    pnr: str,
    state_file: str | os.PathLike = "pnr_state.json",
    trigger: str = "rac_to_cnf",
    notify=None,
    fetch=None,
    periodic: bool = False,
) -> dict:
    """Run a single PNR check against persisted state, alerting on transitions or periodic updates."""
    if trigger not in _TRIGGERS:
        raise ValueError(f"Invalid trigger '{trigger}'. Valid: {', '.join(_TRIGGERS)}")
    pnr = str(pnr).strip()
    fetch = fetch or pnr_lookup.get_pnr_data
    notify = notify or console_notify
    path = Path(state_file)
    send_periodic = periodic or trigger == "periodic"

    state: dict = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except (ValueError, OSError):
            state = {}

    curr = fetch(pnr)
    curr_map = status_map(curr)
    curr_details = detail_map(curr)
    prev_entry = state.get(pnr) or {}
    prev_map = prev_entry.get("map") if isinstance(prev_entry, dict) else None
    prev_details = prev_entry.get("details") if isinstance(prev_entry, dict) else None

    events = []
    if prev_map and curr.get("found"):
        for ev in find_transitions(prev_map, curr_map, trigger, prev_details=prev_details, curr_details=curr_details):
            payload = {**ev, "pnr": pnr, "data": curr}
            notify(payload)
            events.append(ev)

    if send_periodic and curr.get("found") and not events:
        ev = {"key": "periodic", "from": "", "to": "", "periodic": True}
        notify({**ev, "pnr": pnr, "data": curr})
        events.append(ev)

    if curr.get("found"):
        if path.parent and str(path.parent) != ".":
            path.parent.mkdir(parents=True, exist_ok=True)
        state[pnr] = {
            "map": curr_map,
            "details": curr_details,
            "statuses": curr.get("statuses") or [],
            "updated_at": int(time.time()),
        }
        path.write_text(json.dumps(state, indent=2), encoding="utf-8")

    return {
        "pnr": pnr,
        "found": bool(curr.get("found")),
        "initialized": prev_map is None and bool(curr.get("found")),
        "events": events,
        "done": is_done(curr, curr_map),
        "data": curr,
    }


def send_test_alert(pnr_lookup, pnr: str, notify, fetch=None) -> dict:
    """Fetch current PNR status and immediately dispatch a test alert."""
    pnr = str(pnr).strip()
    fetch = fetch or pnr_lookup.get_pnr_data
    curr = fetch(pnr)
    if not curr.get("found"):
        raise RuntimeError(curr.get("error") or f"Failed to fetch PNR {pnr}")
    notify({"pnr": pnr, "key": "test", "from": "", "to": "", "test": True, "data": curr})
    return curr


def watch_pnr(
    pnr_lookup,
    pnr: str,
    interval: float = 300.0,
    trigger: str = "rac_to_cnf",
    max_polls: int | None = None,
    notify=None,
    fetch=None,
    sleep=time.sleep,
    periodic: bool = False,
) -> dict:
    if trigger not in _TRIGGERS:
        raise ValueError(f"Invalid trigger '{trigger}'. Valid: {', '.join(_TRIGGERS)}")
    pnr = str(pnr).strip()
    fetch = fetch or pnr_lookup.get_pnr_data
    notify = notify or console_notify
    send_periodic = periodic or trigger == "periodic"

    prev_map: dict = {}
    prev_details: dict = {}
    prev_data: dict | None = None
    polls = 0

    while True:
        curr = fetch(pnr)
        curr_map = status_map(curr)
        curr_details = detail_map(curr)

        events = []
        if prev_data is not None:
            for ev in find_transitions(prev_map, curr_map, trigger, prev_details=prev_details, curr_details=curr_details):
                notify({**ev, "pnr": pnr, "data": curr})
                events.append(ev)

        if send_periodic and curr.get("found") and not events:
            notify({"pnr": pnr, "key": "periodic", "from": "", "to": "", "periodic": True, "data": curr})

        if is_done(curr, curr_map):
            return curr

        prev_map = curr_map
        prev_details = curr_details
        prev_data = curr
        polls += 1
        if max_polls is not None and polls >= max_polls:
            return curr
        sleep(interval)
