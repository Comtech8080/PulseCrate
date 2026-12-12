#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 -m compileall -q "$ROOT/src/pulsecrate"
for file in "$ROOT"/packaging/debian/{postinst,postrm,prerm} "$ROOT"/packaging/helpers/*; do
  if head -n 1 "$file" | grep -q '^#!/bin/sh'; then sh -n "$file"; fi
done
for f in "$ROOT"/web/*.js; do
  if command -v node >/dev/null; then node --check "$f"; fi
done
PYTHONPATH="$ROOT/src" python3 -m unittest discover -s "$ROOT/tests" -p 'test_*.py'
echo 'Static source checks passed'

node tests/test_approval_navigation.cjs
