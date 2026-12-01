import json
import re
import requests
from bs4 import BeautifulSoup

try:
    import cloudscraper
except ImportError:  # pragma: no cover - optional fallback
    cloudscraper = None

_WL_TOKENS = (
    "WL", "GNWL", "CKWL", "PQWL", "RLWL", "RSWL", "RLGN", "GNRS", "PANEL",
)
_STATUS_RE = re.compile(
    r"(CNF|CONFIRMED|RAC(?:\s*/\s*|\s*)\d*|CANCELLED|CAN|REGRET|"
    r"(?:GNWL|CKWL|PQWL|RLWL|RSWL|RLGN|GNRS|PANEL)(?:\s*/\s*|\s*)\d*(?:\s*/\s*WL\s*\d+)?|"
    r"WL(?:\s*/\s*|\s*)\d*)",
    re.IGNORECASE,
)
_NOT_FOUND_RE = re.compile(
    r"FLUSHED PNR|PNR NOT YET GENERATED|PNR NOT FOUND|INVALID PNR|NO PNR",
    re.IGNORECASE,
)
_PNR_RE = re.compile(r"^\d{10}$")

CNF = "CNF"
RAC = "RAC"
WL = "WL"
CAN = "CAN"
UNKNOWN = "UNKNOWN"


def norm_kind(text) -> str:
    if not text:
        return UNKNOWN
    t = str(text).upper().strip()
    if "CNF" in t or "CONFIRMED" in t:
        return CNF
    if re.search(r"\bRAC\b", t) or t.startswith("RAC"):
        return RAC
    if "CANCEL" in t or re.search(r"\bCAN\b", t) or "REGRET" in t:
        return CAN
    if re.search(r"\bWL\b", t) or any(tok in t for tok in _WL_TOKENS) or "WAITLIST" in t or "WAIT LIST" in t:
        return WL
    return UNKNOWN


def norm_status(text) -> str:
    raw = re.sub(r"\s+", " ", str(text).strip())
    kind = norm_kind(raw)
    m = re.search(r"\d+", raw)
    if kind == CNF:
        return CNF
    if kind == RAC:
        return "RAC " + m.group(0) if m else "RAC"
    if kind == WL:
        slash = re.search(r"/\s*WL\s*/?\s*(\d+)", raw, re.IGNORECASE)
        wl = re.search(r"\bWL\s*/?\s*(\d+)", raw, re.IGNORECASE)
        if slash:
            num = slash.group(1)
        elif wl:
            num = wl.group(1)
        else:
            num = m.group(0) if m else None
        return "WL " + num if num else "WL"
    if kind == CAN:
        return CAN
    return raw


class PNRLookup:
    BASE = "https://www.railyatri.in"

    def __init__(self) -> None:
        self._session = None

    @property
    def session(self) -> requests.Session:
        if self._session is None:
            if cloudscraper is not None:
                s = cloudscraper.create_scraper(
                    browser={"browser": "chrome", "platform": "windows", "desktop": True}
                )
            else:
                s = requests.Session()
                s.headers.update({
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                })
            s.headers.update({
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
                "DNT": "1",
                "Connection": "keep-alive",
                "Upgrade-Insecure-Requests": "1",
            })
            self._session = s
        return self._session

    def get_pnr_data(self, pnr: str) -> dict:
        pnr = str(pnr).strip()
        if not _PNR_RE.match(pnr):
            return {"pnr": pnr, "found": False, "error": "Invalid PNR: must be exactly 10 digits."}

        page_url = f"{self.BASE}/pnr-status/{pnr}"
        try:
            r1 = self.session.get(page_url, timeout=30, headers={"Referer": page_url})
            if r1.status_code != 200:
                return {"pnr": pnr, "found": False, "error": f"RailYatri returned HTTP {r1.status_code}"}

            ready = self._check_ready(pnr, page_url)
            if not ready:
                return {
                    "pnr": pnr,
                    "found": False,
                    "error": "PNR not found / not yet generated / flushed (RailYatri get-status=false).",
                    "raw_html": r1.text,
                }

            r2 = self.session.get(page_url, timeout=30, headers={"Referer": page_url})
            html = r2.text if r2.status_code == 200 else r1.text
        except requests.RequestException as e:
            return {"pnr": pnr, "found": False, "error": f"Request failed: {e}"}

        if _NOT_FOUND_RE.search(html):
            return {"pnr": pnr, "found": False, "error": "PNR not found / flushed / not yet generated.", "raw_html": html}

        data = self._parse_results(html)
        data["pnr"] = pnr
        data["found"] = True
        data["source"] = self.BASE
        data["raw_html"] = html
        return data

    def _check_ready(self, pnr: str, referer: str) -> bool:
        try:
            r = self.session.get(
                f"{self.BASE}/get-status/{pnr}",
                timeout=15,
                headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"},
            )
            if r.status_code != 200:
                return False
            try:
                return bool(r.json().get("status"))
            except ValueError:
                return False
        except requests.RequestException:
            return False

    def _parse_results(self, html: str) -> dict:
        soup = _soup(html)
        data = {
            "train_number": None,
            "train_name": None,
            "journey_date": None,
            "source_station": None,
            "destination_station": None,
            "travel_class": None,
            "quota": None,
            "chart_prepared": None,
            "passengers": [],
            "statuses": [],
        }

        _extract_railyatri_dom(soup, data)

        scope = soup.select_one(".pnr-search-result-blk") or soup
        line_text = scope.get_text("\n", strip=True)
        text = re.sub(r"\s+", " ", line_text)

        if not data["train_number"]:
            data["train_number"] = _first(r"\bTrain\s*(?:No|Number)?\.?\s*:?\s*(\d{5})\b", text)
        if not data["journey_date"]:
            data["journey_date"] = _first(
                r"(\d{1,2}[-/ ]\w{3}[-/ ]\d{2,4}|\d{2}[-/]\d{2}[-/]\d{4})", text
            )

        if data["chart_prepared"] is None:
            m = re.search(r"chart\s*(?:status\s*)?:?\s*(not\s*prepared|prepared)", text, re.IGNORECASE)
            if m:
                data["chart_prepared"] = "not" not in m.group(1).lower()

        for pat, key in [
            (r"\bTrain\s*Name\s*:?[ \t]*\n?[ \t]*([A-Z0-9][A-Za-z0-9 .'-]{1,50})", "train_name"),
            (r"(?:From|Source|Boarding\s*Station)\s*:\s*\n?[ \t]*([A-Z][A-Za-z0-9 ()/'.,|-]{1,40})", "source_station"),
            (r"(?:To|Destination)\s*:\s*\n?[ \t]*([A-Z][A-Za-z0-9 ()/'.,|-]{1,40})", "destination_station"),
            (r"(?:Class|Coach\s*Class)\s*:\s*\n?[ \t]*([A-Z0-9]{1,3})\b", "travel_class"),
            (r"\bQuota\s*:\s*\n?[ \t]*([A-Za-z0-9 ()-]{2,20})", "quota"),
        ]:
            if not data[key]:
                val = _first(pat, line_text)
                if val:
                    data[key] = re.sub(r"\s+", " ", val).strip(" :")

        if not data["train_name"]:
            val = _first(r"\bTrain\s*:\s*\n?[ \t]*(?!No\b|Number\b)([A-Z][A-Za-z0-9 .'-]{2,40})", line_text)
            if val:
                data["train_name"] = re.sub(r"\s+", " ", val).strip(" :")

        if not data["passengers"]:
            data["passengers"] = _extract_passengers(scope)

        if data["passengers"]:
            statuses = []
            for p in data["passengers"]:
                for key in ("booking_status", "current_status"):
                    if p.get(key):
                        statuses.append(p[key])
            data["statuses"] = statuses
        else:
            status_scope = scope.select_one("#status") or scope
            status_text = re.sub(r"\s+", " ", status_scope.get_text(" ", strip=True))
            scanned = []
            for m in _STATUS_RE.finditer(status_text):
                kind = norm_kind(m.group(0))
                if kind != UNKNOWN:
                    scanned.append(norm_status(m.group(0)))
            data["statuses"] = scanned

        _merge_next_data(soup, data)
        return data


def _soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def _first(pattern: str, text: str):
    m = re.search(pattern, text, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _split_coach_berth(text: str):
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned or cleaned in {"--", "-", "N/A", "NA"}:
        return None, None
    parts = [p.strip() for p in re.split(r"[/,|]+", cleaned) if p.strip()]
    if len(parts) >= 2:
        return parts[0], parts[1]
    tokens = cleaned.split()
    if len(tokens) >= 2:
        return tokens[0], " ".join(tokens[1:])
    return cleaned, None


def _extract_railyatri_dom(soup: BeautifulSoup, data: dict) -> None:
    """Parse RailYatri's structured PNR result DOM (.pnr-search-result-blk)."""
    chart_el = soup.select_one(".chart-status-txt")
    if chart_el:
        ct = chart_el.get_text(" ", strip=True).lower()
        if "not prepared" in ct:
            data["chart_prepared"] = False
        elif "prepared" in ct:
            data["chart_prepared"] = True

    train_el = soup.select_one(".train-info a") or soup.select_one(".train-info")
    if train_el:
        t_txt = re.sub(r"\s+", " ", train_el.get_text(" ", strip=True))
        m = re.search(r"\b(\d{5})\b\s*[-‒–—]?\s*(.+)$", t_txt)
        if m:
            data["train_number"] = m.group(1)
            name = m.group(2).strip(" -‒–—:")
            if name:
                data["train_name"] = name

    for col in soup.select(".train-route > div, .boarding-detls > div"):
        lbl_el = col.select_one(".pnr-normal-font")
        val_el = col.select_one(".pnr-bold-txt")
        if not lbl_el or not val_el:
            continue
        lbl = lbl_el.get_text(" ", strip=True).upper()
        val = re.sub(r"\s+", " ", val_el.get_text(" ", strip=True))
        if not val:
            continue
        if lbl == "FROM":
            data["source_station"] = val
        elif lbl == "TO":
            data["destination_station"] = val
        elif "DAY OF BOARDING" in lbl or "BOARDING" in lbl:
            data["journey_date"] = val
        elif lbl == "CLASS":
            data["travel_class"] = val
        elif lbl == "QUOTA":
            data["quota"] = val

    pax_items = soup.select("ul.pasListUL > li.PNRPasList")
    if not pax_items:
        return

    passengers = []
    for idx, li in enumerate(pax_items, 1):
        cnt_el = li.select_one(".paxListCount")
        number = idx
        if cnt_el:
            cm = re.search(r"(\d+)", cnt_el.get_text(" ", strip=True))
            if cm:
                number = int(cm.group(1))

        cols = [
            re.sub(r"\s+", " ", el.get_text(" ", strip=True))
            for el in li.select(".PNR_status .statusType")
        ]
        if not cols:
            cols = [
                re.sub(r"\s+", " ", el.get_text(" ", strip=True))
                for el in li.select(".PNR_status > div")
            ]
        if not cols:
            continue

        booking_raw = cols[0] if len(cols) >= 1 else ""
        current_raw = cols[1] if len(cols) >= 2 else booking_raw
        cb_raw = cols[2] if len(cols) >= 3 else ""

        booking = norm_status(booking_raw) if booking_raw else None
        current = norm_status(current_raw) if current_raw else None
        kind = norm_kind(current_raw or booking_raw)
        coach, berth = _split_coach_berth(cb_raw)
        passengers.append({
            "number": number,
            "booking_status": booking,
            "current_status": current,
            "kind": kind,
            "coach": coach,
            "berth": berth,
            "raw": " | ".join(c for c in cols if c),
        })

    if passengers:
        data["passengers"] = passengers


def _merge_next_data(soup: BeautifulSoup, data: dict) -> None:
    """Fill missing fields from RailYatri's __NEXT_DATA__ payload if present."""
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return
    try:
        payload = json.loads(script.string)
    except (ValueError, TypeError):
        return
    props = payload.get("props", {}).get("pageProps", {})
    if not isinstance(props, dict):
        return
    pnr_info = props.get("pnrData") or props.get("pnr_data") or props
    if not isinstance(pnr_info, dict):
        return

    field_map = {
        "train_number": ("train_number", "trainNo", "train_no"),
        "train_name": ("train_name", "trainName"),
        "journey_date": ("journey_date", "doj", "journeyDate"),
        "source_station": ("source_station", "from_station", "src", "source"),
        "destination_station": ("destination_station", "to_station", "dest", "destination"),
        "travel_class": ("travel_class", "class", "journeyClass"),
        "quota": ("quota",),
    }
    for target_key, candidates in field_map.items():
        if data.get(target_key):
            continue
        for c in candidates:
            val = pnr_info.get(c)
            if val:
                data[target_key] = str(val).strip()
                break


def _extract_passengers(soup: BeautifulSoup) -> list:
    passengers = []
    seen_rows = set()
    groups = [table.find_all("tr") for table in soup.find_all("table")]
    orphan_rows = [tr for tr in soup.find_all("tr") if tr.find_parent("table") is None]
    if orphan_rows:
        groups.append(orphan_rows)

    for rows in groups:
        col_map = {}
        for row in rows:
            if id(row) in seen_rows:
                continue
            seen_rows.add(id(row))
            th_cells = row.find_all("th")
            cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
            if not cells:
                continue
            if th_cells:
                for idx, h in enumerate(cells):
                    hl = h.lower()
                    if "coach" in hl:
                        col_map["coach"] = idx
                    elif "berth" in hl or "seat" in hl:
                        col_map["berth"] = idx
                if not row.find_all("td"):
                    continue

            row_text = " ".join(cells)
            tokens = [m.group(0) for m in _STATUS_RE.finditer(row_text)]
            kinds = [norm_kind(t) for t in tokens]
            kinds = [k for k in kinds if k != UNKNOWN]
            if not kinds:
                continue
            number = None
            for cell in cells:
                cm = re.fullmatch(r"(?:Passenger\s*)?(\d+)", cell.strip(), re.IGNORECASE)
                if cm:
                    number = int(cm.group(1))
                    break
            nm = re.search(r"\b(?:Passenger|PAX)\s*(?:No\.?)?\s*(\d+)\b", row_text, re.IGNORECASE)
            if number is None and nm:
                number = int(nm.group(1))
            booking = norm_status(tokens[0]) if tokens else None
            current = norm_status(tokens[-1]) if tokens else None
            kind = kinds[-1]
            coach = _cell_after(cells, "coach") or _cell_at(cells, col_map.get("coach"))
            berth = _cell_after(cells, "berth") or _cell_at(cells, col_map.get("berth"))
            passengers.append({
                "number": number,
                "booking_status": booking,
                "current_status": current,
                "kind": kind,
                "coach": coach,
                "berth": berth,
                "raw": row_text,
            })
    passengers.sort(key=lambda p: (p["number"] is None, p["number"] or 0))
    return passengers


def _cell_at(cells: list, idx):
    if idx is not None and 0 <= idx < len(cells):
        val = cells[idx].strip()
        return val or None
    return None


def _cell_after(cells: list, label: str):
    for i, cell in enumerate(cells):
        if label.lower() in cell.lower() and i + 1 < len(cells):
            return cells[i + 1]
    return None
