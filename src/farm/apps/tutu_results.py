"""Pure Tutu result-card parsing.

This module intentionally contains no phone/input logic: it turns OCR
detections from a Tutu results screen into normalized LegOffer objects.
Keeping it separate from screen navigation makes parser regressions testable
from saved OCR fixtures.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from farm.apps.geometry import detection_center_y, relative_center
from farm.apps.session import ScreenSnapshot
from farm.travel.model import (
    Airport,
    BaggageRule,
    LegOffer,
    LegQuery,
    Money,
)
from farm.vision.frames import FrameView
from farm.vision.ocr_fields import (
    RUSSIAN_MONTH_ABBREVIATIONS as _SHORT_MONTHS,
)
from farm.vision.recognition import Detection

_AIRPORT_LABELS: dict[str, Airport] = {
    # Specific Istanbul airport labels must be checked before the generic city.
    "сабиха": Airport("SAW", "IST", "Europe/Istanbul", "TR"),
    "стамбул-новый": Airport("IST", "IST", "Europe/Istanbul", "TR"),
    "стамбул": Airport("IST", "IST", "Europe/Istanbul", "TR"),
    "анкара": Airport("ESB", "ESB", "Europe/Istanbul", "TR"),
    "эсенбога": Airport("ESB", "ESB", "Europe/Istanbul", "TR"),
    "внуково": Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    "шереметьево": Airport("SVO", "MOW", "Europe/Moscow", "RU"),
    "домодедово": Airport("DME", "MOW", "Europe/Moscow", "RU"),
    "анталья": Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    "гданьск": Airport("GDN", "GDN", "Europe/Warsaw", "PL"),
    "хельсинки": Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
    "вантаа": Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
    "рига": Airport("RIX", "RIX", "Europe/Riga", "LV"),
    "париж": Airport("CDG", "PAR", "Europe/Paris", "FR"),
    "берлин": Airport("BER", "BER", "Europe/Berlin", "DE"),
    "звартноц": Airport("EVN", "EVN", "Asia/Yerevan", "AM"),
    "ереван": Airport("EVN", "EVN", "Asia/Yerevan", "AM"),
}
_MULTI_AIRPORT_CITIES = frozenset({"MOW"})
_CARRIER_ALIASES: dict[str, str] = {
    "победа": "Pobeda",
    "pobeda": "Pobeda",
    "southwind": "Southwind Airlines",
    "аэрофлот": "Aeroflot",
    "aeroflot": "Aeroflot",
    "s7": "S7 Airlines",
    "с7": "S7 Airlines",
    "pegasus": "Pegasus Airlines",
    "ajet": "AJet",
    "turkish airlines": "Turkish Airlines",
    "уральские": "Ural Airlines",
    "azerbaijan": "Azerbaijan Airlines (AZAL)",
    "azal": "Azerbaijan Airlines (AZAL)",
}
_NON_CARRIER_LABELS = (
    "раздельные билеты",
    "выбрать билет",
    "без багажа",
    "с багажом",
    "в пути",
    "пересад",
    "отзыв",
    "вантаа",
    "хельсинки",
    "москва",
    "шереметьево",
    "внуково",
    "домодедово",
    "прямой",
    "прямая",
    "эконом",
    "чартер",
    "багаж",
)
_PRICE_RE = re.compile(r"^([\d\s]+)[P₽]$")
_SEPARATE_HEADER = "раздельные билеты"


def _normalize_text(value: str) -> str:
    return value.strip().casefold()


def _match_airport_from_label(text: str) -> Airport | None:
    lowered = _normalize_text(text)
    for label, airport in _AIRPORT_LABELS.items():
        if label in lowered:
            return airport
    return None


def _airport_from_label(text: str, fallback: Airport) -> Airport:
    matched = _match_airport_from_label(text)
    return matched if matched is not None else fallback


def _carrier_from_text(text: str) -> str | None:
    lowered = _normalize_text(text)
    for alias, canonical in _CARRIER_ALIASES.items():
        if alias in lowered:
            return canonical
    return None


def _parse_clock(text: str) -> tuple[int, int] | None:
    match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", text.strip())
    if match is None:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _parse_duration_minutes(text: str) -> int | None:
    days_match = re.search(r"(\d+)\s*д", text)
    hours_match = re.search(r"(\d+)\s*ч", text)
    minutes_match = re.search(r"(\d+)\s*м", text)
    if days_match is None and hours_match is None and minutes_match is None:
        return None
    days = int(days_match.group(1)) if days_match else 0
    hours = int(hours_match.group(1)) if hours_match else 0
    minutes = int(minutes_match.group(1)) if minutes_match else 0
    return days * 1440 + hours * 60 + minutes


def _parse_arrival_datetime(
    text: str,
    *,
    query: LegQuery,
    destination: Airport,
) -> datetime | None:
    clock = _parse_clock(text)
    if clock is None:
        return None
    hour, minute = clock
    date_match = re.search(r"(\d{1,2})\s+([А-Яа-яЁёA-Za-z]+)", text)
    if date_match is None:
        return None
    day = int(date_match.group(1))
    month = _SHORT_MONTHS.get(date_match.group(2).casefold()[:3])
    if month is None:
        return None
    year = query.dates.start.year
    if (month, day) < (query.dates.start.month, query.dates.start.day):
        year += 1
    return datetime(year, month, day, hour, minute, tzinfo=destination.zone)


def _price_value(det: Detection) -> int | None:
    if not det.text:
        return None
    match = _PRICE_RE.fullmatch(det.text.strip())
    if match is None:
        return None
    amount = int(re.sub(r"\s+", "", match.group(1)))
    return amount if amount >= 500 else None


def _unique_departures(snapshot: ScreenSnapshot) -> list[Detection]:
    view = snapshot.view
    departures = sorted(
        (
            det
            for det in snapshot.detections
            if det.text
            and re.fullmatch(r"\d{2}:\d{2}", det.text.strip())
            and relative_center(det, view.area, view)[0] < 0.35
            and relative_center(det, view.area, view)[1] > 0.2
        ),
        key=detection_center_y,
    )
    unique: list[Detection] = []
    for det in departures:
        cy = detection_center_y(det)
        if not unique or abs(cy - detection_center_y(unique[-1])) > 8:
            unique.append(det)
    return unique


def _card_context(
    snapshot: ScreenSnapshot,
    dep_det: Detection,
    *,
    next_dep_cy: float | None,
    top_bound: float,
    bottom_limit: float,
) -> tuple[list[Detection], Detection | None] | None:
    view = snapshot.view
    height = view.height
    dep_cy = detection_center_y(dep_det)
    arr_dets = [
        det
        for det in snapshot.detections
        if det.text
        and _parse_clock(det.text) is not None
        and relative_center(det, view.area, view)[0] > 0.6
        and abs(detection_center_y(det) - dep_cy) <= 24
    ]
    if not arr_dets:
        return None
    arr_det = min(arr_dets, key=lambda det: abs(detection_center_y(det) - dep_cy))
    price_dets: list[tuple[float, int, Detection]] = []
    for det in snapshot.detections:
        if not det.text:
            continue
        amount = _price_value(det)
        if amount is None:
            continue
        rel_x, _ = relative_center(det, view.area, view)
        cy = detection_center_y(det)
        upper = (
            next_dep_cy - 4.0
            if next_dep_cy is not None
            else bottom_limit
        )
        if rel_x < 0.6 and dep_cy + 20.0 < cy < upper:
            price_dets.append((cy, amount, det))
    if not price_dets:
        return None
    price_dets.sort(key=lambda item: item[0])
    price_cy, _, _ = price_dets[0]
    card_bottom = min(price_cy + 0.085 * height, bottom_limit)
    card_dets = [
        det
        for det in snapshot.detections
        if det.text
        and top_bound <= detection_center_y(det) < card_bottom
    ]
    return card_dets, arr_det


def _label_in_row(
    detections: list[Detection],
    view: FrameView,
    *,
    dep_cy: float,
    price_cy: float,
    side: str,
) -> tuple[str, Airport | None]:
    height = view.height
    for det in sorted(detections, key=detection_center_y):
        if not det.text:
            continue
        cy = detection_center_y(det)
        if not (dep_cy + 0.01 * height < cy < price_cy):
            continue
        rel_x, _ = relative_center(det, view.area, view)
        if side == "left" and rel_x >= 0.45:
            continue
        if side == "right" and rel_x <= 0.6:
            continue
        airport = _match_airport_from_label(det.text)
        if airport is not None:
            return det.text, airport
    return "", None


def parse_tutu_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "tutu",
) -> tuple[LegOffer, ...]:
    """Extract complete visible flight cards from Tutu result OCR detections."""
    view = snapshot.view
    height = view.height
    departures = _unique_departures(snapshot)
    offers: list[LegOffer] = []
    previous_bottom: float | None = None
    for index, dep_det in enumerate(departures):
        dep_cy = detection_center_y(dep_det)
        next_dep_cy = (
            detection_center_y(departures[index + 1])
            if index + 1 < len(departures)
            else None
        )
        top_bound = (
            previous_bottom + 2.0
            if previous_bottom is not None
            else max(0.19 * height, dep_cy - 0.105 * height)
        )
        bottom_limit = (
            next_dep_cy - 0.02 * height
            if next_dep_cy is not None
            else height
        )
        context = _card_context(
            snapshot,
            dep_det,
            next_dep_cy=next_dep_cy,
            top_bound=top_bound,
            bottom_limit=bottom_limit,
        )
        if context is None:
            continue
        card_dets, arr_det = context
        if arr_det is None:
            continue
        price_dets = [
            (detection_center_y(det), _price_value(det), det)
            for det in card_dets
            if det.text
            and _price_value(det) is not None
            and relative_center(det, view.area, view)[0] < 0.6
            and detection_center_y(det) > dep_cy + 20.0
        ]
        if not price_dets:
            continue
        price_dets.sort(key=lambda item: item[0])
        price_cy, amount_rub, price_det = price_dets[0]
        if amount_rub is None or price_det is None:
            continue
        previous_bottom = price_cy + 0.085 * height

        # A card whose header was clipped off is partial; wait for a scrolled
        # snapshot where it is complete instead of inventing a carrier.
        header_dets = [
            det
            for det in card_dets
            if det.text
            and detection_center_y(det) < dep_cy - 0.015 * height
            and any(ch.isalpha() for ch in det.text)
        ]
        if not header_dets:
            continue

        origin_label, origin_match = _label_in_row(
            card_dets,
            view,
            dep_cy=dep_cy,
            price_cy=price_cy,
            side="left",
        )
        destination_label, destination_match = _label_in_row(
            card_dets,
            view,
            dep_cy=dep_cy,
            price_cy=price_cy,
            side="right",
        )
        if not origin_label or not destination_label:
            continue
        if origin_match is None:
            if origin_airport.city in _MULTI_AIRPORT_CITIES:
                continue
            origin = origin_airport
        else:
            origin = origin_match
        if destination_match is None:
            if destination_airport.city in _MULTI_AIRPORT_CITIES:
                continue
            destination = destination_airport
        else:
            destination = destination_match

        arr_text = (arr_det.text or "").strip()
        dep_clock = _parse_clock(dep_det.text or "")
        arr_clock = _parse_clock(arr_text)
        if dep_clock is None or arr_clock is None:
            continue
        dep_hour, dep_minute = dep_clock
        arr_hour, arr_minute = arr_clock

        card_texts = [det.text or "" for det in card_dets]
        carrier = "Unknown"
        for det in sorted(card_dets, key=detection_center_y):
            canonical = _carrier_from_text(det.text or "")
            if canonical is not None:
                carrier = canonical
                break
        direct_text = " ".join(card_texts).casefold()
        stops = 0
        if "пересад" in direct_text:
            stop_match = re.search(r"(\d+)\s*пересад", direct_text)
            stops = int(stop_match.group(1)) if stop_match else 1
        if "прямой" in direct_text or "прямая" in direct_text:
            stops = 0

        duration_text = next(
            (
                det.text or ""
                for det in card_dets
                if "в пути" in (det.text or "").casefold()
            ),
            "",
        )
        duration_minutes = _parse_duration_minutes(duration_text)
        dep_day = query.dates.start
        depart_local = datetime(
            dep_day.year,
            dep_day.month,
            dep_day.day,
            dep_hour,
            dep_minute,
            tzinfo=origin.zone,
        )
        arrive_local = _parse_arrival_datetime(
            arr_text,
            query=query,
            destination=destination,
        )
        if arrive_local is None and duration_minutes is not None:
            arrive_local = (
                depart_local.astimezone(timezone.utc)
                + timedelta(minutes=duration_minutes)
            ).astimezone(destination.zone)
        if arrive_local is None:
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
        fare_key = (
            "tutu_separate_tickets"
            if _SEPARATE_HEADER in direct_text
            else "tutu_visible"
        )
        checked_included = (
            "без багажа" not in direct_text
            and (
                "с багажом" in direct_text
                or re.search(r"багаж[^+]{0,40}включ", direct_text) is not None
            )
        )
        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier=carrier,
                price=Money(amount_rub * 100, "RUB"),
                stops=stops,
                baggage=BaggageRule(checked_included=checked_included),
                fare_key=fare_key,
                retrieved_at=retrieved_at,
                confidence=min(
                    float(getattr(dep_det, "score", 1.0)),
                    float(getattr(arr_det, "score", 1.0)),
                    float(getattr(price_det, "score", 1.0)),
                ),
                evidence_ref=f"tutu-frame:{view.captured_ns}",
                passengers=query.passengers,
                cabin=query.cabin,
            )
        )
    return tuple(offers)


def tutu_offer_key(offer: LegOffer) -> tuple[object, ...]:
    """Stable flight+fare identity used to merge overlapping result pages."""
    return (
        offer.origin.code,
        offer.destination.code,
        offer.depart_local.isoformat(),
        offer.arrive_local.isoformat(),
        offer.price.amount_minor,
        offer.price.currency,
        offer.stops,
        offer.fare_key,
        offer.baggage.checked_included,
    )


def merge_tutu_offers(offers: Iterable[LegOffer]) -> tuple[LegOffer, ...]:
    """Merge page offers, preferring a known carrier over OCR-unknown."""
    merged: dict[tuple[object, ...], LegOffer] = {}
    order: list[tuple[object, ...]] = []
    for offer in offers:
        key = tutu_offer_key(offer)
        current = merged.get(key)
        if current is None:
            merged[key] = offer
            order.append(key)
            continue
        if current.carrier == "Unknown" and offer.carrier != "Unknown":
            merged[key] = offer
        elif (
            current.carrier != "Unknown"
            and offer.carrier == "Unknown"
        ):
            continue
        elif offer.confidence > current.confidence:
            merged[key] = offer
    return tuple(merged[key] for key in order)
