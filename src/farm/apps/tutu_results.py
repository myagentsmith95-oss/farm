"""Pure Tutu result-card parsing.

This module intentionally contains no phone/input logic: it turns OCR
detections from a Tutu results screen into normalized LegOffer objects.
Keeping it separate from screen navigation makes parser regressions testable
from saved OCR fixtures.
"""

from __future__ import annotations

import re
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
from farm.vision.ocr_fields import (
    RUSSIAN_MONTH_ABBREVIATIONS as _SHORT_MONTHS,
)
from farm.vision.recognition import Detection

_AIRPORT_LABELS: dict[str, Airport] = {
    "внуково": Airport("VKO", "MOW", "Europe/Moscow", "RU"),
    "шереметьево": Airport("SVO", "MOW", "Europe/Moscow", "RU"),
    "домодедово": Airport("DME", "MOW", "Europe/Moscow", "RU"),
    "анталья": Airport("AYT", "AYT", "Europe/Istanbul", "TR"),
    "стамбул": Airport("IST", "IST", "Europe/Istanbul", "TR"),
    "сабиха": Airport("SAW", "IST", "Europe/Istanbul", "TR"),
    "гданьск": Airport("GDN", "GDN", "Europe/Warsaw", "PL"),
    "хельсинки": Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
    "вантаа": Airport("HEL", "HEL", "Europe/Helsinki", "FI"),
    "рига": Airport("RIX", "RIX", "Europe/Riga", "LV"),
    "париж": Airport("CDG", "PAR", "Europe/Paris", "FR"),
    "берлин": Airport("BER", "BER", "Europe/Berlin", "DE"),
}
_CARRIER_ALIASES: dict[str, str] = {
    "победа": "Pobeda",
    "pobeda": "Pobeda",
    "southwind": "Southwind Airlines",
    "аэрофлот": "Aeroflot",
    "aeroflot": "Aeroflot",
    "s7": "S7 Airlines",
    "pegasus": "Pegasus Airlines",
    "ajet": "AJet",
    "turkish airlines": "Turkish Airlines",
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
)


def _normalize_text(value: str) -> str:
    return value.strip().casefold()


def _airport_from_label(text: str, fallback: Airport) -> Airport:
    lowered = _normalize_text(text)
    for label, airport in _AIRPORT_LABELS.items():
        if label in lowered:
            return airport
    return fallback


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


def parse_tutu_offers(
    snapshot: ScreenSnapshot,
    *,
    query: LegQuery,
    origin_airport: Airport,
    destination_airport: Airport,
    retrieved_at: datetime,
    source: str = "tutu",
) -> tuple[LegOffer, ...]:
    """Extract visible flight cards from Tutu result-screen OCR detections."""
    view = snapshot.view
    detections = snapshot.detections
    departures = sorted(
        (
            det
            for det in detections
            if det.text
            and re.fullmatch(r"\d{2}:\d{2}", det.text.strip())
            and relative_center(det, view.area, view)[0] < 0.35
            and relative_center(det, view.area, view)[1] > 0.2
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
    for index, dep_det in enumerate(unique_departures[:4]):
        dep_cy = detection_center_y(dep_det)
        next_cy = (
            detection_center_y(unique_departures[index + 1])
            if index + 1 < len(unique_departures)
            else 1e9
        )
        arr_dets = [
            det
            for det in detections
            if det.text
            and _parse_clock(det.text) is not None
            and relative_center(det, view.area, view)[0] > 0.6
            and abs(detection_center_y(det) - dep_cy) <= 24
        ]
        if not arr_dets:
            continue
        arr_det = min(
            arr_dets, key=lambda det: abs(detection_center_y(det) - dep_cy)
        )
        price_dets: list[tuple[float, int, Detection]] = []
        for det in detections:
            if not det.text:
                continue
            text = det.text.strip()
            match = re.fullmatch(r"([\d\s]+)[P₽]", text)
            if not match:
                continue
            rel_x, _ = relative_center(det, view.area, view)
            cy = detection_center_y(det)
            if rel_x < 0.6 and cy > dep_cy + 20 and cy < min(next_cy - 4, 1e8):
                amount = int(re.sub(r"\s+", "", match.group(1)))
                if amount >= 500:
                    price_dets.append((cy, amount, det))
        if not price_dets:
            continue
        price_dets.sort(key=lambda item: item[0])
        _, amount_rub, price_det = price_dets[0]
        amount_minor = amount_rub * 100
        arr_text = (arr_det.text or "").strip()
        dep_clock = _parse_clock(dep_det.text or "")
        arr_clock = _parse_clock(arr_text)
        if dep_clock is None or arr_clock is None:
            continue
        dep_hour, dep_minute = dep_clock
        arr_hour, arr_minute = arr_clock

        card_dets = [
            det
            for det in detections
            if det.text
            and dep_cy - 80 <= detection_center_y(det) < min(next_cy, dep_cy + 250)
        ]
        card_texts = [det.text or "" for det in card_dets]
        carrier = "Unknown"
        for det in sorted(card_dets, key=detection_center_y):
            canonical = _carrier_from_text(det.text or "")
            if canonical is not None:
                carrier = canonical
                break
        if carrier == "Unknown":
            for det in sorted(card_dets, key=detection_center_y):
                text = (det.text or "").strip()
                lowered = text.casefold()
                if (
                    text
                    and not re.search(r"[\d₂₽P]", text)
                    and "·" not in text
                    and not any(marker in lowered for marker in _NON_CARRIER_LABELS)
                    and relative_center(det, view.area, view)[0] < 0.6
                ):
                    carrier = text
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

        origin_label = next(
            (
                det.text or ""
                for det in card_dets
                if relative_center(det, view.area, view)[0] < 0.4
                and relative_center(det, view.area, view)[1] > 0.35
                and any(
                    name in (det.text or "")
                    for name in ("Внуково", "Шереметьево", "Домодедово")
                )
            ),
            "",
        )
        destination_label = next(
            (
                det.text or ""
                for det in card_dets
                if relative_center(det, view.area, view)[0] > 0.6
                and any(
                    name in (det.text or "")
                    for name in (
                        "Анталья",
                        "Стамбул",
                        "Вантаа",
                        "Хельсинки",
                        "Рига",
                        "Париж",
                        "Берлин",
                        "Гданьск",
                    )
                )
            ),
            "",
        )
        origin = _airport_from_label(origin_label, origin_airport)
        destination = _airport_from_label(destination_label, destination_airport)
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
            if "раздельные билеты" in direct_text
            else "tutu_visible"
        )
        checked_included = (
            "без багажа" not in direct_text and "с багажом" in direct_text
        )
        offers.append(
            LegOffer(
                source=source,
                origin=origin,
                destination=destination,
                depart_local=depart_local,
                arrive_local=arrive_local,
                carrier=carrier,
                price=Money(amount_minor, "RUB"),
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
