#!/system/bin/sh
# Installer validation script executed by Magisk / KernelSU / BakaSU / APatch.

# shellcheck source=firmware.sh
. "$MODPATH/firmware.sh"

PRJNAME=$(fso_trim "$(fso_getprop ro.boot.prjname)")
if [ "$PRJNAME" != "23821" ]; then
  ui_print "! This module is for OnePlus 13 CN (PJZ110, prjname 23821) only."
  ui_print "! Detected prjname: ${PRJNAME:-unknown}"
  abort "> Aborting..."
fi

MODULES_ROOT="${FSO_MODULES_ROOT:-/data/adb/modules}"
LEGACY_MOD="$MODULES_ROOT/fix-signal-oneplus13"
if [ -d "$LEGACY_MOD" ] && [ ! -e "$LEGACY_MOD/disable" ] && [ ! -e "$LEGACY_MOD/remove" ]; then
  ui_print "! Conflicting active module detected: fix-signal-oneplus13"
  ui_print "! Disable or remove fix-signal-oneplus13 first to avoid loop-device races."
  abort "> Aborting..."
fi

BUNDLED_GENS=$(list_bundled_gens "$MODPATH") || abort "! No bundled firmware images found in module."
RETAINED_SUMMARY=""
for gen in $BUNDLED_GENS; do
  if ! verify_firmware_image "$gen" "$MODPATH"; then
    abort "! $VERIFY_ERROR"
  fi
  if [ -z "$RETAINED_SUMMARY" ]; then
    RETAINED_SUMMARY="ColorOS ${gen} (${IMAGE_FIRMWARE})"
  else
    RETAINED_SUMMARY="${RETAINED_SUMMARY}, ColorOS ${gen} (${IMAGE_FIRMWARE})"
  fi
done

if ! resolve_active_gen "$MODPATH"; then
  ui_print "! Unable to determine vendor/OS ColorOS generation."
  ui_print "! Detected SDK: ${DETECT_SDK:-unknown}"
  abort "> Aborting..."
fi

if ! verify_firmware_image "$ACTIVE_GEN" "$MODPATH"; then
  ui_print "! Detected ColorOS/vendor generation ${ACTIVE_GEN} (via ${DETECT_SOURCE}, SDK ${DETECT_SDK:-unknown}),"
  ui_print "! which is not bundled in this package (bundled: ${RETAINED_SUMMARY})."
  ui_print "! Download the matching ColorOS ${ACTIVE_GEN} ZIP, or override via:"
  ui_print "!   /data/adb/fix-signal-oneplus13-aosp.gen"
  abort "> Aborting..."
fi

ui_print "- Device verified: OnePlus 13 CN (prjname 23821)"
if [ "$ACTIVE_MISMATCH" = "1" ]; then
  ui_print "! Notice: detected ColorOS ${DETECT_GEN} (via ${DETECT_SOURCE}, SDK ${DETECT_SDK:-unknown}),"
  ui_print "! proceeding with this package's ColorOS ${IMAGE_GEN} (${IMAGE_FIRMWARE})."
else
  ui_print "- Detected generation: ColorOS ${IMAGE_GEN} (via ${DETECT_SOURCE}, SDK ${DETECT_SDK:-unknown})"
fi
ui_print "- Active PJZ110 image: ${IMAGE_FIRMWARE}"
ui_print "- Bundled package content: ${RETAINED_SUMMARY}"
