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

## 2. 未來平滑切換至方案 B（100% 獨立零依賴 `libnavi.dll`）
當您希望徹底脫離 `C:\git` 與 64 MB OpenCV DLL 時，只需在 `c_core/standalone_dll/` 依序補齊 3 個小模組，**核心演算法與 `tog_cpi.c` 零行修改**：
1. `tog_ae.c`（~200 行）：接收 `optmouse_set_aeag_callback` 控制硬體曝光／增益。
2. `tog_lift.c`（~250 行）：依畫面均亮與特徵能量實作抬鼠防呆。
3. `tog_opm_exports.c`（~400 行）：依 `OpmIf.h` 匯出 37 個 `extern "C"` ABI 函式。
