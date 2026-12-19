#!/usr/bin/env sh
# Builds the flashable Magisk / KernelSU / BakaSU / APatch module ZIP.
# Shared between local development and GitHub Actions so local and CI artifacts match.
#
# Usage: ./build.sh [output-dir]
set -eu

SRCDIR="$(cd "$(dirname "$0")" && pwd)"
OUTDIR="${1:-$SRCDIR/dist}"
STAGE="$OUTDIR/stage"

ID=$(sed -n 's/^id=//p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')
VERSION=$(sed -n 's/^version=//p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')
if [ -z "$ID" ] || [ -z "$VERSION" ]; then
  echo "ERROR: module.prop is missing id or version" >&2
  exit 1
fi
ZIP="$OUTDIR/${ID}-${VERSION}.zip"

PAYLOAD_DIRS="META-INF nvbk"
PAYLOAD_FILES="action.sh customize.sh firmware.sh module.prop post-fs-data.sh system.prop LICENSE README.md"

rm -rf "$STAGE" "$ZIP"
mkdir -p "$STAGE"

for d in $PAYLOAD_DIRS; do cp -r "$SRCDIR/$d" "$STAGE/"; done
for f in $PAYLOAD_FILES; do cp "$SRCDIR/$f" "$STAGE/"; done

# Strip any runtime transient files if present in a developer's working tree.
rm -f "$STAGE/nvbk/mounted" "$STAGE/nvbk/mounted.tmp"

# Reject CRLF line endings in shipped text files; Android mksh chokes on \r.
CR=$(printf '\r')
BAD_CRLF=""
for f in \
  "$STAGE/action.sh" "$STAGE/customize.sh" "$STAGE/firmware.sh" \
  "$STAGE/post-fs-data.sh" "$STAGE/system.prop" "$STAGE/module.prop" \
  "$STAGE/META-INF/com/google/android/update-binary" \
  "$STAGE/META-INF/com/google/android/updater-script" \
  "$STAGE"/nvbk/*/firmware.prop; do
  [ -f "$f" ] || continue
  if grep -q "$CR" "$f" 2>/dev/null; then
    BAD_CRLF="${BAD_CRLF} ${f}"
  fi
done
if [ -n "$BAD_CRLF" ]; then
  echo "ERROR: CRLF line endings detected in:${BAD_CRLF}" >&2
  exit 1
fi

# Validate every bundled firmware generation via the exact runtime verifier.
# shellcheck source=firmware.sh
. "$SRCDIR/firmware.sh"
GENS=$(list_bundled_gens "$STAGE") || {
  echo "ERROR: no bundled firmware generations under nvbk/" >&2
  exit 1
}
for gen in $GENS; do
  if ! verify_firmware_image "$gen" "$STAGE"; then
    echo "ERROR: $VERIFY_ERROR" >&2
    exit 1
  fi
done

if command -v zip >/dev/null 2>&1; then
  ( cd "$STAGE" && zip -qr "$ZIP" . )
elif command -v python3 >/dev/null 2>&1; then
  python3 - "$STAGE" "$ZIP" <<'PY'
import os, sys, zipfile
stage, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for root, dirs, files in os.walk(stage):
        dirs.sort()
        for fn in sorted(files):
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, stage).replace("\\", "/")
            zf.write(full, rel)
PY
elif command -v python >/dev/null 2>&1; then
  python - "$STAGE" "$ZIP" <<'PY'
import os, sys, zipfile
stage, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for root, dirs, files in os.walk(stage):
        dirs.sort()
        for fn in sorted(files):
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, stage).replace("\\", "/")
            zf.write(full, rel)
PY
else
  echo "ERROR: need 'zip' or 'python3' to build the module archive" >&2
  exit 1
fi

rm -rf "$STAGE"
echo "$ZIP"
