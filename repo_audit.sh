#!/usr/bin/env bash
# Read-only audit of the farm repository. Changes nothing.
# Run from the repo root with the venv active:  bash repo_audit.sh
set -u

[ -f pyproject.toml ] && [ -d src/farm ] || { echo "Run from the repo root."; exit 1; }

PASS=0; FAIL=0; WARN=0
ok()   { echo "  [ok]   $1"; PASS=$((PASS+1)); }
bad()  { echo "  [FAIL] $1"; FAIL=$((FAIL+1)); }
warn() { echo "  [warn] $1"; WARN=$((WARN+1)); }

echo "== 1. Git state"
BRANCH=$(git branch --show-current)
echo "  branch: $BRANCH"
git fetch --prune --quiet 2>/dev/null && ok "fetched origin" || warn "could not fetch origin (offline?)"
if [ -z "$(git status --porcelain)" ]; then ok "working tree clean"; else bad "uncommitted or untracked changes:"; git status --short | sed 's/^/           /'; fi
if git rev-parse --verify --quiet origin/main >/dev/null; then
  AHEAD=$(git rev-list --count origin/main..HEAD 2>/dev/null)
  BEHIND=$(git rev-list --count HEAD..origin/main 2>/dev/null)
  echo "  vs origin/main: ahead $AHEAD, behind $BEHIND"
  if [ "$BRANCH" = "main" ]; then
    [ "$AHEAD" = 0 ] && [ "$BEHIND" = 0 ] && ok "main matches origin/main" || bad "main differs from origin/main"
  fi
fi
echo "  local branches:"
git branch -vv | sed 's/^/           /'
GONE=$(git branch -vv | grep ': gone\]' || true)
[ -z "$GONE" ] && ok "no local branches tracking deleted remotes" || warn "branches whose remote is gone (safe to delete if merged): see list above"
UNMERGED=$(git branch -r --no-merged origin/main 2>/dev/null | grep -v HEAD || true)
if [ -z "$UNMERGED" ]; then ok "no remote branches waiting to merge"; else warn "remote branches not merged into main:"; echo "$UNMERGED" | sed 's/^/           /'; fi
echo "  recent history:"
git log --oneline -8 | sed 's/^/           /'

echo
echo "== 2. Expected files (present and tracked)"
EXPECTED="
pyproject.toml .importlinter .gitignore README.md .github/workflows/ci.yml
docs/decision-memo.md docs/ARCHITECTURE.md docs/HARDWARE_DIAGNOSTICS.md GLOSSARY.md docs/adr/0001-separate-calendar-observations-from-offers.md
protocol/serial_v1.md protocol/serial_vectors.json
corpus/seed-v1/manifest.json corpus/seed-v1/labels.json
corpus/seed-v1/images/5C63001367_01-current.jpg corpus/seed-v1/images/5C63001367_02-after-swipe-1.jpg corpus/seed-v1/images/5C63001367_03-after-swipe-2.jpg corpus/seed-v1/images/5C63002523_01-current.jpg corpus/seed-v1/images/5C63002523_02-after-swipe-1.jpg corpus/seed-v1/images/5C63002523_03-after-swipe-2.jpg
corpus/seed-v2/manifest.json corpus/seed-v2/labels.json
corpus/seed-v2/images/5C63002523_home-full.jpg corpus/seed-v2/images/5C63002523_drawer-full.jpg corpus/seed-v2/images/5C63002523_chrome-onboarding.jpg
corpus/seed-v3/manifest.json corpus/seed-v3/labels.json
corpus/seed-v3/images/5C63002523_recents-history-full.jpg corpus/seed-v3/images/5C63002523_recents-empty-full.jpg
src/farm/__init__.py src/farm/app.py
src/farm/contracts/__init__.py src/farm/contracts/models.py src/farm/contracts/actions.py
src/farm/contracts/frame.py src/farm/contracts/errors.py src/farm/contracts/input.py
src/farm/contracts/capture.py src/farm/contracts/matching.py src/farm/contracts/events.py
src/farm/contracts/lease.py src/farm/contracts/event_log.py src/farm/contracts/seats.py
src/farm/testing/__init__.py src/farm/testing/clock.py src/farm/testing/input.py
src/farm/testing/capture.py src/farm/testing/matching.py src/farm/testing/events.py
src/farm/testing/lease.py src/farm/testing/event_log.py src/farm/testing/maa_stub.py src/farm/testing/sim_device.py
src/farm/testing/fake_serial.py
src/farm/adapters/__init__.py src/farm/adapters/esp32_serial.py src/farm/adapters/adb_transport.py src/farm/adapters/adb_backend.py src/farm/adapters/adb_capture.py
src/farm/adapters/udev.py src/farm/adapters/uvc_cv2.py src/farm/adapters/console_frames.py
src/farm/registry/__init__.py src/farm/registry/profiles.py src/farm/registry/seats.py src/farm/registry/seat_config.py src/farm/registry/device_identity.py src/farm/registry/device_store.py src/farm/calibration/__init__.py src/farm/calibration/geometry.py
src/farm/capture/__init__.py src/farm/capture/settle.py src/farm/diag/__init__.py src/farm/diag/verdicts.py src/farm/diag/collectors.py src/farm/diag/repin.py src/farm/diag/visual_id.py src/farm/control/__init__.py src/farm/control/input_router.py src/farm/control/action_router.py src/farm/control/scenarios.py src/farm/runner/__init__.py src/farm/runner/event_log.py src/farm/runner/find_tap.py src/farm/runner/loop.py src/farm/runner/resolvers.py src/farm/runner/navigate.py src/farm/runner/track.py
src/farm/vision/__init__.py src/farm/vision/corpus.py src/farm/vision/match.py src/farm/vision/eval.py src/farm/vision/ocr.py src/farm/vision/frames.py src/farm/vision/find.py src/farm/vision/recognition.py src/farm/vision/maa_adapter.py src/farm/vision/settle.py src/farm/vision/ocr_fields.py src/farm/console/__init__.py src/farm/console/views/__init__.py
src/farm/travel/__init__.py src/farm/travel/model.py src/farm/travel/filters.py src/farm/travel/ranking.py src/farm/travel/connections.py src/farm/travel/sources.py src/farm/travel/search.py src/farm/travel/store.py src/farm/travel/verification.py
src/farm/apps/__init__.py src/farm/apps/session.py src/farm/apps/tutu.py src/farm/apps/tutu_results.py src/farm/apps/calendar_verify.py src/farm/apps/geometry.py src/farm/apps/pegasus.py src/farm/apps/pegasus_errors.py src/farm/apps/pegasus_flow.py src/farm/apps/pegasus_results.py src/farm/apps/wizzair.py src/farm/apps/wizzair_errors.py src/farm/apps/wizzair_flow.py src/farm/apps/wizzair_results.py src/farm/apps/tutu_calendar.py
src/farm/console/stream.py src/farm/adapters/http_ws.py src/farm/console/views/templates/index.html src/farm/console/views/templates/seat.html src/farm/console/views/static/app.js src/farm/console/views/static/style.css
tests/console/__init__.py tests/console/test_stream.py tests/adapters/test_http_ws.py tests/adapters/test_console_frames.py
tests/__init__.py tests/contracts/__init__.py tests/adapters/__init__.py
tests/adapters/test_esp32_serial.py tests/adapters/test_adb_backend.py tests/adapters/test_adb_capture.py
tests/adapters/test_udev_discovery.py tests/adapters/test_uvc_cv2.py
tests/tools/__init__.py tests/tools/test_diagnose_topology.py tests/tools/test_capture_evidence.py tests/tools/test_run_golden_vectors.py tests/tools/test_flash_firmware.py tests/tools/test_hid_desc_gate.py tests/tools/test_soak_watcher.py tests/tools/test_seed_corpus.py tests/tools/test_record_corpus.py tests/tools/test_park_seat.py tests/tools/test_uiautomator_check.py tests/tools/test_enroll_template.py tests/tools/test_log_track.py tests/tools/test_provenance.py tests/tools/test_rig_watch.py tests/tools/test_seat_ctl.py tests/tools/test_e2e_flow.py tests/tools/test_maa_provision.py tests/tools/test_rig_doctor.py tests/tools/test_tutu_quote.py tests/tools/test_pegasus_quote.py tests/tools/test_wizzair_quote.py tests/tools/test_tutu_calendar.py tests/tools/test_tutu_calendar_verify.py tests/tools/test_source_calendar_verify.py
tests/runner/__init__.py tests/runner/test_event_log.py tests/runner/test_find_tap.py tests/runner/test_loop.py tests/runner/test_resolvers.py tests/runner/test_navigate.py tests/runner/test_track.py tests/control/__init__.py tests/control/test_input_router.py tests/control/test_action_router.py tests/control/test_scenarios.py
tests/capture/__init__.py tests/capture/test_settle.py
tests/diag/__init__.py tests/diag/test_verdicts.py tests/diag/test_collectors.py tests/diag/test_repin.py tests/diag/test_visual_id.py
tests/calibration/__init__.py tests/calibration/test_geometry.py
tests/vision/__init__.py tests/vision/test_corpus.py tests/vision/test_seed_v2.py tests/vision/test_seed_v3.py tests/vision/test_frames.py tests/vision/test_match.py tests/vision/test_eval.py tests/vision/test_ocr.py tests/vision/test_find.py tests/vision/test_icons.py tests/vision/test_recognition.py tests/vision/test_maa_adapter.py tests/vision/test_settle.py tests/vision/test_ocr_fields.py tests/vision/fixtures/roboto_ip/line.png tests/vision/fixtures/roboto_ip/g_8.png tests/vision/fixtures/roboto_ip/g_4.png tests/vision/fixtures/roboto_ip/g_5.png tests/vision/fixtures/roboto_ip/g_2.png tests/vision/fixtures/roboto_ip/g_6.png tests/vision/fixtures/roboto_ip/g_7.png tests/vision/fixtures/roboto_ip/g_dot.png tests/vision/fixtures/roboto_big/line.png tests/vision/fixtures/roboto_big/g_4.png tests/vision/fixtures/roboto_big/g_5.png tests/vision/fixtures/roboto_big/g_2.png tests/vision/fixtures/roboto_big/g_6.png tests/vision/fixtures/roboto_big/g_7.png tests/vision/fixtures/roboto_big/g_dot.png tests/vision/fixtures/buttons/accept.png tests/vision/fixtures/buttons/skip.png tests/vision/fixtures/buttons/continue.png tests/vision/fixtures/buttons/install.png tests/vision/fixtures/buttons/open.png tests/vision/fixtures/buttons/gotit.png tests/vision/fixtures/buttons/scenes/accept.png tests/vision/fixtures/buttons/scenes/skip.png tests/vision/fixtures/buttons/scenes/continue.png tests/vision/fixtures/buttons/scenes/install.png tests/vision/fixtures/buttons/scenes/open.png tests/vision/fixtures/buttons/scenes/gotit.png tests/vision/fixtures/buttons/scenes/home.png tests/vision/fixtures/icons/facebook.png tests/vision/fixtures/icons/reddit.png tests/vision/fixtures/icons/linkedin.png tests/vision/fixtures/icons/gmail.png tests/vision/fixtures/icons/scenes/drawer.png tests/vision/fixtures/icons/scenes/ms_folder.png tests/vision/fixtures/icons/scenes/google_folder.png tests/vision/fixtures/icons/scenes/home.jpg tests/vision/fixtures/live/tutu_jan10_evn_mow_results.jpg tests/vision/fixtures/live/tutu_jan10_evn_mow_results.json tests/vision/fixtures/live/pegasus_evn_hel_via_saw.jpg tests/vision/fixtures/live/pegasus_evn_hel_via_saw.json
tests/travel/__init__.py tests/travel/helpers.py tests/travel/test_model.py tests/travel/test_analysis.py tests/travel/test_connections.py tests/travel/test_search.py tests/travel/test_store.py tests/travel/test_calendar.py tests/travel/test_verification.py
tests/apps/__init__.py tests/apps/test_session.py tests/apps/test_tutu.py tests/apps/test_pegasus.py tests/apps/test_wizzair.py tests/apps/test_tutu_calendar.py
tests/test_contracts_purity.py tests/d6_day5_dual_client_test.py tests/test_no_empty_placeholders.py
tests/test_contract_suite_imports.py
tests/properties/test_device_profile.py tests/properties/test_actions.py tests/properties/test_frame.py
tests/properties/test_matching_models.py tests/properties/test_events_lease_models.py
tests/properties/test_event_model.py tests/properties/test_event_stream_invariants.py
tests/properties/test_seat_models.py
tests/registry/test_profile_store.py tests/registry/test_seat_registry.py tests/registry/test_sim_core.py tests/registry/test_seat_config.py tests/registry/test_device_identity.py tests/registry/test_device_store.py
tests/contracts/input_backend_suite.py tests/contracts/test_fake_input_backend.py
tests/contracts/capture_source_suite.py tests/contracts/test_fake_capture_source.py
tests/contracts/matching_suite.py tests/contracts/test_fake_matching.py
tests/contracts/events_suite.py tests/contracts/lease_suite.py tests/contracts/test_fake_events_lease.py
tests/contracts/event_log_suite.py tests/contracts/test_fake_event_log.py
repo_audit.sh src/farm/testing/invariants.py
docs/farm-code-review-v1.md docs/farm-code-review-v2.md docs/farm-code-review-v3.md docs/farm-code-review-v4.md docs/farm-code-review-v5.md docs/farm-code-review-v6.md docs/KEYBOARD_HID_FINDINGS.md docs/farm-streaming-design.md docs/SEAT3_CHECKLIST.md
adoption/.gitkeep firmware/esp32_seat/.gitkeep firmware/esp32_seat/hil_touch_updated.ino ops/systemd/.gitkeep ops/systemd/farm-console.service ops/systemd/farm-rig-doctor.service ops/systemd/farm-rig-doctor.timer probe/.gitkeep protocol/.gitkeep
scenarios/.gitkeep services/maa_service/.gitkeep services/__init__.py services/maa_service/__init__.py services/maa_service/server.py services/maa_service/maa_engine.py services/maa_service/README.md services/maa_service/requirements.txt services/maa_service/bundle_manifest.json tests/services/__init__.py tests/services/test_maa_service.py tests/hardware/.gitkeep tests/input/.gitkeep
tests/integration/.gitkeep tests/properties/.gitkeep tests/soak/.gitkeep tests/unit/.gitkeep tools/__init__.py tools/.gitkeep tools/probe_esp32.py tools/probe_capture.py
tools/diagnose_topology.py tools/capture_evidence.py tools/run_golden_vectors.py tools/flash_firmware.py tools/soak_watcher.py tools/seed_corpus.py tools/record_corpus.py tools/park_seat.py tools/uiautomator_check.py tools/enroll_template.py tools/device_identity.py tools/log_track.py tools/provenance.py tools/rig_watch.py tools/seat_ctl.py tools/e2e_flow.py tools/maa_provision.py tools/rig_doctor.py tools/tutu_quote.py tools/pegasus_quote.py tools/wizzair_quote.py tools/quote_live.py tools/tutu_calendar.py tools/tutu_calendar_verify.py tools/source_calendar_verify.py tools/rank_multileg.py
seats/rig.yaml
"
MISSING=0
for f in $EXPECTED; do
  if [ ! -e "$f" ]; then bad "missing: $f"; MISSING=$((MISSING+1));
  elif ! git ls-files --error-unmatch "$f" >/dev/null 2>&1; then bad "not tracked by git: $f"; MISSING=$((MISSING+1)); fi
done
[ "$MISSING" = 0 ] && ok "all expected files present and tracked"
echo "  (files for slices not yet merged into the branch you are on will show as missing)"

echo
echo "== 3. Placeholders and leftovers"
[ -e docs/errata.md ] && warn "docs/errata.md still exists (the plan was to drop it)"
EMPTY=$(find . -type f -empty -not -path './.git/*' -not -path './.venv/*' -not -name '__init__.py' -not -name '.gitkeep' -not -path '*/__pycache__/*' -not -path '*.egg-info/*' | sort)
if [ -n "$EMPTY" ]; then echo "  empty files (expected placeholders for later weeks):"; echo "$EMPTY" | sed 's/^/           /'; fi
STRAY=$(git ls-files | grep -E '(\.pyc$|__pycache__|\.egg-info|^\.venv/)' || true)
[ -z "$STRAY" ] && ok "no cache, venv or egg-info files tracked" || bad "tracked junk: $STRAY"
BADNAMES=$(git ls-files | grep -E '[^A-Za-z0-9_./-]' || true)
[ -z "$BADNAMES" ] && ok "no oddly named tracked files" || bad "odd file names (garbled paste?): $BADNAMES"

echo
echo "== 4. Duplicate definitions (the earlier paste problem)"
python3 - << 'PYEOF'
import ast, pathlib, sys
problems = []
for root in ("src", "tests"):
    for path in sorted(pathlib.Path(root).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        def check(body, scope):
            seen = set()
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    if node.name in seen:
                        problems.append(f"{path}: duplicate {node.name} in {scope}")
                    seen.add(node.name)
                    if isinstance(node, ast.ClassDef):
                        check(node.body, node.name)
        check(tree.body, "module")
for p in problems:
    print("  [FAIL] " + p)
if not problems:
    print("  [ok]   no duplicate functions or classes")
sys.exit(1 if problems else 0)
PYEOF
[ $? -eq 0 ] && PASS=$((PASS+1)) || FAIL=$((FAIL+1))

echo
echo "== 5. Memo"
grep -m1 -o "DOC ADF-DEC-V[0-9.]*" docs/decision-memo.md 2>/dev/null | sed 's/^/  version: /' || warn "memo version line not found"

echo
echo "== 6. Tests and layering"
if [ -x .venv/bin/pytest ]; then
  PYTEST=.venv/bin/pytest
else
  PYTEST=$(command -v pytest || echo pytest)
fi
if [ -x "$PYTEST" ]; then
  OUT=$("$PYTEST" -q 2>&1 | tail -n 3)
  echo "$OUT" | sed 's/^/  /'
  echo "$OUT" | grep -q "passed" && ! echo "$OUT" | grep -qE "failed|error" && ok "pytest green" || bad "pytest not green"
else
  warn "pytest not found; activate the venv"
fi
if [ -x .venv/bin/lint-imports ]; then
  LINT_IMPORTS=.venv/bin/lint-imports
else
  LINT_IMPORTS=$(command -v lint-imports || echo lint-imports)
fi
if [ -x "$LINT_IMPORTS" ]; then
  LI=$("$LINT_IMPORTS" 2>&1 | grep -E "KEPT|BROKEN|Contracts:" )
  echo "$LI" | sed 's/^/  /'
  echo "$LI" | grep -q "0 broken" && ok "import layering kept" || bad "import layering broken"
else
  warn "lint-imports not found; activate the venv"
fi

echo
echo "== 7. CI (optional)"
if command -v gh >/dev/null 2>&1; then
  gh run list --limit 3 2>/dev/null | sed 's/^/  /' || warn "gh could not list runs (not logged in?)"
else
  warn "GitHub CLI not installed; check the Actions tab in the browser"
fi

echo
echo "== Summary: $PASS ok, $WARN warnings, $FAIL failures"
[ "$FAIL" = 0 ] && echo "Repository state looks complete for this branch." || echo "Fix the [FAIL] items above, then rerun."
