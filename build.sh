#!/usr/bin/env sh
# Builds independent per-generation flashable Magisk / KernelSU / BakaSU / APatch ZIPs.
# Shared between local development and GitHub Actions so local and CI artifacts match.
#
# Usage:
#   ./build.sh [output-dir]                  # builds one ZIP per bundled generation
#   ./build.sh [output-dir] --gen 16         # builds only ColorOS 16 ZIP
#   ./build.sh [output-dir] --gen 16,17      # builds ColorOS 16 and 17 ZIPs
set -eu

SRCDIR="$(cd "$(dirname "$0")" && pwd)"
OUTDIR_RAW="$SRCDIR/dist"
TARGET_GENS=""

if [ "$#" -gt 0 ]; then
  case "$1" in
    --*) ;;
    *) OUTDIR_RAW="$1"; shift ;;
  esac
fi

while [ "$#" -gt 0 ]; do
  case "$1" in
    --gen)
      [ "$#" -ge 2 ] || { echo "ERROR: --gen requires a value" >&2; exit 1; }
      TARGET_GENS="$2"
      shift 2
      ;;
    --gen=*)
      TARGET_GENS="${1#--gen=}"
      shift
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

mkdir -p "$OUTDIR_RAW"
OUTDIR="$(cd "$OUTDIR_RAW" && pwd)"

ID=$(sed -n 's/^id=//p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')
if [ -z "$ID" ]; then
  echo "ERROR: module.prop is missing id" >&2
  exit 1
fi

# shellcheck source=firmware.sh
. "$SRCDIR/firmware.sh"

if [ -z "$TARGET_GENS" ] || [ "$TARGET_GENS" = "all" ]; then
  GENS=$(list_bundled_gens "$SRCDIR") || {
    echo "ERROR: no bundled firmware generations under nvbk/" >&2
    exit 1
  }
else
  GENS=$(printf '%s\n' "$TARGET_GENS" | tr ',' ' ')
fi

REPO_SLUG=$(sed -n 's|^updateJson=https://raw\.githubusercontent\.com/\([^/]*/[^/]*\)/.*|\1|p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')
[ -n "$REPO_SLUG" ] || REPO_SLUG="hot-YUser/fix-signal-oneplus13-aosp"

PAYLOAD_FILES="action.sh customize.sh firmware.sh module.prop post-fs-data.sh system.prop LICENSE README.md"
CR=$(printf '\r')

pack_zip() {
  _stage="$1"
  _zip="$2"
  rm -f "$_zip"
  if command -v zip >/dev/null 2>&1; then
    ( cd "$_stage" && zip -qr "$_zip" . )
  elif command -v python3 >/dev/null 2>&1 || command -v python >/dev/null 2>&1; then
    _py="python"
    command -v python3 >/dev/null 2>&1 && _py="python3"
    _pstage="$_stage"
    _pzip="$_zip"
    if command -v cygpath >/dev/null 2>&1; then
      _pstage="$(cygpath -w "$_stage")"
      _pzip="$(cygpath -w "$_zip")"
    fi
    "$_py" - "$_pstage" "$_pzip" <<'PY'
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
}

for gen in $GENS; do
  if ! verify_firmware_image "$gen" "$SRCDIR"; then
    echo "ERROR: $VERIFY_ERROR" >&2
    exit 1
  fi

  STAGE="$OUTDIR/stage-${gen}"
  rm -rf "$STAGE"
  mkdir -p "$STAGE/nvbk/${gen}"

  cp -r "$SRCDIR/META-INF" "$STAGE/"
  cp "$SRCDIR/nvbk/README.txt" "$STAGE/nvbk/"
  cp "$SRCDIR/nvbk/${gen}/firmware.prop" "$SRCDIR/nvbk/${gen}/oplusstanvbk.img" "$STAGE/nvbk/${gen}/"
  for f in $PAYLOAD_FILES; do cp "$SRCDIR/$f" "$STAGE/"; done

  # Stamp per-generation metadata into the staged module.prop so each standalone
  # ZIP displays its exact ColorOS version and tracks its own updates/<gen>.json.
  GEN_PROP_FILE="$SRCDIR/updates/${gen}.json"
  GEN_VER="ColorOS ${gen} (${IMAGE_FIRMWARE})"
  GEN_CODE=""
  if [ -r "$GEN_PROP_FILE" ]; then
    _u_ver=$(sed -n 's/^[[:space:]]*"version":[[:space:]]*"\([^"]*\)".*/\1/p' "$GEN_PROP_FILE" | head -n 1)
    _u_code=$(sed -n 's/^[[:space:]]*"versionCode":[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$GEN_PROP_FILE" | head -n 1)
    [ -n "$_u_ver" ] && GEN_VER="$_u_ver"
    [ -n "$_u_code" ] && GEN_CODE="$_u_code"
  fi
  if [ -z "$GEN_CODE" ]; then
    GEN_CODE=$(sed -n 's/^versionCode=//p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')
  fi
  [ -n "$GEN_CODE" ] || GEN_CODE="1"

  GEN_DESC=$(sed -n 's/^description=//p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')
  GEN_AUTHOR=$(sed -n 's/^author=//p' "$SRCDIR/module.prop" | head -n 1 | tr -d '\r\n')

  {
    printf 'id=%s\n' "$ID"
    printf 'name=Fix Signal for OnePlus 13 (AOSP & OOS · ColorOS %s)\n' "$gen"
    printf 'version=%s\n' "$GEN_VER"
    printf 'versionCode=%s\n' "$GEN_CODE"
    printf 'author=%s\n' "$GEN_AUTHOR"
    printf 'description=%s\n' "$GEN_DESC"
    printf 'updateJson=https://raw.githubusercontent.com/%s/main/updates/%s.json\n' "$REPO_SLUG" "$gen"
  } > "$STAGE/module.prop"

  # Reject CRLF line endings in shipped text files; Android mksh chokes on \r.
  BAD_CRLF=""
  for f in \
    "$STAGE/action.sh" "$STAGE/customize.sh" "$STAGE/firmware.sh" \
    "$STAGE/post-fs-data.sh" "$STAGE/system.prop" "$STAGE/module.prop" \
    "$STAGE/META-INF/com/google/android/update-binary" \
    "$STAGE/META-INF/com/google/android/updater-script" \
    "$STAGE/nvbk/${gen}/firmware.prop"; do
    [ -f "$f" ] || continue
    if grep -q "$CR" "$f" 2>/dev/null; then
      BAD_CRLF="${BAD_CRLF} ${f}"
    fi
  done
  if [ -n "$BAD_CRLF" ]; then
    echo "ERROR: CRLF line endings detected in:${BAD_CRLF}" >&2
    exit 1
  fi

  # Re-verify staged payload before packing.
  if ! verify_firmware_image "$gen" "$STAGE"; then
    echo "ERROR: staged validation failed: $VERIFY_ERROR" >&2
    exit 1
  fi

  ZIP="$OUTDIR/${ID}-ColorOS${gen}-${IMAGE_FIRMWARE}.zip"
  pack_zip "$STAGE" "$ZIP"
  rm -rf "$STAGE"
  echo "$ZIP"
done
