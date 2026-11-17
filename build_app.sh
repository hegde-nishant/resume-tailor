#!/bin/bash
# Build the standalone macOS app into dist/Resume Tailor.app
set -e
cd "$(dirname "$0")"
[ -d .venv ] || { /opt/homebrew/bin/python3.13 -m venv .venv; .venv/bin/pip install -q -r requirements.txt; }
.venv/bin/pip install -q pyinstaller
.venv/bin/pyinstaller --noconfirm --clean ResumeTailor.spec
echo "Built: dist/Resume Tailor.app  (drag it into /Applications)"
