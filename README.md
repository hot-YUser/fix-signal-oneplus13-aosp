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

## 獨立分代封裝與選包方式

每個 ColorOS 代數各自打包為獨立 ZIP（僅內含對應單一代數 `oplusstanvbk.img`，單檔約 800 KB）並綁定專屬更新來源 `updates/<代數>.json`，Root 管理器只會追蹤你所選代數的後續更新，不會把 ColorOS 17 推送給仍停留在 OOS 16 Vendor 的裝置：

| 裝置系統／底層環境 | 請下載的 ZIP |
| --- | --- |
| **OxygenOS 15** 或底層為 OOS 15 Vendor 的 AOSP ROM | `fix-signal-oneplus13-aosp-ColorOS15-<韌體版本>.zip` |
| **OxygenOS 16**、**Evolution X 12.5**、**LineageOS 24.0**（系統為 Android 17／SDK 37，底層仍為 OOS 16 Vendor） | `fix-signal-oneplus13-aosp-ColorOS16-<韌體版本>.zip` |
| **OxygenOS 17** 或已升級 OOS 17 Vendor 的 AOSP ROM | `fix-signal-oneplus13-aosp-ColorOS17-<韌體版本>.zip` |

> 若不確定裝置實際底層代數，安裝時 `customize.sh` 會自動讀取 `ro.vendor.build.fingerprint`／`ro.odm.build.fingerprint`（不受 PlayIntegrityFix 系統指紋偽裝影響）核對並提示你；若兩者不符僅會印出提醒並依你所選的 ZIP 掛載，避免誤擋手動選包。

掛載前一律核對 `nvbk/<代數>/firmware.prop` 記載的檔案大小與 `SHA-256`，不符即中止且保留原分區不變。

---

## 安裝與使用

1. 若已安裝舊版 `fix-signal-oneplus13`，請先於 Root 管理器內停用或移除（安裝腳本亦會自動攔截衝突避免兩套模組競搶 loop 裝置）。
2. 前往 [Releases](https://github.com/hot-YUser/fix-signal-oneplus13-aosp/releases) 依上表下載對應代數的 `fix-signal-oneplus13-aosp-ColorOS<代數>-<韌體版本>.zip`。
3. 透過 BakaSU / KernelSU / KernelSU-Next / SukiSU-Nova / Magisk / APatch 刷入並重新開機。
4. 在 Root 管理器點選模組的 **Action（執行）** 按鈕，可隨時唯讀檢視偵測到的代數、掛載目標、SELinux 標籤、`rmt_storage` 開檔狀態與 `post-fs-data.log`。
5. 若之後升級了底層 Vendor（例如從 OOS 16 Vendor 升上 OOS 17 Vendor），直接從 Releases 下載新的代數 ZIP 覆蓋刷入即可（同模組 `id`，免手動移除舊版）。

> **硬體限制**：僅供 OnePlus 13 中國版（`ro.boot.prjname=23821`）使用，海外原廠 `CPH2653` / `CPH2655` 機種安裝與開機階段皆會自動中止。

---

## 全自動增量追蹤與發版流程

`.github/workflows/sync_and_release.yml` 採事件驅動（`repository_dispatch: upstream-updated` 與手動 `workflow_dispatch`），不設空轉定時排程，僅在偵測到上游新韌體或手動指定重發時才執行建置：

1. **三源並查**：依序查詢 `roms.danielspringer.at` OTA 目錄 API、官方 OPLUS 中國區 OTA v2 伺服器（`PJZ110`）、以及備援 GitHub 韌體倉（`stmtc233/oneplus_archive`），自動涵蓋 ColorOS 15、16、17 及未來新代數。
2. **HTTP Range 精準萃取與雜湊驗證**：直接透過 HTTP 206 Range 自官方 ~9 GB 全量包讀取約 1.1 MB 的 `oplusstanvbk` 分區資料，並以 `payload.bin` 內建的 Protobuf `new_partition_info.hash`（SHA-256）與 4096 位元組對齊強制校驗；臨時 CDN 網址不寫入日誌或倉庫。
3. **只重編與發布有異動的代數**：若只有單一代數（例如 ColorOS 17）出現上游新韌體，GitHub Actions 只會建置並發布該代數的獨立 ZIP（標籤格式 `ColorOS17-<韌體版本>-<UTC時間>`），並只更新對應的 `updates/17.json`，未變動代數的更新來源維持不動。
4. **發版前門禁**：任何新韌體提交前必經 `shellcheck -x -s sh`、全量離線 Python 單元測試（含 AOSP / OxygenOS 動態 SELinux 與單代 ZIP 模擬）、CRLF 檢查與 `build.sh` 打包驗證，通過後才推送提交、建立帶 UTC 時間戳的 Annotated Tag、更新 `updates/<代數>.json` 與 `CHANGELOG.md` 並發布 GitHub Release。

---

## 目錄結構

```text
.github/
├── scripts/sync_firmware.py           # 多源 PJZ110 追蹤器與 HTTP Range payload.bin 萃取校驗工具
└── workflows/
    ├── lint.yml                       # ShellCheck、單元測試、CRLF 與執行權限門禁
    └── sync_and_release.yml           # 事件驅動增量同步官方韌體、驗證、分代打包與發版
nvbk/
├── 15/                                # ColorOS 15 最新 PJZ110 oplusstanvbk.img + firmware.prop
├── 16/                                # ColorOS 16 最新 PJZ110 oplusstanvbk.img + firmware.prop
└── 17/                                # ColorOS 17 最新 PJZ110 oplusstanvbk.img + firmware.prop
updates/
├── 15.json                            # ColorOS 15 獨立 OTA 更新來源
├── 16.json                            # ColorOS 16 獨立 OTA 更新來源
└── 17.json                            # ColorOS 17 獨立 OTA 更新來源
firmware.sh                            # 共用代數偵測、單代解析與大小/SHA-256 驗證函式
customize.sh                           # 裝置檢查（23821）、舊模組衝突攔截與映像驗證
post-fs-data.sh                        # 鎖檔防重入、日誌輪替、動態 SELinux 繼承與 loop 掛載
action.sh                              # 唯讀狀態診斷檢視器
build.sh                               # 本機與 CI 共用之分代獨立 ZIP 打包腳本（支援 --gen）
tests/                                 # Shell 與 Python 離線單元測試套件
```

---

## 授權與致謝

- 倉庫整體採 **GPL-3.0** 授權（見 [LICENSE](LICENSE)）；`nvbk/` 內官方專有映像不屬 GPLv3 範圍（見 [nvbk/README.txt](nvbk/README.txt)）。
- 原始模組與思路：[K58/fix-signal-oneplus13](https://github.com/K58/fix-signal-oneplus13)、rapperskull（`post-fs-data.sh` Apache-2.0 掛載機制）。
- 參考實作：[YoungReckless4/fix-signal-oneplus13](https://github.com/YoungReckless4/fix-signal-oneplus13)、[stmtc233/fix-signal-oneplus13](https://github.com/stmtc233/fix-signal-oneplus13)、[No06/fix-signal-oneplus13](https://github.com/No06/fix-signal-oneplus13)。
- OPLUS OTA v2 查詢協定參考 [OTA Pulse](https://github.com/RemuruSama/OTA-Pulse) 與 [luigimak/oem-kernel-build-version](https://github.com/luigimak/oem-kernel-build-version)（Apache-2.0）。
