#!/system/bin/sh
# Read-only runtime status & diagnostics viewer for Root Managers.

MODDIR=${0%/*}

# shellcheck source=firmware.sh
. "$MODDIR/firmware.sh"

echo "=== Fix Signal for OnePlus 13 (AOSP & OOS) ==="
echo "prjname : $(fso_trim "$(fso_getprop ro.boot.prjname)")"
echo "slot    : $(fso_trim "$(fso_getprop ro.boot.slot_suffix)")"
echo "SDK     : $(fso_trim "$(fso_getprop ro.build.version.sdk)")"
echo "vendor  : $(fso_trim "$(fso_getprop ro.vendor.build.fingerprint)")"

if resolve_active_gen "$MODDIR" && load_firmware_meta "$ACTIVE_GEN" "$MODDIR"; then
  if [ "$ACTIVE_MISMATCH" = "1" ]; then
    echo "active  : ColorOS ${IMAGE_GEN} -> ${IMAGE_FIRMWARE} (package pinned; detected ${DETECT_GEN} via ${DETECT_SOURCE})"
  else
    echo "active  : ColorOS ${IMAGE_GEN} -> ${IMAGE_FIRMWARE} (via ${DETECT_SOURCE})"
  fi
else
  echo "active  : detection/metadata failed"
fi

SLOT=$(fso_trim "$(fso_getprop ro.boot.slot_suffix)")
NVBK_PART="/dev/block/bootdevice/by-name/oplusstanvbk${SLOT}"
if [ -L "$NVBK_PART" ]; then
  TARGET=$(readlink -f "$NVBK_PART")
  echo "symlink : ${NVBK_PART} -> ${TARGET}"
  echo "selinux : link=$(/system/bin/stat -c %C "$NVBK_PART" 2>/dev/null || echo unknown) dev=$(/system/bin/stat -c %C "$TARGET" 2>/dev/null || echo unknown)"
else
  echo "symlink : missing (${NVBK_PART})"
fi

RMT_PID=$(pidof rmt_storage 2>/dev/null || true)
if [ -n "$RMT_PID" ]; then
  RMT_OPEN=""
  for _fd in "/proc/${RMT_PID}/fd"/*; do
    _fd_target=$(readlink "$_fd" 2>/dev/null || true)
    case "$_fd_target" in
      */sdf*_mod) RMT_OPEN="$_fd_target"; break ;;
    esac
  done
  if [ -n "$RMT_OPEN" ]; then
    echo "rmt_st  : OK (rmt_storage pid ${RMT_PID} opened ${RMT_OPEN})"
  else
    echo "rmt_st  : running (pid ${RMT_PID}), no *_mod fd visible"
  fi
else
  echo "rmt_st  : rmt_storage pid not found"
fi

if [ -r "$MODDIR/post-fs-data.log" ]; then
  echo
  echo "--- post-fs-data.log ---"
  cat "$MODDIR/post-fs-data.log"
fi
