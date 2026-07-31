#!/usr/bin/env bash
#
# Render a week sheet to a one-page PDF.
#
#   scripts/pdf.sh          # newest week
#   scripts/pdf.sh 2        # week 2
#   scripts/pdf.sh 2 --open # render and open it
#
# Output goes to weeks/week-NN/week-NN.pdf. That path is published, and the week
# sheet links to it — so commit the PDF along with the HTML after regenerating.
#
# Notes on the headless-Chrome quirks this works around:
#   * Chrome refuses to start against a profile another instance holds, so this
#     uses a throwaway --user-data-dir and removes it on exit.
#   * A leftover headless Chrome from an earlier interrupted run will hold that
#     lock and make every later run hang. We reap our own strays before starting.
#   * --virtual-time-budget makes Chrome wait for layout/fonts before printing;
#     without it you can get a blank or half-styled page.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

WEEK="${1:-}"
OPEN=""
for arg in "$@"; do [ "$arg" = "--open" ] && OPEN=1; done
[ "${WEEK:-}" = "--open" ] && WEEK=""

# ---- pick the week -------------------------------------------------------
if [ -z "$WEEK" ]; then
  WEEK=$(ls -1 weeks 2>/dev/null | sed -n 's/^week-0*\([0-9][0-9]*\)$/\1/p' | sort -n | tail -1)
  if [ -z "$WEEK" ]; then
    echo "error: no weeks found under weeks/ — run scripts/build.py first" >&2
    exit 1
  fi
fi
PADDED=$(printf "%02d" "$WEEK")
SRC="$ROOT/weeks/week-$PADDED/index.html"

if [ ! -f "$SRC" ]; then
  echo "error: $SRC not found." >&2
  echo "       Available: $(ls -1 weeks 2>/dev/null | tr '\n' ' ')" >&2
  echo "       Did you add data/week-$PADDED.json and run scripts/build.py?" >&2
  exit 1
fi

# ---- locate Chrome -------------------------------------------------------
CHROME=""
for c in \
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  "/Applications/Chromium.app/Contents/MacOS/Chromium" \
  "$(command -v google-chrome || true)" \
  "$(command -v chromium || true)" \
  "$(command -v chromium-browser || true)"
do
  if [ -n "$c" ] && [ -x "$c" ]; then CHROME="$c"; break; fi
done

if [ -z "$CHROME" ]; then
  echo "error: no Chrome or Chromium found." >&2
  echo "       Alternative: open $SRC in a browser and print to PDF (⌘P)." >&2
  exit 1
fi

# ---- render --------------------------------------------------------------
OUT="$ROOT/weeks/week-$PADDED/week-$PADDED.pdf"
TMPROOT="${TMPDIR:-/tmp}"
TMPROOT="${TMPROOT%/}"
PROFILE="$(mktemp -d "$TMPROOT/mealplan-pdf.XXXXXX")"
cleanup() {
  pkill -f "user-data-dir=$PROFILE" 2>/dev/null || true
  rm -rf "$PROFILE"
}
trap cleanup EXIT

# Reap strays from an interrupted earlier run, or they hold the lock forever.
# No pre-run reap. It was scoped to the shared temp root, so a second render --
# in this checkout or any other using the same TMPDIR -- killed the first one's
# Chrome mid-page. Each run already gets a unique mktemp profile and an EXIT trap
# that kills only its own browser, which is sufficient.

# GNU coreutils `timeout` is not on a stock macOS box (Homebrew only), and the
# macOS Chrome paths above are the primary target. Absent, `timeout 90 ...`
# failed with 127 inside the set +e block below and surfaced as the misleading
# "Chrome produced no PDF" -- pointing at the wrong component entirely.
TIMEOUT_BIN="$(command -v timeout || command -v gtimeout || true)"
[ -n "$TIMEOUT_BIN" ] || echo "note: no timeout(1) found - running Chrome unbounded." >&2

rm -f "$OUT"
echo "Rendering week $WEEK -> weeks/week-$PADDED/week-$PADDED.pdf"

set +e
${TIMEOUT_BIN:+"$TIMEOUT_BIN" 90} "$CHROME" \
  --headless=new \
  --disable-gpu \
  --no-first-run \
  --no-default-browser-check \
  --user-data-dir="$PROFILE" \
  --virtual-time-budget=4000 \
  --no-pdf-header-footer \
  --print-to-pdf="$OUT" \
  "file://$SRC" >/dev/null 2>&1
CHROME_RC=$?
set -e

# Do NOT treat a non-zero Chrome status as failure on its own. Headless Chrome
# here writes the PDF immediately and then does not exit -- measured: the file
# lands in under a second, `timeout` reaps the process at the limit, and the
# result is a complete, byte-identical PDF with exit 124. Failing on the status
# deletes a good file. The size and page-count checks below decide instead; the
# status only annotates them.
if [ "$CHROME_RC" -ne 0 ]; then
  echo "note: Chrome exited $CHROME_RC (it often does not exit cleanly in" >&2
  echo "      headless print mode). Validating the output instead." >&2
fi

if [ ! -s "$OUT" ]; then
  echo "error: Chrome produced no PDF." >&2
  echo "       Try again; if it keeps failing, open $SRC and print with ⌘P." >&2
  exit 1
fi

# ---- verify it is genuinely one page ------------------------------------
PAGES=$(python3 - "$OUT" <<'PDFPY' 2>/dev/null || echo "?"
import re, sys
d = open(sys.argv[1], 'rb').read()
print(len(re.findall(rb'/Type\s*/Page[^s]', d)))
PDFPY
)

BYTES=$(wc -c < "$OUT" | tr -d ' ')
echo "  $PAGES page(s), $BYTES bytes"

if [ "$PAGES" = "?" ]; then
  echo "warning: could not count pages — verify $OUT by eye." >&2
fi
if [ "$PAGES" != "1" ] && [ "$PAGES" != "?" ]; then
  echo
  echo "  ⚠️  Expected 1 page. The sheet is designed to fit one Letter page —"
  echo "      if a week has longer panel text it can spill. Trim the panels in"
  echo "      data/week-$PADDED.json, or adjust the @media print block in"
  echo "      assets/style.css (font sizes there are tuned to just fit)."
fi

# The sheet only shows a "Download PDF" button once the file exists, so rebuild
# to pick it up. Buttons are .noprint, so this cannot change the PDF we just made.
if [ -f "$ROOT/scripts/build.py" ]; then
  python3 "$ROOT/scripts/build.py" >/dev/null && echo "  rebuilt HTML (download link now present)"
fi

[ -n "$OPEN" ] && command -v open >/dev/null && open "$OUT"

echo "Done: weeks/week-$PADDED/week-$PADDED.pdf  (commit it — the sheet links to it)"
