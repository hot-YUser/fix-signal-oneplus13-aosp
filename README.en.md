# fix-signal-oneplus13-aosp

[繁體中文](README.md) | **English**

Universal cellular signal fix module for **OnePlus 13 CN (`PJZ110`, `prjname=23821`)** running **AOSP Custom ROMs (LineageOS / Evolution X / crDroid / etc.)** or **OxygenOS 15 / 16 / 17**. Works with BakaSU, KernelSU, KernelSU-Next, SukiSU-Nova, Magisk, and APatch.

Forked from [K58/fix-signal-oneplus13](https://github.com/K58/fix-signal-oneplus13), adding dynamic SELinux context preservation for AOSP ROMs, accurate vendor-generation detection, and automated multi-source official `PJZ110` ColorOS firmware tracking.

---

## Why Upstream Modules Fail on AOSP ROMs

During `post-fs-data`, the module redirects `/dev/block/bootdevice/by-name/oplusstanvbk_<slot>` to a loop device (`/dev/block/sdf*_mod`) backed by a stock CN `PJZ110` `oplusstanvbk.img` so `/vendor/bin/rmt_storage` loads valid RF calibration NV data.

SELinux labels differ between OxygenOS and AOSP device trees:

| Environment | Native `oplusstanvbk_<slot>` Context | Context Allowed for `vendor_rmt_storage` |
| --- | --- | --- |
| **OxygenOS** | `u:object_r:vendor_custom_ab_block_device:s0` | `vendor_custom_ab_block_device` |
| **AOSP (LineageOS 24 / Evolution X 12 / crDroid)** | `u:object_r:vendor_modem_efs_partition_device:s0` | `vendor_modem_efs_partition_device` only |

Hardcoding `chcon vendor_custom_ab_block_device` causes `rmt_storage` to fail with `EACCES` on AOSP, preventing `/oem/nvbk/static` registration and leaving the device with no cellular signal.

This module captures the live SELinux contexts of both the original block device and symlink before remapping (`/system/bin/stat -c %C` with `/system/bin/ls -dZ` fallback) and restores them via `chcon -v` and `chcon -hv`. One ZIP works on both AOSP and OxygenOS.

---

## Vendor-Aware Multi-Generation Selection

Android 17 (SDK 37) AOSP builds (such as Evolution X 12.5 and LineageOS 24.0) report `ro.build.version.sdk=37` while still shipping OxygenOS 16 vendor blobs and modem firmware (`ro.vendor.build.fingerprint` contains `:16/`). Selecting strictly by SDK would mount a ColorOS 17 image against an OOS 16 modem.

`firmware.sh` re-evaluates on every boot (surviving ROM updates and OTAs) in this priority order:

1. **Manual override** (optional): `${MODDIR}/firmware_gen` or `/data/adb/fix-signal-oneplus13-aosp.gen` (e.g., `16` or `17`).
2. **Vendor / ODM fingerprint**: Parses authentic OnePlus/OPPO generation from `ro.vendor.build.fingerprint` and `ro.odm.build.fingerprint` (immune to PlayIntegrityFix system fingerprint spoofing; ignores synthetic strings like `OnePlus/lineage_dodge`).
3. **Stock OPLUS props**: `ro.oplus.version.my_product` / `ro.rom.version`.
4. **SDK fallback**: `ro.build.version.sdk - 20` (`35→15`, `36→16`, `37→17`).

Every bundled image is verified against both exact byte size and `SHA-256` from `nvbk/<gen>/firmware.prop` before mounting.

---

## Installation & Usage

1. Disable or remove any legacy `fix-signal-oneplus13` module first (the installer also blocks active conflicts to prevent loop-device races).
2. Download the latest `fix-signal-oneplus13-aosp-<bundled-coloros-versions>-<timestamp>.zip` from [Releases](https://github.com/hot-YUser/fix-signal-oneplus13-aosp/releases).
3. Flash via BakaSU / KernelSU / KernelSU-Next / SukiSU-Nova / Magisk / APatch and reboot.
4. Tap the module's **Action** button in your root manager anytime for a safe read-only diagnostic view (detected generation, active image, symlink target, SELinux contexts, `rmt_storage` fd status, and `post-fs-data.log`).
5. Optional manual generation pin:
   ```sh
   echo 16 > /data/adb/fix-signal-oneplus13-aosp.gen
   ```

> **Hardware guard**: Strictly for OnePlus 13 CN (`ro.boot.prjname=23821`). Global `CPH2653` / `CPH2655` hardware is rejected at both install and boot time.

---

## Automated Firmware Tracking & CI

`.github/workflows/sync_and_release.yml` runs every 6 hours (plus `workflow_dispatch` and `repository_dispatch: upstream-updated`):

1. **Multi-source discovery**: Merges official `PJZ110` candidates from `roms.danielspringer.at`, the official OPLUS CN OTA v2 API, and `stmtc233/oneplus_archive` across ColorOS 15, 16, 17, and future major generations.
2. **HTTP Range extraction & cryptographic verification**: Fetches only ~1.1 MB (`oplusstanvbk`) from ~9 GB official OTA packages over HTTP Range and verifies each image against `payload.bin`'s protobuf `new_partition_info.hash` (SHA-256) plus 4096-byte alignment. Ephemeral CDN URLs are never logged or stored.
3. **Pre-release gate**: Enforces `shellcheck -x -s sh`, offline Python unit tests, CRLF checks, and `build.sh` packaging before committing, tagging (UTC annotated tag), updating `update.json` / `CHANGELOG.md`, and publishing a GitHub Release.

---

## License & Credits

- Licensed under **GPL-3.0** ([LICENSE](LICENSE)); proprietary images under `nvbk/` are excluded ([nvbk/README.txt](nvbk/README.txt)).
- Upstream base: [K58/fix-signal-oneplus13](https://github.com/K58/fix-signal-oneplus13) and rapperskull (`post-fs-data.sh`, Apache-2.0).
- Engineering inspiration: [YoungReckless4/fix-signal-oneplus13](https://github.com/YoungReckless4/fix-signal-oneplus13), [stmtc233/fix-signal-oneplus13](https://github.com/stmtc233/fix-signal-oneplus13), [No06/fix-signal-oneplus13](https://github.com/No06/fix-signal-oneplus13).
- OPLUS OTA v2 query protocol derived from [OTA Pulse](https://github.com/RemuruSama/OTA-Pulse) and [luigimak/oem-kernel-build-version](https://github.com/luigimak/oem-kernel-build-version) (Apache-2.0).
