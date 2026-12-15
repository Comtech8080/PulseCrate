#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(tr -d '\r\n' < "$ROOT/VERSION")"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([+~.-][A-Za-z0-9.+~-]+)?$ ]] || { echo "Invalid Debian version: $VERSION" >&2; exit 1; }
command -v dpkg-deb >/dev/null || { echo "dpkg-deb is required" >&2; exit 1; }
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
install -d "$STAGE/DEBIAN" "$STAGE/usr/lib/pulsecrate/pulsecrate" "$STAGE/usr/share/pulsecrate/web" "$STAGE/usr/share/pulsecrate/migrations" "$STAGE/usr/share/doc/pulsecrate" "$STAGE/lib/systemd/system" "$STAGE/lib/udev/rules.d" "$STAGE/etc/pulsecrate"
cp -a "$ROOT/src/pulsecrate/." "$STAGE/usr/lib/pulsecrate/pulsecrate/"
python3 - "$STAGE/usr/lib/pulsecrate/pulsecrate/__init__.py" "$VERSION" <<'PY'
import re, sys
path, version = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
text = re.sub(r'__version__\s*=\s*"[^"]*"', '__version__ = "{}"'.format(version), text)
open(path, "w", encoding="utf-8").write(text)
PY
find "$STAGE/usr/lib/pulsecrate/pulsecrate" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE/usr/lib/pulsecrate/pulsecrate" -type f -name "*.pyc" -delete
cp -a "$ROOT/web/." "$STAGE/usr/share/pulsecrate/web/"
sed -i "s#/app.js#/app.js?v=$VERSION#g; s#/app.css#/app.css?v=$VERSION#g; s#/progress.css#/progress.css?v=$VERSION#g; s#/sha256.js#/sha256.js?v=$VERSION#g; s#/xt-history.js#/xt-history.js?v=$VERSION#g; s#/voice-studio.js#/voice-studio.js?v=$VERSION#g; s#/voice-studio.css#/voice-studio.css?v=$VERSION#g" "$STAGE/usr/share/pulsecrate/web/index.html"
cp -a "$ROOT/migrations/." "$STAGE/usr/share/pulsecrate/migrations/"
cp "$ROOT/config/config.default.json" "$STAGE/usr/share/pulsecrate/config.default.json"
cp "$ROOT/docs/installed-README.md" "$STAGE/usr/share/doc/pulsecrate/README.md"
cp -a "$ROOT/packaging/systemd/." "$STAGE/lib/systemd/system/"
cp -a "$ROOT/packaging/udev/." "$STAGE/lib/udev/rules.d/"
cp "$ROOT/packaging/helpers/"* "$STAGE/usr/lib/pulsecrate/"
cp "$ROOT/packaging/debian/"* "$STAGE/DEBIAN/"
sed -i "s/^Version: .*/Version: $VERSION/" "$STAGE/DEBIAN/control"
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm" "$STAGE/DEBIAN/postrm" "$STAGE/usr/lib/pulsecrate/"pulsecrate-{eject-worker,format-drive,format-worker,update-helper,usb-mount}
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -name '*.py' -exec chmod 0644 {} +
mkdir -p "$ROOT/dist"
dpkg-deb --build --root-owner-group "$STAGE" "$ROOT/dist/pulsecrate_${VERSION}_all.deb"
echo "Created $ROOT/dist/pulsecrate_${VERSION}_all.deb"
