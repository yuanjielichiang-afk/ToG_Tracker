# Release v1 報告：CLI ↔ `.cfg` ↔ C99 單一權威名稱對齊與防呆檢核

> **版本定位**：`v1`（可透過對應 Git Commit 隨時回溯）  
> **驗證結果**：`test_cli_cfg_alignment.py` 全數 PASS + `build_tog_dll.bat` 11,000 幀 Python ↔ C99 Bit-True **`0` 差異**、**`Overflow = 0`**。

---

## 1. 白話物理與工程動機（為何做這版）
過去系統存在三個容易引發實驗假性一致或上機參數遺失的工程風險：
1. **CLI 旗標與 `.cfg` 鍵名對不上**：`cfg/tog_tracker.cfg` 使用 `PascalCase`（如 `SubpixelMode`、`OnlineCsbcMode`），但 [run_normal_mode.py](file:///c:/PROJECT/ToG_Tracker/run_normal_mode.py) 過去卻只認 `--fixed-subpixel`、`--csbc-online` 等舊別名，且超過 10 個 `.cfg` 鍵（如 `KeyframeDist`、`CsbcWarmupMin`、`DeskEnterVarQ8` 等）無法從命令列覆寫。
2. **依檔名偷改濾波器的地雷**：`run_normal_mode.py` 原本只要偵測路徑字串含有 `mousepad`，就會強行覆寫為 `corner3x3` 與 `fpn_mode=none`，導致明確指定 `--filter-type box2_saddle3` 進行消融時可能被靜默篡改。
3. **Python 與 C99 雙端欄位缺口與拼字靜默失效**：`FixedPointTracker` 缺少 `RawShrinkBit` 與 `MaxCoastFrames`；C99 `TogConfig` 缺少 `SubpelClamp63`、`SubpelDenDampQ12`、`RecenterHillClimb`；且 `load_tracker_cfg()` 遇到拼錯字的 Key 會靜默忽略。

---

## 2. 本版核心改動與硬體代價評估
- **演算法邏輯與硬體代價**：本版為純控制／設定介面與防呆強化，**不增加任何 Line Buffer、乘法器、除法器或 SRAM**（新增之 `RawShrinkBit` 為純右移連線、`MaxCoastFrames` 為 1 個現有計數器比較閘 `< 15 gates`）。
- **關鍵對齊清單**：
  - [fixed_point_core.py](file:///c:/PROJECT/ToG_Tracker/fixed_point_core.py)：建立 `CANONICAL_CFG_KEYS`（41 鍵）與 `DLL_ONLY_CFG_KEYS`（14 鍵），`load_tracker_cfg(..., warn_unknown=True)` 於發現拼字錯誤時以 `difflib` 給出最接近建議；`FixedPointTracker` 補齊 `raw_shrink_bit` 與 `max_coast_frames`。
  - [run_normal_mode.py](file:///c:/PROJECT/ToG_Tracker/run_normal_mode.py)：全部 41 個標準 `.cfg` 鍵皆提供 1:1 `--kebab-case` CLI 旗標，舊別名（`--filter`, `--fixed-subpixel`, `--roi`, `-r` 等）全部指向同一 `dest` 保持 100% 向後相容；新增 `--dump-effective-cfg`；顯式指定 `--filter-type` / `FilterType` 時禁止 `is_mousepad` 靜默覆寫。
  - C99 同步：[tog_config.h](file:///c:/PROJECT/ToG_Tracker/c_core/include/tog_config.h)、[tog_config.c](file:///c:/PROJECT/ToG_Tracker/c_core/src/tog_config.c)、[tog_tracker.h](file:///c:/PROJECT/ToG_Tracker/c_core/include/tog_tracker.h)、[tog_subpel.c](file:///c:/PROJECT/ToG_Tracker/c_core/src/tog_subpel.c)、[tog_tracker.c](file:///c:/PROJECT/ToG_Tracker/c_core/src/tog_tracker.c) 補齊 `SubpelClamp63`、`SubpelDenDampQ12` 與 `RecenterHillClimb`。

---

## 3. 驗證數據表

| 驗證項目 | 測試範圍 | 結果 | Mismatch | Overflow | 備註 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| [test_cli_cfg_alignment.py](file:///c:/PROJECT/ToG_Tracker/test_cli_cfg_alignment.py) | 41 CLI/cfg 1:1 對齊、拼字警告、mousepad 防覆寫、`raw_shrink_bit` | **PASS** | 0 | 0 | 全自動化檢核 |
| `verify_bittrue.py` (6 大場景) | 11,000 幀 Python vs C99 逐幀對拍 | **PASS** | **0** | **0** | `avg = 9.68~13.57 µs/f`, `MaxEvals <= 14` |
| `verify_standalone_dll.py` | 69 KB 獨立版 `libnavi.dll` AE/Lift/Sleep/CPI 熱切換 | **PASS** | 0 | **0** | `expo 48->50`, `gain 0->4` |
| `test_landing_skating.py` | 飛燕高速落地捕獲 5 場景 × 4 模式 | **PASS** | 0 | **0** | Plan 1/2 2 幀精準鎖定 |

- **欄位圖例與判斷方向**：
  - `Mismatch`：Python 與 C99 逐幀 Q.8 位移／分數／狀態之差異筆數（**必須為 `0`**）。
  - `Overflow`：定點累加器與位寬規格溢位次數（**必須為 `0`**）。

---

## 4. 誠實揭露限制
- `--predictor` / `PredictorMode` 在 `--numeric-mode fixed` 下固定採硬體規格 `shift_iir`（`shift_fir4` / `legacy_iir` 僅作用於 `float` 參考模型），已於 `--help` 與報告標頭中明確標示。
- 14 個 DLL 專屬鍵（如 `CpiScalingMode`、`LandingPredMode`）目前定義於 [cfg/tog_tracker.cfg](file:///c:/PROJECT/ToG_Tracker/cfg/tog_tracker.cfg) 與 C99 `TogConfig`，待 `v5` 將補齊 Python 端 Skating 模擬對拍。
