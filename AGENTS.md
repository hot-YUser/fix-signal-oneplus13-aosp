# AGENTS.md：fix-signal-oneplus13-aosp 維護契約

本倉庫為 **OnePlus 13 中國版 (`PJZ110`, `prjname=23821`) 通用訊號修復模組**，支援 **AOSP（LineageOS / Evolution X / crDroid 等）** 與 **OxygenOS 15 / 16 / 17**，並內建官方 ColorOS 韌體全自動追蹤、校驗與發版管線。

## 架構與職責邊界

- **執行期腳本（Android POSIX `sh` / `mksh`）**：
  - `firmware.sh`：共用多代偵測（覆寫檔 → `ro.vendor.build.fingerprint` / `ro.odm.build.fingerprint` → OPLUS 版本屬性 → `ro.build.version.sdk - 20`）、單代包解析（`resolve_active_gen`）與映像大小／`SHA-256` 校驗。
  - `customize.sh`：安裝前硬體保護（`ro.boot.prjname == 23821`）、舊模組 `fix-signal-oneplus13` 衝突攔截、內建映像完整性驗證與代數提醒。
  - `post-fs-data.sh`：鎖檔保護、日誌輪替（`.log` → `.log.1`）、動態擷取原分區與符號連結 SELinux context（`/system/bin/stat -c %C` 備援 `ls -dZ`）、以 `/system/bin/losetup -sf` 掛載並以 `chcon -v`／`chcon -hv` 還原標籤。
  - `action.sh`：唯讀狀態診斷，不修改任何分區。
  - `build.sh`：獨立分代 ZIP 打包器（`./build.sh dist` 全代各自打包、`./build.sh dist --gen 16,17` 指定代數），將對應 `updates/<代數>.json` 與名稱寫入各 ZIP 的 `module.prop`。
- **自動化管線**：
  - `.github/scripts/sync_firmware.py`：並查 `roms.danielspringer.at`、OPLUS 中國區官方 OTA v2 API、`stmtc233/oneplus_archive`，以 HTTP 206 Range 自官方 `payload.bin` 萃取 `oplusstanvbk` 並核對 Protobuf 內建 SHA-256 與 4096 對齊；預設僅將有實際異動的代數列入發布目標，並各別維護 `updates/<代數>.json`。
  - `.github/workflows/lint.yml`：`shellcheck -x -s sh`、`python3 -m unittest`、`build.sh` 分代打包冒煙、CRLF 檢查（含 `updates/*.json`）、執行權限（`100755`）檢查。
  - `.github/workflows/sync_and_release.yml`：每 6 小時自動排程（亦支援 `workflow_dispatch` 與 `repository_dispatch: upstream-updated`），同步韌體後**只建置並發布有異動的代數 ZIP**，通過門禁才自動提交、建立 UTC Annotated Tag、更新對應 `updates/<代數>.json` 與 `CHANGELOG.md` 並發布 Release。

## 硬規則

1. 絕不把臨時 CDN 網址、個人裝置序號、IMEI、ICCID 或私人伺服器資訊寫入倉庫、日誌或 Release Notes。
2. 所有 shipped shell／prop／META-INF／`updates/*.json` 文字檔維持嚴格 LF 換行；`build.sh` 與 `.github/scripts/sync_firmware.py` 在 git 中維持 `100755` 權限。
3. 絕不在 `shellcheck` 或 `unittest` 失敗時發布 Release；不自訂模組版本號，每個 ColorOS 代數獨立打包為 `fix-signal-oneplus13-aosp-ColorOS<代數>-<韌體版本>.zip`，Tag 直接列出本次發布代數之韌體版本與 UTC 時間戳（`versionCode` 採單調遞增 UTC 時間碼 `YYMMDDHH*10` 供 Root 管理器偵測更新）。
4. 除非使用者明確要求刷機，不動任何 Android 實機。

## 常見任務路由

### 手動觸發同步或指定代數發版

```bash
# 立即檢查上游並僅發布有新韌體的代數
gh workflow run sync_and_release.yml --repo hot-YUser/fix-signal-oneplus13-aosp

# 腳本修改後重新發布所有代數的獨立 ZIP
gh workflow run sync_and_release.yml --repo hot-YUser/fix-signal-oneplus13-aosp \
  -f target_generations=all -f release_note="說明本次腳本變更"

# 僅重新發布單一或指定代數（例：16 或 16,17）
gh workflow run sync_and_release.yml --repo hot-YUser/fix-signal-oneplus13-aosp \
  -f target_generations=16 -f release_note="僅重編 ColorOS 16"

# 僅演練同步、測試與打包（不提交不發版）
gh workflow run sync_and_release.yml --repo hot-YUser/fix-signal-oneplus13-aosp \
  -f target_generations=all -f dry_run=true
```

### 本機離線驗證

```bash
python3 -m unittest discover -s tests -v
sh ./build.sh dist
sh ./build.sh dist --gen 16
```
