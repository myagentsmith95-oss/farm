# Code Review v5 — External review of `main`

**Review date:** 2 December 2026. **Head reviewed:** `c2bb39d` (merge of PR #48).
**Method:** full read of all 40 source modules, the firmware sketch, the CI workflow,
the protocol files and the review/memo docs; all five gates re-run locally in a fresh
venv (529 tests passed in 5.2 s, ruff clean, `mypy --strict` clean, import layering
kept); a pattern sweep for common defects (eval/exec, shell=True, broad excepts,
mutable defaults, wall-clock time in logic — all clean); and a targeted behavioral
analysis of the serial path and the TEXT feature end-to-end.

## Verdict

This is an unusually disciplined codebase for its stage. The contract-first
architecture is not decorative: it is enforced by AST-based purity tests, an
import-linter layer contract, and meta-guards, and the serial adapter's recovery
state machine (BOOT banner, late replies, stale buffers, RES re-send after restart)
is handled with a rigor that most production input drivers never reach. All gates are
genuinely green; the 529-test figure claimed in ARCHITECTURE.md v1.2 reproduces exactly.

The one substantive defect cluster is the **TEXT feature**: the host contract, the
firmware parser and the golden-vector coverage disagree with each other, and the
result is silent truncation of text containing spaces — the most likely payload a
test farm ever types. Everything else is low severity or already documented as a
known, deliberately deferred item.

## Findings

### F1 — TEXT with spaces is silently truncated (host + firmware + vectors disagree) — fix before W2 driver use

Three layers must agree on `Text` and none of them currently does:

- **Firmware** (`firmware/esp32_seat/hil_touch_updated.ino:278`): `sscanf(c, "TEXT %95s", text)`
  stops at the first whitespace. `TEXT hello world` types only `hello` and answers
  `DONE`. No desync follows (the whole line is one command), so the loss is *silent*:
  the host believes the injection succeeded.
- **Host** (`src/farm/adapters/esp32_serial.py:159-162`): the `Text` branch checks only
  `value.isascii()`. Spaces pass, so the adapter happily sends a string the firmware
  cannot type. The same applies to characters outside `asciiKey`'s table (only letters,
  digits, space, `-`, `=`, `,`, `.`), but those at least produce a visible
  `ERR bad text`.
- **Golden vectors** (`protocol/serial_vectors.json`): the only TEXT case is
  `TEXT hello` — a single word. The vector suite's stated purpose is to be the single
  source of truth for encoder *and* firmware; here it encodes neither behavior and so
  masks the bug for both.

Note the irony: `asciiKey` already maps `' '` to usage 0x2C — the firmware *can* type
spaces; only the `%s` parse prevents it.

**Suggested fix (all three legs):**

1. Firmware: parse the rest of the line, e.g. `const char *p = c + 5;` after a
   `strncmp(c, "TEXT ", 5)`, or `sscanf(c, "TEXT %95[^\n]", text)`.
2. Host: validate against the firmware's actual charset and the 96-byte `MAX_LINE`
   budget in `Esp32SerialBackend.perform` (or encode unsupported characters), and
   document the charset on the `Text` contract (`contracts/actions.py` currently
   implies "any ASCII ≥ 1 char", which is false).
3. Vectors: add at minimum `TEXT hello world` → `DONE`, plus one case per supported
   punctuation class and one >90-char case expecting `ERR line too long`.

### F2 — Newline in `Text.value` injects a bogus protocol line — same cluster, different symptom

`Text` (pydantic, `min_length=1`) accepts `"a\nb"`; `isascii()` passes; `encode_command`
(`esp32_serial.py:66`) emits `TEXT a\nb` and `_send_and_expect` writes two lines. The
firmware types `a`, replies `DONE`, then processes `b` as a command and answers
`ERR unknown command` — which the *next* command's reply loop will consume, raising an
`InputError("unknown command")` far away from the cause (classic protocol desync).
Reject `\r` and `\n` in the Text branch (and arguably in `encode_command` for every
command kind, since it is the protocol boundary).

### F3 — Firmware `VERSION` identity is dead from the host side — handshake cannot detect a wrong board

The firmware answers `VERSION` with `OK touch-fw-3 serial_v1` (PR #46), but no host
code ever sends it, and `decode_reply` (`esp32_serial.py:74-87`) classifies
`OK <fw> <proto>` as `OTHER` — so even a manually issued VERSION could not be consumed
by `_send_and_expect(..., "OK")`. Practical consequence: `handshake()` accepts any
board that answers PING/READY — a swapped or stale-flashed board is silently accepted
and misbehaves in ways that are expensive to diagnose at 3 a.m. Suggested: after the
first READY in `handshake()`, send VERSION, parse the banner, and fail closed on a
firmware/protocol mismatch. This also gives the BOOT-banner reset-reason feature a
companion on the host side.

### Low severity

- **L1 — `repo_audit.sh:128` audits the wrong interpreter.** `PYTEST=$(command -v pytest || echo .venv/bin/pytest)`
  prefers any global `pytest` over the repo venv. Reproduced: with a global pytest on
  PATH the audit reports "24 errors during collection / [FAIL] pytest not green" while
  `.venv/bin/pytest` reports 529 passed. Prefer `.venv/bin/pytest` when it exists.
- **L2 — CI runs four of the five README gates.** `ci.yml` runs ruff/mypy/lint-imports/
  pytest but not `repo_audit.sh`, while README says "Every change runs all five
  checks". Either add the audit as a fifth step or soften the claim.
- **L3 — No LICENSE file** (still open since review v4). For a public OSS repo this
  blocks any external use; one line in `pyproject.toml` plus the file fixes it.
- **L4 — `flash_firmware.py` leaks temp dirs.** `tempfile.mkdtemp` at lines 124/129 is
  never `rmtree`d; every run strands a build tree with a multi-MB binary. Wrap in
  try/finally.
- **L5 — Unbounded `_line_buffer`** (`esp32_serial.py:248-257`): a device that streams
  without LF grows it without limit. The firmware enforces `MAX_LINE = 96`; mirror that
  cap host-side (drop the buffer + raise, like the firmware's `ERR line too long`).
- **L6 — `run_golden_vectors.py:28` hardcodes `DEFAULT_SERIAL = "5C63001367"`** — a
  specific personal board. Make `--serial` required or read an env var; a default that
  silently targets "whoever's board has that serial" is surprising on a shared farm host.
- **L7 — `pyudev` is declared in `pyproject.toml` but never imported** — the udev
  adapter walks `/dev/serial/by-id` and sysfs with stdlib only. Fine if the W2 pyudev
  adapter will use it; otherwise drop it (PyYAML *is* used, by `capture_evidence.py`).
- **L8 — `SeatRegistry` thread-safety.** v4's N10 ("apply() mutates what state()
  iterates") is still structurally present and the docstring on the class itself does
  not state the single-thread assumption (only `Esp32SerialBackend` documents its one).
  The supervisor will run udev ingestion and the scheduler concurrently; add a note or
  a lock before W3.
- **L9 — `String cmdBuffer` in the firmware loop** accumulates via heap append; on an
  unattended 24/7 device a fixed `char buf[MAX_LINE]` is the safer embedded idiom.
- **L10 — CI hygiene:** no pip cache, no `concurrency: group` to cancel superseded
  runs. Cosmetic for a 5-second suite.

### Known and correctly deferred (verified, not re-flagged)

- CR-10: `apply()` builds two full `SeatState` snapshots per seat per event
  (~0.82 ms at 50 seats) — measured, documented, deferred to W9. The comment in
  `registry/seats.py:88-91` is exactly where a reader needs it.
- Greedy, order-dependent clustering in `uvc_cv2.stable_area` — acceptable for a
  3-sample median with tolerance 8.
- Ruff rule set intentionally minimal (`E4,E7,E9,F,I`) with the rationale in
  `pyproject.toml` — style rewrites of reviewed code are out of scope by design.

## Verified good

- **All five gates reproduce**: 529/529 tests, `ruff` clean, `mypy --strict` clean
  (40 files), import layering KEPT, audit script green in a clean venv.
- **The layering is real**: `test_contracts_purity.py` (AST guard), `lint-imports`
  layers with `exhaustive = true`, a one-line `app.py` composition root, and
  `farm.testing` pinned above every production layer — the W5 MaaFramework
  reversibility claim is credible.
- **The serial state machine is the best part of the repo**: drain-at-open instead of
  drain-in-handshake (a queued READY survives), swipe deadline extended by gesture
  duration so a late DONE cannot be eaten by the next command, buffer+flag reset on
  timeout, RES re-send after BOOT because the coordinate space resets. Each subtlety
  has a comment that explains the failure it prevents.
- **Golden vectors as single source of truth** shared by encoder tests, firmware and a
  hardware runner — extend this pattern to TEXT (F1) and it will prevent the whole
  bug class.
- **Hardware discovery avoids the classic foot-guns**: no hardcoded `/dev/videoN`,
  `VIDIOC_QUERYCAP` with a correctly-sized (104 B) struct, metadata-vs-capture
  discrimination, webcam keyword filter, synthesized `vendor:product+port` ids for
  serial-less cards.
- **Security/defect sweep clean**: no eval/exec/shell=True, no mutable default
  arguments, no `print` in `src/`, `time.monotonic(_ns)` everywhere instead of
  wall-clock, frozen `extra="forbid"` pydantic models with validators encoding real
  invariants (SeatTable uniqueness, SeatChange must-move, MODE_ROLES as the single
  rulebook so enrollment and readiness cannot drift).
- **CI pins actions by commit SHA**, tests both 3.11 and 3.12, and the meta-tests
  (no empty tracked files, suite-import guard, duplicate-definition AST audit) show a
  repo that guards against its own past mistakes.

## Disposition

Suggested order: F1+F2 as one PR (firmware parse fix, host validation, new vectors —
all testable in CI without hardware), F3 as a second PR, then L1/L4/L5 (small tool
fixes) and L3 (LICENSE) opportunistically. This document follows the v1–v4 format and
can be committed as `docs/farm-code-review-v5.md` with the memo updated accordingly.
