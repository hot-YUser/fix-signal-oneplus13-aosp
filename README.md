# fix-signal-oneplus13-aosp

**繁體中文** | [English](README.en.md)

針對 **OnePlus 13 中國版 (`PJZ110`, `prjname=23821`)** 在 **AOSP 第三方 ROM（LineageOS / Evolution X / crDroid 等）** 與 **OxygenOS 15 / 16 / 17** 上的訊號修復模組（支援 BakaSU / KernelSU / KernelSU-Next / SukiSU-Nova / Magisk / APatch）。

本倉庫 Fork 自 [K58/fix-signal-oneplus13](https://github.com/K58/fix-signal-oneplus13)，整合多代官方 `PJZ110` 韌體自動追蹤與 AOSP 相容修正：開機時動態繼承原生分區 SELinux context，並依底層 Vendor 指紋自動選取對應代數的 `oplusstanvbk.img`。

---

## 為何原版模組在 AOSP ROM 失效

在 Android `post-fs-data` 階段，模組會把 `oplusstanvbk_<slot>` 符號連結改指向內含中國版 `PJZ110` 靜態 NV 備份的 loop 裝置（`/dev/block/sdf*_mod`），讓基帶服務 `/vendor/bin/rmt_storage` 讀到正確的射頻校準資料。

兩類系統對該分區的 SELinux 標籤規則不同：

| 系統環境 | `oplusstanvbk_<slot>` 原生 SELinux 標籤 | `vendor_rmt_storage` 授權對象 |
| --- | --- | --- |
| **OxygenOS** | `u:object_r:vendor_custom_ab_block_device:s0` | `vendor_custom_ab_block_device` |
| **AOSP（LineageOS 24 / Evolution X 12 / crDroid 等）** | `u:object_r:vendor_modem_efs_partition_device:s0` | 僅授權 `vendor_modem_efs_partition_device` |

原版腳本寫死 `chcon vendor_custom_ab_block_device`，導致 AOSP 上的 `rmt_storage` 觸發 `EACCES` 拒絕存取、無法建立 `/oem/nvbk/static`，手機無訊號。

本模組改以 `/system/bin/stat -c %C`（備援 `/system/bin/ls -dZ`）於改寫前讀取原分區與符號連結的真實標籤，再以 `chcon -v` 與 `chcon -hv` 還原至新 loop 裝置與符號連結，單一模組即可同時通吃 AOSP 與 OxygenOS。

---

## 多代 Vendor 精準判別機制

目前 Android 17（SDK 37）AOSP ROM（例如 Evolution X 12.5、LineageOS 24.0）雖然系統與 vendor 屬性皆回報 `SDK=37`，底層實際封裝的仍為 OxygenOS 16 韌體與基帶（`ro.vendor.build.fingerprint` 含 `:16/`）。若僅看 `ro.build.version.sdk` 會誤掛 ColorOS 17 映像。

`firmware.sh` 每次開機皆重新依序判別，跨 ROM 或 OTA 升級後自動切換對應映像：

1. **手動釘選覆寫**（選填）：若存在 `${MODDIR}/firmware_gen` 或 `/data/adb/fix-signal-oneplus13-aosp.gen`，直接採用檔內數字（例：`16` 或 `17`）。
2. **底層 Vendor / ODM 指紋**：解析 `ro.vendor.build.fingerprint` 與 `ro.odm.build.fingerprint` 中的官方 OnePlus / OPPO 代數（不受 PlayIntegrityFix 系統指紋偽裝影響，並忽略 `OnePlus/lineage_dodge` 等合成字串）。
3. **原廠系統屬性**：讀取 `ro.oplus.version.my_product` 或 `ro.rom.version`。
4. **SDK 備援換算**：`ro.build.version.sdk - 20`（`35→15`、`36→16`、`37→17`）。

掛載前一律核對 `nvbk/<代數>/firmware.prop` 記載的檔案大小與 `SHA-256`，不符即中止且保留原分區不變。

---

## 安裝與使用

1. 若已安裝舊版 `fix-signal-oneplus13`，請先於 Root 管理器內停用或移除（安裝腳本亦會自動攔截衝突避免兩套模組競搶 loop 裝置）。
2. 前往 [Releases](https://github.com/hot-YUser/fix-signal-oneplus13-aosp/releases) 下載最新 `fix-signal-oneplus13-aosp-<內建ColorOS版本>-<日期時間>.zip`。
3. 透過 BakaSU / KernelSU / KernelSU-Next / SukiSU-Nova / Magisk / APatch 刷入並重新開機。
4. 在 Root 管理器點選模組的 **Action（執行）** 按鈕，可隨時唯讀檢視偵測到的代數、掛載目標、SELinux 標籤、`rmt_storage` 開檔狀態與 `post-fs-data.log`。
5. 若需手動指定代數（例如刷入未標註 OnePlus Vendor 指紋的非官方測試 ROM）：
   ```sh
   echo 16 > /data/adb/fix-signal-oneplus13-aosp.gen
   ```

> **硬體限制**：僅供 OnePlus 13 中國版（`ro.boot.prjname=23821`）使用，海外原廠 `CPH2653` / `CPH2655` 機種安裝與開機階段皆會自動中止。

---

## 全自動上游追蹤與發版流程

`.github/workflows/sync_and_release.yml` 每 6 小時自動巡檢（亦支援手動 `workflow_dispatch` 與外部 `repository_dispatch` 事件 `upstream-updated`）：

1. **三源並查**：依序查詢 `roms.danielspringer.at` OTA 目錄 API、官方 OPLUS 中國區 OTA v2 伺服器（`PJZ110`）、以及備援 GitHub 韌體倉（`stmtc233/oneplus_archive`），自動涵蓋 ColorOS 15、16、17 及未來新代數。
2. **HTTP Range 精準萃取與雜湊驗證**：直接透過 HTTP 206 Range 自官方 ~9 GB 全量包讀取約 1.1 MB 的 `oplusstanvbk` 分區資料，並以 `payload.bin` 內建的 Protobuf `new_partition_info.hash`（SHA-256）與 4096 位元組對齊強制校驗；臨時 CDN 網址不寫入日誌或倉庫。
3. **發版前門禁**：任何新韌體提交前必經 `shellcheck -x -s sh`、全量離線 Python 單元測試（含 AOSP / OxygenOS 動態 SELinux 模擬）、CRLF 檢查與 `build.sh` 打包驗證，通過後才推送提交、建立帶 UTC 時間戳的 Annotated Tag、更新 `update.json` 與 `CHANGELOG.md` 並發布 GitHub Release。

---

## 目錄結構

```text
.github/
├── scripts/sync_firmware.py           # 多源 PJZ110 追蹤器與 HTTP Range payload.bin 萃取校驗工具
└── workflows/
    ├── lint.yml                       # ShellCheck、單元測試、CRLF 與執行權限門禁
    └── sync_and_release.yml           # 定時自動同步官方韌體、驗證、打包與發版
nvbk/
├── 15/                                # ColorOS 15 最新 PJZ110 oplusstanvbk.img + firmware.prop
├── 16/                                # ColorOS 16 最新 PJZ110 oplusstanvbk.img + firmware.prop
└── 17/                                # ColorOS 17 最新 PJZ110 oplusstanvbk.img + firmware.prop
firmware.sh                            # 共用多代偵測與大小/SHA-256 驗證函式
customize.sh                           # 裝置檢查（23821）、舊模組衝突攔截與全代數驗證
post-fs-data.sh                        # 鎖檔防重入、日誌輪替、動態 SELinux 繼承與 loop 掛載
action.sh                              # 唯讀狀態診斷檢視器
build.sh                               # 本機與 CI 共用之可重現 ZIP 打包腳本
tests/                                 # Shell 與 Python 離線單元測試套件
```

---

## 授權與致謝

- 倉庫整體採 **GPL-3.0** 授權（見 [LICENSE](LICENSE)）；`nvbk/` 內官方專有映像不屬 GPLv3 範圍（見 [nvbk/README.txt](nvbk/README.txt)）。
- 原始模組與思路：[K58/fix-signal-oneplus13](https://github.com/K58/fix-signal-oneplus13)、rapperskull（`post-fs-data.sh` Apache-2.0 掛載機制）。
- 參考實作：[YoungReckless4/fix-signal-oneplus13](https://github.com/YoungReckless4/fix-signal-oneplus13)、[stmtc233/fix-signal-oneplus13](https://github.com/stmtc233/fix-signal-oneplus13)、[No06/fix-signal-oneplus13](https://github.com/No06/fix-signal-oneplus13)。
- OPLUS OTA v2 查詢協定參考 [OTA Pulse](https://github.com/RemuruSama/OTA-Pulse) 與 [luigimak/oem-kernel-build-version](https://github.com/luigimak/oem-kernel-build-version)（Apache-2.0）。
