"""Pure Pegasus result-card parsing.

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

_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_DURATION_RE = re.compile(r"(\d+)\s*h\s*(\d+)\s*m", re.IGNORECASE)
_PRICE_SUFFIX_RE = re.compile(
    r"(\d[\d.,\s]*?)\s*(TL|TRY|₽|RUB|USD|\$|EUR|€)", re.IGNORECASE
)
_PRICE_PREFIX_RE = re.compile(
    r"(TL|TRY|₽|RUB|USD|\$|EUR|€)\s*(\d[\d.,\s]*)", re.IGNORECASE
)
_CURRENCIES: dict[str, str] = {
    "TL": "TRY",
    "TRY": "TRY",
    "₽": "RUB",
    "RUB": "RUB",
    "USD": "USD",
    "$": "USD",
    "EUR": "EUR",
    "€": "EUR",
}
_AIRPORTS: dict[str, Airport] = {
    "VKO": Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    "SVO": Airport("SVO", "MOW", "Europe/Moscow", "RU"),
    "DME": Airport("DME", "MOW", "Europe/Moscow", "RU"),
    "AYT": Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    "ESB": Airport("ESB", "ESB", "Europe/Istanbul", "TR"),
    "SAW": Airport("SAW", "IST", "Europe/Istanbul", "TR"),
    "IST": Airport("IST", "IST", "Europe/Istanbul", "TR"),
    "TLL": Airport("TLL", "TLL", "Europe/Tallinn", "EE"),
    "EVN": Airport("EVN", "EVN", "Asia/Yerevan", "AM"),
    "HEL": Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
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


def _price_from_text(text: str) -> tuple[int, str] | None:
    cleaned = text.strip()
    suffix = _PRICE_SUFFIX_RE.fullmatch(cleaned)
    if suffix is not None:
        amount_raw, currency_raw = suffix.group(1), suffix.group(2)
    else:
        prefix = _PRICE_PREFIX_RE.fullmatch(cleaned)
        if prefix is None:
            return None
        currency_raw, amount_raw = prefix.group(1), prefix.group(2)
    currency = _CURRENCIES.get(currency_raw.upper())
    if currency is None:
        return None
    amount_minor = _parse_amount_minor(amount_raw)
    if amount_minor is None:
        return None
    return (amount_minor, currency)


def _airport_for_code(code: str, fallback: Airport) -> Airport:
    return _AIRPORTS.get(code.strip().upper(), fallback)


def _duration_minutes(card_dets: list[Detection]) -> int | None:
    for det in sorted(card_dets, key=detection_center_y):
        if not det.text:
            continue
        match = _DURATION_RE.search(det.text)
        if match is not None:
            return int(match.group(1)) * 60 + int(match.group(2))
    return None


def parse_pegasus_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "pegasus",
) -> tuple[LegOffer, ...]:
    """Extract visible Pegasus result cards from OCR detections."""
    view = snapshot.view
    detections = [det for det in snapshot.detections if det.text]
    departures = sorted(
        (
            det
            for det in detections
            if _TIME_RE.fullmatch((det.text or "").strip())
            and relative_center(det, view.area, view)[0] < 0.45
            and relative_center(det, view.area, view)[1] > 0.30
        ),
        key=detection_center_y,
    )
    unique_departures: list[Detection] = []
    for det in departures:
        cy = detection_center_y(det)
        if (
            not unique_departures
            or abs(cy - detection_center_y(unique_departures[-1])) > 8
        ):
            unique_departures.append(det)

    offers: list[LegOffer] = []
    for index, dep_det in enumerate(unique_departures[:5]):
        dep_cy = detection_center_y(dep_det)
        next_cy = (
            detection_center_y(unique_departures[index + 1])
            if index + 1 < len(unique_departures)
            else 1e9
        )
        arr_dets = [
            det
            for det in detections
            if _TIME_RE.fullmatch((det.text or "").strip())
            and relative_center(det, view.area, view)[0] > 0.55
            and abs(detection_center_y(det) - dep_cy) <= 24
        ]
        if not arr_dets:
            continue
        arr_det = min(
            arr_dets, key=lambda det: abs(detection_center_y(det) - dep_cy)
        )
        card_dets = [
            det
            for det in detections
            if dep_cy - 60
            <= detection_center_y(det)
            < min(next_cy - 40, dep_cy + 250)
        ]
        price_candidates: list[tuple[float, int, str, Detection]] = []
        for det in card_dets:
            parsed = _price_from_text(det.text or "")
            if parsed is None:
                continue
            cy = detection_center_y(det)
            if cy <= dep_cy + 20:
                continue
            price_candidates.append((cy, parsed[0], parsed[1], det))
        if not price_candidates:
            continue
        price_candidates.sort(key=lambda item: item[0])
        _, amount_minor, currency, price_det = price_candidates[0]

        origin_det = next(
            (
                det
                for det in card_dets
                if re.fullmatch(r"[A-Z]{3}", (det.text or "").strip())
                and relative_center(det, view.area, view)[0] < 0.45
                and detection_center_y(det) < dep_cy
            ),
            None,
        )
        destination_det = next(
            (
                det
                for det in card_dets
                if re.fullmatch(r"[A-Z]{3}", (det.text or "").strip())
                and relative_center(det, view.area, view)[0] > 0.55
                and detection_center_y(det) < dep_cy
            ),
            None,
        )
        origin = _airport_for_code(
            (origin_det.text or "") if origin_det is not None else "",
            origin_airport,
        )
        destination = _airport_for_code(
            (destination_det.text or "") if destination_det is not None else "",
            destination_airport,
        )

        card_text = " ".join(_normalize_text(det.text or "") for det in card_dets)
        via_airports = re.findall(r"\bvia\s+[a-z]{3}\b", card_text)
        if "direct" in card_text:
            stops = 0
        else:
            stop_match = re.search(r"(\d+)\s*stop", card_text)
            if stop_match is not None:
                stops = int(stop_match.group(1))
            elif "connecting" in card_text:
                stops = 1
            elif via_airports:
                stops = len(via_airports)
            elif "layover" in card_text:
                stops = 1
            else:
                stops = 0

        duration_minutes = _duration_minutes(card_dets)
        dep_text = (dep_det.text or "").strip()
        arr_text = (arr_det.text or "").strip()
        dep_hour, dep_minute = map(int, dep_text.split(":"))
        arr_hour, arr_minute = map(int, arr_text.split(":"))
        dep_day = query.dates.start
        depart_local = datetime(
            dep_day.year,
            dep_day.month,
            dep_day.day,
            dep_hour,
            dep_minute,
            tzinfo=origin.zone,
        )
        if duration_minutes is not None:
            arrive_local = (
                depart_local + timedelta(minutes=duration_minutes)
            ).astimezone(destination.zone)
        else:
            arrive_local = datetime(
                dep_day.year,
                dep_day.month,
                dep_day.day,
                arr_hour,
                arr_minute,
                tzinfo=destination.zone,
            )
            if arrive_local.astimezone(timezone.utc) <= depart_local.astimezone(
                timezone.utc
            ):
                arrive_local += timedelta(days=1)

        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier="Pegasus Airlines",
                price=Money(amount_minor, currency),
                stops=stops,
                baggage=BaggageRule(checked_included=False),
                fare_key="pegasus_visible",
                retrieved_at=retrieved_at,
                confidence=min(
                    float(dep_det.score),
                    float(arr_det.score),
                    float(price_det.score),
                ),
                evidence_ref=f"pegasus-frame:{view.captured_ns}",
                passengers=query.passengers,
                cabin=query.cabin,
            )
        )
    return tuple(offers)


