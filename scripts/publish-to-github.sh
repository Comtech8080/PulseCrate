#!/usr/bin/env bash
# Run from the extracted PulseCrate v1.2.35 development source directory.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="${PULSECRATE_REPO_URL:-https://github.com/Comtech8080/PulseCrate.git}"
for item in src web migrations config docs packaging scripts; do
  [[ -e "$ROOT/$item" ]] || { echo "Missing $item" >&2; exit 1; }
done
command -v git >/dev/null || { echo 'git is required' >&2; exit 1; }
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
git clone "$REPO" "$WORK/repo"
cd "$WORK/repo"
[[ "$(git branch --show-current)" == main ]] || { echo 'Expected main branch' >&2; exit 1; }
for dir in src web migrations config docs packaging; do
  [[ ! -e "$dir" ]] || { echo "Refusing to overwrite existing $dir" >&2; exit 1; }
  cp -a "$ROOT/$dir" .
done
mkdir -p scripts
for script in "$ROOT"/scripts/*; do
  file="$(basename "$script")"
  [[ -e "scripts/$file" ]] || cp -a "$script" "scripts/$file"
done
git add src web migrations config docs packaging scripts
git diff --cached --check
if git diff --cached --quiet; then echo 'Already imported'; exit 0; fi
git commit -m "Import recovered PulseCrate v1.2.35 source and packaging"
git push origin main
echo "Source imported to $REPO"
