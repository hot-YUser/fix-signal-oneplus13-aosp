#!/system/bin/sh
# Executed in post-fs-data mode before rmt_storage opens oplusstanvbk.
#
# Original NV redirection mechanism credit: rapperskull (Apache-2.0)
# AOSP dynamic SELinux context preservation & multi-gen vendor detection:
#   hot-YUser/fix-signal-oneplus13-aosp

MODDIR=${0%/*}

# shellcheck source=firmware.sh
. "$MODDIR/firmware.sh"

LOGFILE="${MODDIR}/post-fs-data.log"
MODFILEMOUNTED="${MODDIR}/nvbk/mounted"
BLOCK_ROOT="${FSO_BLOCK_ROOT:-/dev/block}"
LOCK_DIR="${FSO_LOCK_DIR:-/dev/fix-signal-oneplus13-aosp.lock}"
DEFAULT_SELINUX_CTX="u:object_r:vendor_custom_ab_block_device:s0"
LOCK_HELD=0

# Keep previous boot's log so regressions remain inspectable after reboot.
[ -f "$LOGFILE" ] && mv -f "$LOGFILE" "${LOGFILE}.1"

exec > "$LOGFILE"
exec 2>&1

fso_lock() {
  if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    if [ -r "$LOCK_DIR/pid" ]; then
      _owner=$(cat "$LOCK_DIR/pid" 2>/dev/null)
      case "$_owner" in
        ''|*[!0-9]*) return 1 ;;
      esac
      if ! kill -0 "$_owner" 2>/dev/null; then
        rm -f "$LOCK_DIR/pid"
        rmdir "$LOCK_DIR" 2>/dev/null || return 1
        mkdir "$LOCK_DIR" 2>/dev/null || return 1
      else
        echo "INFO: Another instance (pid $_owner) is running; skipping."
        return 1
      fi
    else
      return 1
    fi
  fi
  printf '%s\n' "$$" > "$LOCK_DIR/pid"
  LOCK_HELD=1
}

fso_unlock() {
  if [ "$LOCK_HELD" = "1" ]; then
    rm -f "$LOCK_DIR/pid"
    rmdir "$LOCK_DIR" 2>/dev/null || true
    LOCK_HELD=0
  fi
}

read_selinux_ctx() {
  _target="$1"
  _ctx=""
  if [ -n "${FSO_STAT_BIN:-}" ]; then
    _ctx=$("$FSO_STAT_BIN" -c %C "$_target" 2>/dev/null)
  elif [ -x /system/bin/stat ]; then
    _ctx=$(/system/bin/stat -c %C "$_target" 2>/dev/null)
  elif command -v stat >/dev/null 2>&1; then
    _ctx=$(stat -c %C "$_target" 2>/dev/null)
  fi
  case "$_ctx" in
    u:*:*) printf '%s\n' "$_ctx"; return 0 ;;
  esac

  # Android toybox find has no SELinux -Z output; ls -dZ is the standard fallback.
  # shellcheck disable=SC2012
  if [ -n "${FSO_LS_BIN:-}" ]; then
    _ctx=$("$FSO_LS_BIN" -dZ "$_target" 2>/dev/null | awk '{print $1}')
  elif [ -x /system/bin/ls ]; then
    _ctx=$(/system/bin/ls -dZ "$_target" 2>/dev/null | awk '{print $1}')
  else
    _ctx=$(ls -dZ "$_target" 2>/dev/null | awk '{print $1}')
  fi
  case "$_ctx" in
    u:*:*) printf '%s\n' "$_ctx"; return 0 ;;
  esac
  return 1
}

run_chcon() {
  if [ -n "${FSO_CHCON_BIN:-}" ]; then
    "$FSO_CHCON_BIN" "$@"
  elif [ -x /system/bin/chcon ]; then
    /system/bin/chcon "$@"
  else
    chcon "$@"
  fi
}

run_losetup() {
  if [ -n "${FSO_LOSETUP_BIN:-}" ]; then
    "$FSO_LOSETUP_BIN" "$@"
  else
    # Absolute path avoids busybox losetup applets that reject toybox '-sf'.
    /system/bin/losetup "$@"
  fi
}

trap fso_unlock EXIT
fso_lock || exit 0

PRJNAME=$(fso_trim "$(fso_getprop ro.boot.prjname)")
if [ "$PRJNAME" != "23821" ]; then
  echo "ERROR: Unsupported hardware prjname '${PRJNAME:-unknown}' (expected 23821); leaving partition unchanged."
  exit 1
fi

SLOT=$(fso_trim "$(fso_getprop ro.boot.slot_suffix)")
case "$SLOT" in
  _a|_b) ;;
  *)
    echo "ERROR: Invalid boot slot '${SLOT:-unknown}'; leaving partition unchanged."
    exit 1
    ;;
esac

if ! resolve_active_gen "$MODDIR"; then
  echo "ERROR: Unable to detect ColorOS/vendor generation (SDK ${DETECT_SDK:-unknown}); leaving partition unchanged."
  exit 1
fi

if ! verify_firmware_image "$ACTIVE_GEN" "$MODDIR"; then
  echo "ERROR: $VERIFY_ERROR; leaving partition unchanged."
  exit 1
fi

MODFILE="$IMAGE_PATH"
NVBK_PART="${BLOCK_ROOT}/bootdevice/by-name/oplusstanvbk${SLOT}"

echo "Device prjname: ${PRJNAME}"
if [ "$ACTIVE_MISMATCH" = "1" ]; then
  echo "Generation: ColorOS ${IMAGE_GEN} (package pinned; detected=${DETECT_GEN} via ${DETECT_SOURCE}, SDK=${DETECT_SDK:-unknown})"
else
  echo "Generation: ColorOS ${IMAGE_GEN} (source=${DETECT_SOURCE}, SDK=${DETECT_SDK:-unknown})"
fi
echo "Firmware: ${IMAGE_FIRMWARE} (${IMAGE_OTA_VERSION:-n/a})"
echo "Image: ${MODFILE} (${IMAGE_SIZE} bytes, sha256=${IMAGE_SHA256:-n/a})"
echo "Slot: ${SLOT}"
echo "Partition symlink: ${NVBK_PART}"
echo

if [ ! -L "$NVBK_PART" ]; then
  echo "ERROR: ${NVBK_PART} does not exist or is not a symlink."
  exit 1
fi

ls -laZ "$NVBK_PART" 2>/dev/null || ls -la "$NVBK_PART"
echo

ORIG="$(readlink -f "$NVBK_PART")"
case "$ORIG" in
  *_mod)
    echo "INFO: ${NVBK_PART} already points to replacement device ${ORIG}; skipping."
    exit 0
    ;;
  "${BLOCK_ROOT}"/sd*) ;;
  *)
    echo "ERROR: Unexpected underlying device '${ORIG}'; refusing to remap."
    exit 1
    ;;
esac

DEV="${ORIG}_mod"
if [ -e "$DEV" ]; then
  echo "ERROR: Replacement device ${DEV} already exists unexpectedly; leaving partition unchanged."
  exit 1
fi

# Capture native SELinux contexts BEFORE modifying the symlink.
# OxygenOS uses vendor_custom_ab_block_device; LineageOS/EvoX/crDroid AOSP
# uses vendor_modem_efs_partition_device (only type granted to vendor_rmt_storage).
ORIG_CTX=$(read_selinux_ctx "$ORIG") || {
  echo "WARN: Could not read SELinux context of ${ORIG}; falling back to ${DEFAULT_SELINUX_CTX}"
  ORIG_CTX="$DEFAULT_SELINUX_CTX"
}
LINK_CTX=$(read_selinux_ctx "$NVBK_PART") || LINK_CTX="$ORIG_CTX"

echo "Original device: ${ORIG} (context=${ORIG_CTX})"
echo "Symlink context: ${LINK_CTX}"
echo

if ! cp "$MODFILE" "${MODFILEMOUNTED}.tmp" || ! mv -f "${MODFILEMOUNTED}.tmp" "$MODFILEMOUNTED"; then
  rm -f "${MODFILEMOUNTED}.tmp"
  echo "ERROR: Cannot stage firmware image to ${MODFILEMOUNTED}; leaving partition unchanged."
  exit 1
fi

# Keep the UFS block prefix (/dev/block/sdX...) so gpt-utils's gpt_get_header()
# opens /dev/block/sdX instead of failing on truncated /dev/block/loo.
LOOP_DEV="$(run_losetup -sf "$MODFILEMOUNTED")"
if [ -z "$LOOP_DEV" ]; then
  echo "ERROR: Cannot attach loop device for ${MODFILEMOUNTED}."
  exit 1
fi

if ! mv -f "$LOOP_DEV" "$DEV"; then
  run_losetup -d "$LOOP_DEV" 2>/dev/null || true
  echo "ERROR: Cannot rename loop device ${LOOP_DEV} to ${DEV}."
  exit 1
fi

if ! run_chcon -v "$ORIG_CTX" "$DEV"; then
  echo "ERROR: Failed to apply SELinux context ${ORIG_CTX} to ${DEV}; reverting."
  run_losetup -d "$DEV" 2>/dev/null || true
  rm -f "$DEV"
  exit 1
fi

echo "Created loop device ${DEV}"
ls -laZ "$DEV" 2>/dev/null || ls -la "$DEV"
echo

if ! ln -sfv "$DEV" "$NVBK_PART"; then
  echo "ERROR: Failed to redirect symlink ${NVBK_PART} -> ${DEV}."
  exit 1
fi

run_chcon -hv "$LINK_CTX" "$NVBK_PART" || echo "WARN: Could not restore symlink SELinux context ${LINK_CTX}."
echo
ls -laZ "$NVBK_PART" 2>/dev/null || ls -la "$NVBK_PART"
