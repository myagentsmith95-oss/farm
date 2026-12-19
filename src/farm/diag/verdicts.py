"""Rig verdict engine: one interface over the farm's recorded failure modes.

`diagnose()` takes plain observed facts and returns exactly one verdict
with exactly one fix. Layers are ordered the way the incidents taught:
controller before device (a dead host controller takes its cards with
it), identity before signal (a stale pin is config, a dark card is
physical), signal before freshness (static screen with a live card is a
stale pump, not dead hardware). Power management is advisory only.

No vendor or chip names appear in the logic: controller death matches
generic host-controller shapes, and the NEC uPD720200 incident of
2026-12-13 is one fixture among others proving that.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

# Generic host-controller death shapes. No vendor strings: any xHCI/EHCI/
# OHCI/UHCI controller that stops responding matches, whatever sits on it.
_DEAD_CONTROLLER_RES = (
    re.compile(
        r"([0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.\d).*"
        r"(?:not responding, assume dead|HC died)"
    ),
)
_DISCONNECT_RE = re.compile(r"usb \S+: USB disconnect")


@dataclass(frozen=True)
class Controller:
    pci: str
    driver: str
    alive: bool


@dataclass(frozen=True)
class Card:
    pin: str
    node: str | None


@dataclass(frozen=True)
class Report:
    """The whole interface: one verdict, one fix direction, human detail."""

    verdict: str
    layer: str
    detail: str
    fix_kind: str  # host | physical | config | human | none
    fix: str


@dataclass
class RigState:
    """Plain observed facts. Constructed from literals in tests, from sysfs
    and logs in production collectors."""

    controllers: list[Controller] = field(default_factory=list)
    kernel_lines: list[str] = field(default_factory=list)
    cards: list[Card] = field(default_factory=list)
    seat_pins: dict[str, str] = field(default_factory=dict)
    holders: dict[str, str] = field(default_factory=dict)
    signals: dict[str, bool] = field(default_factory=dict)
    frame_hashes: dict[str, list[str]] = field(default_factory=dict)
    frame_times: dict[str, list[int]] = field(default_factory=dict)
    identity_mismatches: dict[str, str] = field(default_factory=dict)
    power_controls: dict[str, str] = field(default_factory=dict)
    power_delays_ms: dict[str, int] = field(default_factory=dict)
    usbcore_autosuspend: int | None = None
    console_alive: bool | None = None
    console_pid: int | None = None

    def __post_init__(self) -> None:
        self.controllers = [_coerce(Controller, c) for c in self.controllers]
        self.cards = [_coerce(Card, c) for c in self.cards]


T = TypeVar("T")


def _coerce(cls: type[T], value: Any) -> T:
    if isinstance(value, dict):
        return cls(**value)
    return cast(T, value)


def _dead_controllers(state: RigState) -> list[str]:
    dead = [c.pci for c in state.controllers if not c.alive]
    for line in state.kernel_lines:
        for pattern in _DEAD_CONTROLLER_RES:
            match = pattern.search(line)
            if match and match.group(1) not in dead:
                dead.append(match.group(1))
    return sorted(set(dead))


def _disconnects(state: RigState) -> list[str]:
    return sorted({line for line in state.kernel_lines if _DISCONNECT_RE.search(line)})


def diagnose(state: RigState) -> Report:
    """First failed layer wins; each verdict carries its own fix."""
    dead = _dead_controllers(state)
    if dead:
        evidence = "; ".join(_disconnects(state)) or "controller absent"
        return Report(
            verdict="CONTROLLER_DEAD",
            layer="controller",
            detail=f"host controller(s) dead: {', '.join(dead)} ({evidence})",
            fix_kind="host",
            fix="reboot the host (or rebind the controller driver as root); "
            "no cable or config change can help while it is gone",
        )

    by_pin = {c.pin: c for c in state.cards}
    missing_pins = [pin for pin in state.seat_pins.values() if pin not in by_pin]
    if missing_pins:
        matched_pins = set(state.seat_pins.values())
        unmatched = [c for c in state.cards if c.pin not in matched_pins]
        if unmatched and len(missing_pins) == 1 and len(unmatched) == 1:
            return Report(
                verdict="PIN_STALE_RECOVERABLE",
                layer="pin",
                detail=(
                    f"seat pin {missing_pins[0]} gone; unmatched card "
                    f"{unmatched[0].pin} on {unmatched[0].node} fits it"
                ),
                fix_kind="config",
                fix=f"re-pin the seat to {unmatched[0].pin} and restart",
            )
        if unmatched:
            return Report(
                verdict="PIN_STALE_AMBIGUOUS",
                layer="pin",
                detail=(
                    f"stale pins {sorted(missing_pins)} vs unmatched cards "
                    f"{sorted(c.pin for c in unmatched)}: cannot pair"
                ),
                fix_kind="human",
                fix="identify each seat by its wallpaper, then re-pin by hand",
            )
        return Report(
            verdict="CARD_GONE",
            layer="device",
            detail="expected card(s) vanished with no replacement: "
            f"{sorted(missing_pins)}",
            fix_kind="physical",
            fix="reseat the card and its USB cable; check hub power",
        )

    for seat, pin in state.seat_pins.items():
        node = by_pin[pin].node if pin in by_pin else None
        holder = state.holders.get(node) if node else None
        if holder and not (
            state.console_alive and f"pid {state.console_pid}" in holder
        ):
            return Report(
                verdict="NODE_BUSY",
                layer="node",
                detail=f"{node} (seat {seat}) held by {holder}",
                fix_kind="host",
                fix=f"release {node} (stop {holder}), then retry",
            )

    if state.console_alive is False:
        return Report(
            verdict="CONSOLE_DOWN",
            layer="console",
            detail="console is not serving the seats",
            fix_kind="host",
            fix="start the console (farm-console service or "
            "farm.app --seats-file seats/rig.yaml)",
        )

    dark = sorted(seat for seat, live in state.signals.items() if not live)
    if dark:
        return Report(
            verdict="NO_SIGNAL",
            layer="signal",
            detail=f"card opens but no HDMI on seat(s): {', '.join(dark)}",
            fix_kind="physical",
            fix="look at the phone screen first; confirm with ffplay on the "
            "card node (see card list above); then check HDMI both ends, "
            "wake the phone, confirm wireless debugging",
        )

    if state.identity_mismatches:
        detail = "; ".join(
            f"seat {seat}: {why}"
            for seat, why in sorted(state.identity_mismatches.items())
        )
        return Report(
            verdict="IDENTITY_MISMATCH",
            layer="identity",
            detail=detail,
            fix_kind="physical",
            fix="seat screens do not match their configured visual_id; "
            "check the HDMI/phone mapping, then re-pin or update visual_id",
        )

    for seat, hashes in state.frame_hashes.items():
        times = state.frame_times.get(seat, [])
        if len(hashes) > 1 and len(set(hashes)) == 1 and len(set(times)) <= 1:
            return Report(
                verdict="FROZEN",
                layer="freshness",
                detail=f"seat {seat}: {len(hashes)} identical frames at "
                f"identical capture times, card alive",
                fix_kind="host",
                fix="restart the console pump; hardware is fine",
            )

    delays = state.power_delays_ms
    risky = sorted(
        port
        for port, mode in state.power_controls.items()
        if mode == "auto" and delays.get(port, 1) > 0
    )
    if risky:
        kernel = (
            "disabled"
            if (state.usbcore_autosuspend or 0) < 0
            else f"{state.usbcore_autosuspend}"
        )
        return Report(
            verdict="POWER_RISK",
            layer="power",
            detail=f"autosuspend active on: {', '.join(risky)} (kernel param {kernel})",
            fix_kind="host",
            fix="set power/control=on (udev rule) or boot with usbcore.autosuspend=-1",
        )

    return Report(
        verdict="ALL_OK",
        layer="none",
        detail="controllers alive, pins match, signals live, "
        "frames moving, power pinned",
        fix_kind="none",
        fix="nothing to do",
    )
