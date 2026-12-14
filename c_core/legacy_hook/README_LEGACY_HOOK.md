# ToG_Tracker `libnavi.dll` 雙階段整合說明（方案 A → 方案 B）

本專案所有演算法核心、獨立 `cpi_scaling`、防抖／遲滯與設定檔解析皆 100% 維護於本倉庫之 [`c_core/`](../)（標準 C99、零 OpenCV、零動態記憶體配置），受 GitHub 完整版控。

## 1. 目前方案 A（快速上機滑測：借殼 `C:\git`）
- **`C:\git` 安全分枝策略**：
  - 舊工作區原狀已完整保存於本機分支 `backup/momentum-before-tog`（絕不推送至公開遠端）。
  - 實驗掛接位於本機分支 `feat/tog-hook`，僅改動 5 個檔案、總計不到 90 行純轉發膠水（0 行演算法）：
    1. `modules/navi/CMakeLists.txt`：以 `add_subdirectory(${TOG_CORE_DIR})` 靜態連結 `tog_core`。
    2. `modules/navi/src/OpmCfg.h` / `OpmCfg.cpp` / `OpmCfgTable.cpp`：註冊 `TogConfigFile` 欄位（支援相對 `-c` 目錄自動解析）。
    3. `modules/navi/src/OpmSys.h` / `OpmSys.cpp`：當 `OptmouseMode == OPM_MODE_TOG` 時，將影像、ROI、CPI 與超暗抬鼠事件轉發至 `tog_bridge_*()`。
- **一鍵重新編譯**：
  - 修改完 `c_core/src/tog_cpi.c` 或任何 ToG 核心後，直接執行專案根目錄的 [`build_tog_dll.bat`](../../build_tog_dll.bat) 即可一鍵產出最新 x64 Release `libnavi.dll`（並自動複製到 `dist_dll\` 方便交付給 Mouse App）與執行 Python vs C99 Bit-True 自檢！

## 2. 方案 B 已完工（100% 獨立零依賴 `libnavi.dll`，約 69 KB）
已於 [`c_core/standalone_dll/`](../standalone_dll/) 完整實作並驗證零 OpenCV 單檔獨立 `libnavi.dll`（與原版 37 個純 C 匯出符號 100% 一致，且無須任何 `C:\git` 檔案即可編譯）：
1. `tog_ae.c`：自研硬體 AE/AG 閉迴路控制器（曝光優先變亮、增益優先變暗、遲滯防抖）。
2. `tog_lift.c`：自研超暗與光學遠近區抬鼠保護（抬起即鎖定輸出並凍結 CSBC 防止汙染 `B_S`）。
3. `tog_opm_exports.c`：完整 37 個 `extern "C"` ABI 匯出，支援單檔／分檔 cfg 與選配 `TogDiagLog` 實機診斷探針。
- 直接執行 [`build_tog_dll.bat`](../../build_tog_dll.bat) 即可產出 `dist_dll\plan_b_standalone\libnavi.dll`（即使電腦沒有 `C:\git` 亦可獨立編譯）。
