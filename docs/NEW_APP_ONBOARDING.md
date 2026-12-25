# New Flight-App Adapter Onboarding Checklist

Reference for adding a new flight-search app to the farm. The issues seen on
Tutu, Pegasus and Wizz are generic failure classes: expect them again with
different labels and layouts.

Rule of thumb: **shared infrastructure handles motion, scrolling, verification
and fixtures; each app adapter owns labels, geometry, parsing and recovery.**
Do not build one universal declarative flow engine — app pickers, calendars,
result cards and locale rules differ too much.

## Failure classes to look for

### 1. Launch and state recovery

Check for:

- login/guest screen (`Continue Without Membership`)
- location/permission dialogs (`Deny` / allow)
- promo, update or onboarding modals
- slow splash/loading screens
- app resuming into old results/date-picker/route-picker
- bottom-nav/tab state not reset
- modal close (`X`) or back-button behavior

Fix pattern:

- Never assume launch lands on the search form.
- Use an explicit recovery loop with known dialog handlers, overlay close,
  Home-tab/search-form verification and stable-frame check.
- Always park Home on success and failure.
- Add login/payment/booking screens to forbidden-screen guards.
- Prefer guest/Deny/back; never log in, pay or book.
- Record recovery states in fixtures and receipts.

### 2. Route and place picker

Check for:

- city-level picker aggregating multiple airports
- airport-specific vs city-specific selection
- Latin search text transliterated into local language
- old field values not cleared before a new route
- async "Searching flights..." spinners
- placeholder mistaken for a value
- truncated display labels (`Istanbul Sabiha Gok...`)
- route auto-search on changing origin while destination remains
- airport code vs city code mismatch

Fix pattern:

- Separate `search_text`, `display_text` and `fallback_airport`.
- Verify both form fields after selection.
- On route changes, clear destination first, then origin (observed Pegasus
  spinner bug), fill origin then destination and verify the resulting route.
- Never silently default a multi-airport city (especially Moscow) to one
  airport.
- Inspect result cards for actual airport labels when the picker is city-level.
- Match specific airport names before generic city names
  (`Сабиха` before `Стамбул`).
- Fail closed when a city has multiple airports and the card label is ambiguous.

### 3. Date picker

Check for:

- one-month vs two-month picker
- day number token coinciding with a price token
- day number present in multiple columns/months
- confirm button visible before a day is selected
- selected-state visual indicator hard to read
- default date unchanged when day tap is ignored
- month scroll bounce or lost swipes
- disabled/unbookable dates
- dates dropping leading zeros (`1` vs `10`)
- future-month horizon limits

Fix pattern:

- Locate days using row **and** weekday-column geometry; never number alone.
- Verify day selection and final form date before submitting.
- If form date mismatches, reopen picker and retry.
- If results header date mismatches, go back and reselect; do not only retry
  screenshots.
- Compare frame signatures before/after swipe; retry unchanged swipes with an
  alternate anchor/distance.
- Verify selected date and currency before tapping Search.

### 4. Results list and card parsing

Check for:

- only first visible card(s) captured; list below needs scrolling
- cards partially visible at viewport top/bottom
- sticky header, date strip, filter bar or footer overlays
- same flight appearing as multiple baggage/fare variants
- direct vs connecting vs separate-ticket cards
- carrier shown as icon only
- OCR truncating/prefixing carrier names (`5Southwind`, `AAJet`)
- currency/separator variants and baggage add-on price lines
- horizontal date strip with other dates/prices
- sorting differences and duplicate offers across overlap pages
- no clear end-of-list marker

Fix pattern:

- Parse only complete cards with required fields.
- Build card boundaries from layout/CTA/price rows, not a fixed pixel offset.
- Ignore sticky chrome and baggage add-on prices.
- Canonicalize known carrier aliases; allow `Unknown` only for genuinely
  icon-only cards. Never use arbitrary labels such as `Чартер`,
  `за одного`, `S`, `V` as carrier names.
- Never fall back silently to VKO/SVO/DME when the airport label is missing.
- Keep separate-ticket flag explicit.
- Dedupe across pages by stable flight + fare identity; keep baggage variants
  distinct when price/baggage differ.
- Discard contradictory/incomplete cards rather than guessing.
- Keep calendar date-strip observations separate from verified offers.

### 5. Filters and sorting

Check for:

- chip vs modal filter panel
- active state (`X`, highlight color, selected style)
- list reload timing after activation
- persistence across dates/form returns
- app-side filter vs local filter
- wording variants (`Прямой`, `Только прямые`, “Direct only”)

Fix pattern:

- Activate filter, verify active state by pixel/template/ROI check, not OCR
  text alone.
- Wait for an actual settled list refresh.
- Verify output contains no `stops > 0` / separate-ticket cards for
  direct-only queries.
- Keep local filtering as a fail-safe.
- Report filter use/truncation in `Coverage.notes`.

### 6. Locale, currency and formatting

Check for:

- app language and currency changing between seats/sessions
- `€` vs `EUR`, `TL` vs `TRY`, RUB formatting
- decimal/thousands separators
- date/month abbreviations
- Cyrillic/Latin homoglyphs and OCR noise

Fix pattern:

- Verify required language/currency before scanning; fail closed if wrong.
- Isolate currency parsing per app; store source currency explicitly.
- Normalize OCR text only for known aliases and never normalize away ambiguity.
- Convert currencies only in comparison/ranking layer.

### 7. Pagination and scrolling

Check for:

- first swipe ignored
- swipe starting on a CTA/booking button
- nested scroll areas
- sticky headers/footers blocking gestures
- long lists (10–30+ pages)
- duplicate cards from overlapping snapshots
- filter reducing list length significantly

Fix pattern:

- Swipe from a safe gutter/card region away from CTA buttons.
- Compare frame signatures before/after; count a page only after movement.
- Retry unchanged swipes with adjusted anchor/duration.
- Bound pages/time and record `truncated` state.
- Parse complete cards per page and dedupe/merge across pages.
- Stop on unchanged page after retry or consecutive no-new-offer pages.
- Prefer app-side direct filter for direct-only scans.

## Shared platform capabilities to build/use

1. `scroll_with_progress()`
   - wraps swipe + settled wait + `frame_signature`/`frame_difference` check;
   - supports alternate anchors/duration and returns moved/before/after.
2. Generic pagination state machine
   - app supplies page parser; shared loop handles safe scroll, movement check,
     dedupe merge, max pages, end detection and coverage notes.
3. Verified date-selection pattern
   - app supplies locate/confirm functions; shared wrapper verifies form date
     and retries.
4. Filter activation pattern
   - app supplies chip locator and active-state check; shared wrapper retries
     and verifies list refresh.
5. Local pixel/template state helper
   - enroll small app-specific crops for chips/buttons/dialog states, or use
     ROI pixel helpers like Pegasus calendar boldness/price-ink checks.
6. App capability manifest
   - launch dialogs, route semantics, date picker layout, filter mechanism,
     results scroll/card layout, currency/language, forbidden screens, recovery.
7. Live fixture pipeline
   - save representative JPG + OCR JSON frames under
     `tests/vision/fixtures/live/`; parser tests run offline.

## Onboarding protocol for a new app

1. Install/open app; capture launch, guest/login, permission and promo screens.
2. Capture search form and route picker; test route clearing and multi-airport
   cities.
3. Capture date picker; test one/two months, future months, default date,
   selected-state behavior.
4. Search one route/date; capture page 0, after first swipe, after several
   swipes and bottom if reachable.
5. Inspect filter bar/modal; test direct filter activation and state.
6. Parse visible cards offline from fixtures first.
7. Write live flow only after offline fixture tests exist.
8. Add tests for dialogs, lost swipe, date mismatch, stale results, duplicates.
9. Run single-date live smoke, then small range, then full range.
10. Record decisions/learnings and fixture paths; always verify Home afterward.

## Red flags — fail closed and inspect

- screen unchanged after swipe
- results header date differs from selected date
- missing airport label for a multi-airport city
- implausible carrier text (`Чартер`, `за одного`, random single letters)
- direct-only results contain stops/separate tickets
- calendar cannot center after bounded attempts
- login/payment/booking/forbidden screen appears
- language/currency differs from required setting
- filter active state cannot be verified
- two OCR snapshots disagree on the same card

## Known concrete lessons from current apps

- **Tutu**: direct top chip `Прямой` works and removes connecting/separate
  cards, but result lists still need bounded scrolling; `_select_date` must
  verify final form date and weekday-column day location; result parser needs
  complete-card boundaries and explicit Moscow airport validation.
- **Pegasus**: route changes can leave a stuck "Searching flights..." spinner
  unless destination is cleared before origin; calendar month centering needs
  no-progress detection and alternate swipe retry (seen on `ESB→TLL`);
  Istanbul departures use SAW, not IST.
- **Wizz**: controlled short drags avoid month overshoot; availability
  calendar has no prices; parsed offers must preserve stop/connection flags.

## Existing vision/primitive assets

Use before adding new vision code:

- `FrameView` full-frame/display coordinate mapping and `X-Frame-Area`
- `AppSession.snapshot(region/display_region)`, `read_display_region`
- full-frame guard requirement before any input; ROI snapshots are read-only
- `wait_settled`, `frame_signature`, `frame_difference`
- `TemplateTarget` + `OpenCVTemplateEngine` / `match_template`
- `ColorTarget` exists but local OpenCV engine currently supports only
  `TemplateTarget`; use app pixel helpers or add local color support if needed
- pixel helpers (background/ink/boldness) in calendar/parser snapshots
- fixture JPG+JSON loading and pure parser tests

## Probe artifacts available for regression fixtures

Recent live probes were saved under `var/probes/tutu_weakspots/` (ignored,
local). When implementing parser/pagination/filter fixes, promote selected
files into `tests/vision/fixtures/live/`:

- `deep_page*.jpg/json` — long Tutu result list, partial/scrolled cards
- `route_ayt_before_filter.jpg/json` — filter inactive
- `route_ayt_after_direct_chip.jpg/json` — direct filter active, X control
- `pegasus_esb_tll_calendar_initial.jpg/json` — Dec+Jan two-month Pegasus
  calendar with ESB—TLL prices
- route probe frames for Ankara ESB / Istanbul IST
