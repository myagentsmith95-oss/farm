"""Pure Wizz Air result-card parsing.

No phone/input logic lives here: OCR detections become normalized offers.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from farm.apps.geometry import detection_center_y, relative_center
from farm.apps.session import ScreenSnapshot
from farm.travel.model import Airport, BaggageRule, LegOffer, LegQuery, Money
from farm.vision.recognition import Detection

_TIME_RANGE_RE = re.compile(r"(\d{1,2}:\d{2})\s*[-\u2013\u2014]\s*(\d{1,2}:\d{2})")
_PRICE_FROM_RE = re.compile(r"from\s+([\d.,\s]+?)\s*EUR", re.IGNORECASE)
_DURATION_RE = re.compile(r"(\d+):(\d{2})\s*travel\s*time", re.IGNORECASE)

WIZZ_AIRPORTS: dict[str, Airport] = {
    "TLL": Airport("TLL", "TLL", "Europe/Tallinn", "EE"),
    "WAW": Airport("WAW", "WAW", "Europe/Warsaw", "PL"),
    "BUD": Airport("BUD", "BUD", "Europe/Budapest", "HU"),
    "VNO": Airport("VNO", "VNO", "Europe/Vilnius", "LT"),
    "TIA": Airport("TIA", "TIA", "Europe/Tirane", "AL"),
    "BOJ": Airport("BOJ", "BOJ", "Europe/Sofia", "BG"),
    "FCO": Airport("FCO", "ROM", "Europe/Rome", "IT"),
    "VCE": Airport("VCE", "VCE", "Europe/Rome", "IT"),
    "GDN": Airport("GDN", "GDN", "Europe/Warsaw", "PL"),
    "KRK": Airport("KRK", "KRK", "Europe/Warsaw", "PL"),
    "LTN": Airport("LTN", "LON", "Europe/London", "GB"),
}


def _normalize_text(value: str) -> str:
    return value.strip().casefold()


def _parse_amount_minor(raw: str) -> int | None:
    cleaned = re.sub(r"\s+", "", raw)
    if not cleaned or not any(ch.isdigit() for ch in cleaned):
        return None
    try:
        if "," in cleaned and "." in cleaned:
            decimal_sep = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
            thousand_sep = "." if decimal_sep == "," else ","
            value = Decimal(
                cleaned.replace(thousand_sep, "").replace(decimal_sep, ".")
            )
        else:
            sep = "," if "," in cleaned else ("." if "." in cleaned else "")
            if not sep:
                value = Decimal(cleaned)
            else:
                parts = cleaned.split(sep)
                if len(parts) > 2:
                    if len(parts[-1]) in (1, 2):
                        value = Decimal("".join(parts[:-1]) + "." + parts[-1])
                    else:
                        value = Decimal("".join(parts))
                elif len(parts[-1]) == 3:
                    value = Decimal("".join(parts))
                else:
                    value = Decimal(parts[0] + "." + parts[1])
    except Exception:  # noqa: BLE001 - malformed OCR price is a clean miss
        return None
    minor = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if minor <= 0:
        return None
    return minor


def parse_wizzair_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "wizzair",
) -> tuple[LegOffer, ...]:
    """Extract visible Wizz Air flight cards from result-screen OCR."""
    view = snapshot.view
    detections = [det for det in snapshot.detections if det.text]

    time_dets: list[Detection] = []
    for det in sorted(detections, key=detection_center_y):
        if _TIME_RANGE_RE.search(det.text or "") is None:
            continue
        cy = detection_center_y(det)
        if time_dets and abs(cy - detection_center_y(time_dets[-1])) <= 8:
            continue
        time_dets.append(det)

    offers: list[LegOffer] = []
    for index, time_det in enumerate(time_dets[:5]):
        match = _TIME_RANGE_RE.search(time_det.text or "")
        if match is None:
            continue
        dep_text, arr_text = match.group(1), match.group(2)
        dep_cy = detection_center_y(time_det)
        next_cy = (
            detection_center_y(time_dets[index + 1])
            if index + 1 < len(time_dets)
            else float("inf")
        )
        card_dets = [
            det
            for det in detections
            if dep_cy - 50
            <= detection_center_y(det)
            < min(next_cy - 25, dep_cy + 220)
        ]
        price_candidates: list[tuple[int, float, Detection]] = []
        for det in card_dets:
            price_match = _PRICE_FROM_RE.search(det.text or "")
            if price_match is None:
                continue
            amount_minor = _parse_amount_minor(price_match.group(1))
            if amount_minor is None:
                continue
            cy = detection_center_y(det)
            if cy <= dep_cy:
                continue
            price_candidates.append((amount_minor, cy, det))
        if not price_candidates:
            continue
        # Cards can show a struck-through "from" price and the active promo
        # price button; the active price is the lower one and the last row.
        amount_minor, _, price_det = min(
            price_candidates, key=lambda item: (item[0], -item[1])
        )

        duration_minutes: int | None = None
        for det in card_dets:
            duration_match = _DURATION_RE.search(det.text or "")
            if duration_match is not None:
                duration_minutes = (
                    int(duration_match.group(1)) * 60
                    + int(duration_match.group(2))
                )
                break

        dep_hour, dep_minute = map(int, dep_text.split(":"))
        arr_hour, arr_minute = map(int, arr_text.split(":"))
        dep_day = query.dates.start
        depart_local = datetime(
            dep_day.year,
            dep_day.month,
            dep_day.day,
            dep_hour,
            dep_minute,
            tzinfo=origin_airport.zone,
        )
        if duration_minutes is not None:
            arrive_local = (
                depart_local + timedelta(minutes=duration_minutes)
            ).astimezone(destination_airport.zone)
        else:
            arrive_local = datetime(
                dep_day.year,
                dep_day.month,
                dep_day.day,
                arr_hour,
                arr_minute,
                tzinfo=destination_airport.zone,
            )
            if arrive_local.astimezone(timezone.utc) <= depart_local.astimezone(
                timezone.utc
            ):
                arrive_local += timedelta(days=1)

        card_text = " ".join(_normalize_text(det.text or "") for det in card_dets)
        stop_match = re.search(r"(\d+)\s*stop", card_text)
        if stop_match is not None:
            stops = int(stop_match.group(1))
        elif "self-transfer" in card_text or "connection" in card_text:
            stops = 1
        else:
            stops = 0

        origin = origin_airport
        destination = destination_airport
        # Card headers do not always repeat airport codes; default to query
        # airports, but use visible IATA labels when present.
        code_dets = [
            det
            for det in card_dets
            if det.text and re.fullmatch(r"[A-Z]{3}", det.text.strip())
        ]
        for det in code_dets:
            rel_x, _ = relative_center(det, view.area, view)
            code = (det.text or "").strip().upper()
            if rel_x < 0.45 and code != origin.code and code in WIZZ_AIRPORTS:
                origin = WIZZ_AIRPORTS[code]
            elif rel_x > 0.55 and code != destination.code and code in WIZZ_AIRPORTS:
                destination = WIZZ_AIRPORTS[code]

        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier="Wizz Air",
                price=Money(amount_minor, "EUR"),
                stops=stops,
                baggage=BaggageRule(checked_included=False),
                fare_key="wizzair_visible",
                retrieved_at=retrieved_at,
                confidence=min(float(time_det.score), float(price_det.score)),
                evidence_ref=f"wizzair-frame:{view.captured_ns}",
                passengers=query.passengers,
                cabin=query.cabin,
            )
        )
    return tuple(offers)


