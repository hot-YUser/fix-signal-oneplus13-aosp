#!/system/bin/sh
# Shared firmware generation detection and image verification logic.
# Sourced by customize.sh, post-fs-data.sh, action.sh, and build.sh.
# shellcheck disable=SC2034

fso_getprop() {
  if command -v resetprop >/dev/null 2>&1; then
    resetprop "$1" 2>/dev/null
  else
    getprop "$1" 2>/dev/null
  fi
}

fso_trim() {
  printf '%s' "$1" | tr -d '\r\n' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//'
}

# Parse generation integer from an authentic OnePlus/OPPO build fingerprint, e.g.
# "OnePlus/CPH2653EEA/OP5D55L1:16/BP2A.250605.015/...:user/release-keys" -> "16".
# Ignores synthetic AOSP build-product fingerprints such as OnePlus/lineage_dodge.
parse_oplus_fp_gen() {
  _fp="$1"
  case "$_fp" in
    OnePlus/lineage_*|OnePlus/aosp_*|OnePlus/evolution_*|OnePlus/crdroid_*|OnePlus/yaap_*|OnePlus/derp_*|OnePlus/pixelos_*|OnePlus/nameless_*)
      return 1
      ;;
    OnePlus/*:*/*|OPPO/*:*/*|ONEPLUS/*:*/*)
      _after="${_fp#*:}"
      _gen="${_after%%/*}"
      _gen="${_gen%%.*}"
      case "$_gen" in
        ''|*[!0-9]*) return 1 ;;
        *) printf '%s\n' "$_gen"; return 0 ;;
      esac
      ;;
    *)
      return 1
      ;;
  esac
}

# Parse generation integer from OPLUS/OxygenOS version properties, e.g.
# "CPH2653_16.0.10.600(EX01)" or "PJZ110_17.0.2.300(CN01)" -> "16" / "17".
parse_oplus_ver_gen() {
  _ver="$1"
  case "$_ver" in
    *_*)
      _after="${_ver#*_}"
      _gen="${_after%%.*}"
      case "$_gen" in
        ''|*[!0-9]*) return 1 ;;
        *) printf '%s\n' "$_gen"; return 0 ;;
      esac
      ;;
    *)
      return 1
      ;;
  esac
}

# Map Android SDK level (>= 34) to major Android/ColorOS generation (35->15, 36->16, 37->17...).
sdk_to_gen() {
  case "$1" in
    ''|*[!0-9]*) return 1 ;;
  esac
  if [ "$1" -lt 34 ]; then
    return 1
  fi
  printf '%s\n' "$(( $1 - 20 ))"
}

# Detect the active vendor/OS ColorOS generation.
# Priority:
#   1. Manual override file ($moddir/firmware_gen or /data/adb/fix-signal-oneplus13-aosp.gen)
#   2. ro.vendor.build.fingerprint (immune to GMS/PIF spoofing; catches AOSP SDK 37 + OOS 16 vendor)
#   3. ro.odm.build.fingerprint
#   4. Stock OxygenOS/ColorOS version properties (ro.oplus.version.my_product / ro.rom.version)
#   5. Android SDK fallback (ro.build.version.sdk)
# Sets DETECT_GEN, DETECT_SOURCE, DETECT_SDK on success.
detect_firmware_gen() {
  _moddir="$1"
  _global_override="${FSO_OVERRIDE_FILE:-/data/adb/fix-signal-oneplus13-aosp.gen}"
  DETECT_GEN=""
  DETECT_SOURCE=""
  DETECT_SDK=$(fso_trim "$(fso_getprop ro.build.version.sdk)")

  for _ov in "$_moddir/firmware_gen" "$_global_override"; do
    if [ -r "$_ov" ]; then
      _raw=$(head -n 1 "$_ov" 2>/dev/null)
      _val=$(fso_trim "$_raw")
      case "$_val" in
        ''|*[!0-9]*) ;;
        *)
          DETECT_GEN="$_val"
          DETECT_SOURCE="override:$_ov"
          return 0
          ;;
      esac
    fi
  done

  _vfp=$(fso_trim "$(fso_getprop ro.vendor.build.fingerprint)")
  if _gen=$(parse_oplus_fp_gen "$_vfp"); then
    DETECT_GEN="$_gen"
    DETECT_SOURCE="vendor_fingerprint"
    return 0
  fi

  _ofp=$(fso_trim "$(fso_getprop ro.odm.build.fingerprint)")
  if _gen=$(parse_oplus_fp_gen "$_ofp"); then
    DETECT_GEN="$_gen"
    DETECT_SOURCE="odm_fingerprint"
    return 0
  fi

  for _prop in ro.oplus.version.my_product ro.rom.version; do
    _pval=$(fso_trim "$(fso_getprop "$_prop")")
    if _gen=$(parse_oplus_ver_gen "$_pval"); then
      DETECT_GEN="$_gen"
      DETECT_SOURCE="prop:$_prop"
      return 0
    fi
  done

  if _gen=$(sdk_to_gen "$DETECT_SDK"); then
    DETECT_GEN="$_gen"
    DETECT_SOURCE="sdk_fallback"
    return 0
  fi

  return 1
}

# List all numeric bundled firmware generations under $moddir/nvbk, sorted numerically.
list_bundled_gens() {
  _moddir="$1"
  _found=""
  for _dir in "$_moddir"/nvbk/*; do
    [ -d "$_dir" ] || continue
    _name="${_dir##*/}"
    case "$_name" in
      ''|*[!0-9]*) continue ;;
    esac
    if [ -z "$_found" ]; then
      _found="$_name"
    else
      _found="${_found}
${_name}"
    fi
  done
  [ -n "$_found" ] || return 1
  printf '%s\n' "$_found" | sort -n
}

# Resolve which bundled generation to activate inside $moddir.
# - Single-generation ZIPs (official per-generation releases): always activate the
#   bundled generation (still records DETECT_GEN / DETECT_SOURCE so scripts can warn
#   if the detected vendor generation differs from the package the user chose).
# - Multi-generation bundles: require an exact match against detected generation.
# Sets ACTIVE_GEN and ACTIVE_MISMATCH ("0" or "1") on success.
resolve_active_gen() {
  _moddir="$1"
  ACTIVE_GEN=""
  ACTIVE_MISMATCH="0"
  _gens=$(list_bundled_gens "$_moddir") || return 1
  _count=0
  _only=""
  for _g in $_gens; do
    _count=$(( _count + 1 ))
    _only="$_g"
  done

  if detect_firmware_gen "$_moddir"; then
    if [ "$_count" -eq 1 ]; then
      ACTIVE_GEN="$_only"
      if [ "$DETECT_GEN" != "$_only" ]; then
        ACTIVE_MISMATCH="1"
      fi
      return 0
    fi
    ACTIVE_GEN="$DETECT_GEN"
    return 0
  fi

  if [ "$_count" -eq 1 ]; then
    ACTIVE_GEN="$_only"
    DETECT_SOURCE="single_package"
    return 0
  fi
  return 1
}

# Read firmware metadata for a specific generation.
# Usage: load_firmware_meta <gen> <moddir>
# Sets IMAGE_GEN, IMAGE_PATH, IMAGE_META, IMAGE_FIRMWARE, IMAGE_OTA_VERSION, IMAGE_SIZE, IMAGE_SHA256.
load_firmware_meta() {
  _gen="$1"
  _moddir="$2"
  case "$_gen" in
    ''|*[!0-9]*) return 1 ;;
  esac

  IMAGE_GEN="$_gen"
  IMAGE_PATH="$_moddir/nvbk/$_gen/oplusstanvbk.img"
  IMAGE_META="$_moddir/nvbk/$_gen/firmware.prop"
  IMAGE_FIRMWARE=""
  IMAGE_OTA_VERSION=""
  IMAGE_SIZE=""
  IMAGE_SHA256=""

  [ -r "$IMAGE_META" ] || return 1

  IMAGE_FIRMWARE=$(fso_trim "$(sed -n 's/^version=//p' "$IMAGE_META" | head -n 1)")
  IMAGE_OTA_VERSION=$(fso_trim "$(sed -n 's/^ota_version=//p' "$IMAGE_META" | head -n 1)")
  IMAGE_SIZE=$(fso_trim "$(sed -n 's/^size=//p' "$IMAGE_META" | head -n 1)")
  IMAGE_SHA256=$(fso_trim "$(sed -n 's/^sha256=//p' "$IMAGE_META" | head -n 1)")

  case "$IMAGE_FIRMWARE" in
    "$_gen".*) ;;
    *) return 1 ;;
  esac
  case "$IMAGE_SIZE" in
    ''|*[!0-9]*) return 1 ;;
  esac
  if [ "$IMAGE_SIZE" -le 0 ]; then
    return 1
  fi
  case "$IMAGE_SHA256" in
    '') ;;
    *[!0-9a-fA-F]*) return 1 ;;
    *)
      if [ "${#IMAGE_SHA256}" -ne 64 ]; then
        return 1
      fi
      ;;
  esac
  return 0
}

fso_sha256_file() {
  _file="$1"
  if [ -x /system/bin/sha256sum ]; then
    /system/bin/sha256sum "$_file" 2>/dev/null | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$_file" 2>/dev/null | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$_file" 2>/dev/null | awk '{print $1}'
  else
    return 1
  fi
}

# Validate that the bundled image for <gen> exists, matches expected byte size,
# and (when sha256sum is available and sha256 is declared) matches SHA-256.
# Sets VERIFY_ERROR on failure.
verify_firmware_image() {
  _gen="$1"
  _moddir="$2"
  VERIFY_ERROR=""

  if ! load_firmware_meta "$_gen" "$_moddir"; then
    VERIFY_ERROR="ColorOS $_gen firmware metadata is missing or invalid ($IMAGE_META)"
    return 1
  fi
  if [ ! -r "$IMAGE_PATH" ]; then
    VERIFY_ERROR="ColorOS $_gen firmware image is missing or unreadable ($IMAGE_PATH)"
    return 1
  fi
  _actual_size=$(wc -c < "$IMAGE_PATH" | tr -d '[:space:]')
  if [ "$_actual_size" != "$IMAGE_SIZE" ]; then
    VERIFY_ERROR="ColorOS $_gen image size $_actual_size bytes (expected $IMAGE_SIZE)"
    return 1
  fi
  if [ -n "$IMAGE_SHA256" ]; then
    if _actual_sha=$(fso_sha256_file "$IMAGE_PATH"); then
      _actual_sha_lc=$(printf '%s' "$_actual_sha" | tr 'A-F' 'a-f')
      _expect_sha_lc=$(printf '%s' "$IMAGE_SHA256" | tr 'A-F' 'a-f')
      if [ "$_actual_sha_lc" != "$_expect_sha_lc" ]; then
        VERIFY_ERROR="ColorOS $_gen image SHA-256 mismatch ($_actual_sha_lc != $_expect_sha_lc)"
        return 1
      fi
    fi
  fi
  return 0
}
