#!/usr/bin/env bash
# Builds docs/guide.pdf from docs/guide.html using headless Chrome, then checks it is exactly 2 pages.
set -euo pipefail
cd "$(dirname "$0")/.."
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$CHROME" --headless --disable-gpu --no-pdf-header-footer --print-to-pdf=docs/guide.pdf docs/guide.html
# count pages straight from the PDF (Spotlight metadata lags a few seconds behind)
PAGES=$(python3 -c "import re,sys; print(len(re.findall(rb'/Type\s*/Page[^s]', open('docs/guide.pdf','rb').read())))")
echo "docs/guide.pdf built: ${PAGES} page(s)"
if [ "$PAGES" != "2" ]; then
  echo "WARNING: guide must be exactly 2 pages" >&2
  exit 1
fi
