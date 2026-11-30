# ToG_Tracker 專案交接文件 (Session Handoff)

> 本文件遵循 [`交接規範.md`](交接規範.md) 撰寫，供跨環境或新對話快速無縫接手開發。

---

## 1. 目前階段與最新 Git Commit
- **當前進度**：**Stage A ~ Stage D 已全數完成並驗證通過（0 Overflow）**，進入 RTL / 硬體交接與實機驗證階段。
- **最近一次基準 Commit**（推送前）：`c80442f`（本次將推送 Stage D + 本 `HANDOFF.md` 至 `origin/main`）。
- **核心交付檔案**：
  - [`fixed_point_core.py`](fixed_point_core.py)：Bit-True 純整數追蹤黃金模型（Stage B/C/D 核心引擎：`FixedPointTracker`）
  - [`tracker_core.py`](tracker_core.py)：Float32 Golden Reference 對照模型（`NormalModeTracker`）
  - [`run_normal_mode.py`](run_normal_mode.py)：獨立 CLI 執行器（支援 `--numeric-mode {float,fixed}`、`--ae-scalar`、`--csbc-online`、`--csbc-seed`、`--surface-mode {manual,auto}`）
  - 基準驗證腳本與報告：[`run_stage_b_benchmark.py`](run_stage_b_benchmark.py)、[`run_stage_c_benchmark.py`](run_stage_c_benchmark.py)、[`run_stage_d_benchmark.py`](run_stage_d_benchmark.py) 及 `reports/stage_{b,c,d}_latest/`
  - RTL 硬體規格書：[`reports/stage_d_latest/rtl_handoff_spec.json`](reports/stage_d_latest/rtl_handoff_spec.json)

---

## 2. 已定案的架構與關鍵參數（不可隨意更動）
1. **高精準 Ground Truth (GTH) 建立規範**：每組測試資料集皆先以較強核心建立並存於資料集目錄 `GTH/`（`P3950` / 幾何閉環對齊），全域軌跡誤差 `Global_RMSE` 統一以此比對。
2. **雙路徑共用單級濾波器（僅 2 條 Line Buffer = 72 B，0 硬件乘法器）**：
   - **玻璃路徑**：CSD `bandpass3x7` 扁長方形零均值核（輸出 `8b>>5` 對稱四捨五入 `S8`；Ref SRAM = `34×30 = 1,020 B`）。
   - **桌面 / 重複條紋路徑**：OptNavi `4-Corner 3×3`（輸出 `4b>>2` `S4`，0 B FPN SRAM）。
3. **無圖片 FPN 儲存 + AE 純量連動**：
   - 採 **CSBC（互相關域靜態對稱偏置表）**：僅 41 個對稱純量（`41 × S24 = 123 B`），取代整張 Frame FPN SRAM（`1,296 B`）。
   - **Stage C AE 純量調制 (`ae_scalar='raw_sum'`)**：複用 `AE_SUM >> 4` 以單次純量乘移 `rr*rc >> 8` 即時縮放 `B_S` 與滑行/KF 門檻；**嚴禁使用逐像素 Gain 乘法**。
   - **Stage C 線上因果 CSBC FSM**：`adapt` 模式強制累積位移 `>= 24.0 px`（非滑行）+ 峰形/對稱檢查 + Huber 限幅 `>>6` 更新；`cold` 零種子盲冷啟動適用滑速 `>= 0.02 ips`，`0.005 ips` 極慢速由 82B NVM 出廠種子 + `adapt` 覆蓋。
4. **搜尋、次像素與預測器（Stage A/B 黃金規格）**：
   - 搜尋半徑固定 `r=1`（3×3 = 9 點），`max_phys_v=4.0` 與 `max_accel=4.0`（解耦搜尋半徑與 1+ ips 高速追蹤）。
   - **2D 橢圓拋物面解析解** + `OptNavi xDivision2`（3 cycles 雙比較器位元除法，輸出 `Q.5 = 1/32 px`，0 通用除法器）；相關面積歸一化採用 `INV_Q16` 72B ROM（0 除法器）。
   - 速度預測採 `shift_iir`（正常 `>>2`、突波鉗位 `>>4`，內部狀態 `Q.8`）與平方距離 Keyframe 更新（0 開根號）。
5. **Stage D 自動切換狀態機（0 額外 SRAM / 0 額外 LineBuf）**：
   - `Glass -> Desk`：`cur_raw_var_q8 > 350,000` **且** 四象限最小活躍像素數 `min_quad_act(|feat|>=16) >= 140` 連續 `24` 幀。
   - `Desk -> Glass`：`4-bit Corner` 總能量 `< 6,000` 連續 `24` 幀。
6. **硬體位寬上限與總記憶體**：濾波累加器 **S20**（實測峰值 `19,142`）、相關累加器 **S26**（實測峰值 `16,451,580`）、中間乘積 **S40**；總儲存僅 **1,287 B**（不含線上 Anchor SRAM）或 **2,307 B**（含 `1,020 B` Anchor SRAM）。

---

## 3. 最新基準測試關鍵數據（全程 `Overflow = 0`）
- **Stage B（8b `bp3x7+CSBC`, Fixed vs Float32 Golden）**：
  - `0.1in_Glass_0.005ips`: Fixed `Glb=14.44` (Float `10.03`) | `0.2in_Glass_0.02ips`: Fixed `17.13` (Float `16.72`)
  - `0.2in_MousePad_0.02 (4b Corner)`: Fixed `Glb=19.56 / E=0.41` (Float `22.11 / E=1.60`)
  - `0.5in_Dirty_0.1ips`: Fixed `13.59` (Float `13.42`) | `0.5in_Clean_1.0ips`: Fixed `26.14` (Float `26.08`)
- **Stage C（`+AE Scalar` 與 `+Online Adapt`，見 [`reports/stage_c_latest/stage_c_report.md`](reports/stage_c_latest/stage_c_report.md)）**：
  - `0.5in_Clean_1.0ips`（無干擾）：`Glb` 由 `26.14 -> 18.99 (C-1) / 19.92 (C-2)`，`E_close` 由 `39.18 -> 6.40 px`。
  - `Clean_1.0ips` 合成曝光突變壓力：`AE Step ±25%` 由 `394.29 -> 36.01 px` (**-90.9%**)、`AE Sine ±20%` 由 `149.92 -> 30.04 px` (**-80.0%**)。
  - 跨表面出廠種子（`Clean_0.1ips` 種子測 `Dirty_0.1ips`）：`Glb=12.39, E=0.79, cos=0.9819`。
  - 靜止 `300` 幀（`±1 LSB` 讀出雜訊）：`adapt` 與 `cold` 皆 **`upd=0`**（0% 靜止誤學習）。
- **Stage D（多材質自動切換，見 [`reports/stage_d_latest/stage_d_report.md`](reports/stage_d_latest/stage_d_report.md)）**：
  - **6 大測試集純盲測（`Start=Glass` & `Start=Desk`）**：5 組玻璃（含 `Dirty_0.1ips`）從 Glass 起跑 **`sw=0`**（`Dirty Glb=13.22`）、從 Desk 起跑皆於 25 幀內 **`sw=1`** 鎖定玻璃；`MousePad-1` 從 Glass 起跑 **`sw=1`** 切入 `desk`（`Glb=22.03`），全程 **0 震盪**。
  - **1D 重複條紋壓力測試**：強制 `8b 3×7` 誤差 `GTH_RMSE=110.87 px` (`Sat=74.36%`)；Stage D Auto 第 24 幀切入 `4b Corner3x3` 後降至 **`3.48 px`** (**-96.9%**)。
  - **即時串接切換（`Glass 800f → MousePad 800f → Glass 800f`）**：精準執行 **`switches=2`**（F1046 進墊、F1623 回玻璃），無跳座標且 `Ovf=0`。

---

## 4. 未解決問題與踩坑紀錄（避免重蹈覆轍）
1. **早期軌跡拼接「合成大底圖 / GTH 錯路」**：
   - 直接做雙線性 Stitching 拼大底圖或只靠閉環終點誤差 (`E_close`) 評估會掩蓋圓形畸變，且早期未固定物理切線方向前真值參考容易飄移；須統一以各資料集標準 `GTH`（搭配 Procrustes 對齊 `Global_RMSE` + `Radial_RMSE`）作為評分基準。
2. **大尺寸與串聯濾波器錯路**：
   - `9×9`（錯誤認知）、`7×7` 需 6~7 條 Line Buffer、或「帶通後再串聯 Saddle + Corner」會雙倍浪費 Line Buffer；已定案改用單級對稱 `3×7`（僅 2 條 Line Buffer）。
3. **Kalman Filter 與 Skating 錯路**：
   - 在 `ToG` 間歇性 TL 滑行特徵下，Kalman 增益與 Skating 多幀跳搜容易在離開 TL 區時發散（已於 Step 4 淘汰）；改用 `shift_iir`（`>>2 / >>4`）+ `max_accel=4.0`（注意 `max_accel=1.5` 會誤傷 TL 恢復後的合法追趕跳變！）。
4. **定點位寬 `4b/6b` CSBC 坑**：
   - `4b>>7` 與 `6b>>5` 用於玻璃會造成 `2.3%~17.5%` 特徵飽和削波，徹底破壞 CSBC 減法的線性假設（`Clean_1.0ips Glb` 惡化至 `181~325 px`）；玻璃必須用 **`8b>>5`**。
5. **線上學習與切換地雷**：
   - 切忌對 `COLD_WARMUP` 結束瞬間強制清零速度 `vx_q8=0`（高速 `1.0 ips` 會立刻漏出 `r=1` 捕捉窗），且單靠 `Frame 差 >= 15` 在超慢速 `0.005 ips` 會誤把微塵未移離的残影學進 `B_S`。
   - Stage D 切換若只用 `VarQ8 > 240k OR Sat >= 12`，`Dirty_0.1ips` 單塊大片髒污會反覆誤切成 `desk`（`sw=12`）；必須搭配**四象限均勻密度 (`min_quad_act >= 140`) + `VarQ8 > 350k` + 24 幀防抖**。
6. **待掛載項目（尚未整合至 Python 核心輸出端）**：
   - `OptNavi.cpp` 中的 **Stationary Jitter Suppression**（靜止鎖死狀態機）與 **Output Hysteresis**（輸出換向遲滯濾波）目前已完成原始碼比對分析，但尚未加入 `FixedPointTracker` 最終上報輸出層。

---

## 5. 下一步行動清單（Next Steps）
1. **評估並選擇性掛載 `OptNavi` 輸出微調模組**：檢視是否需要在 [`fixed_point_core.py`](fixed_point_core.py) 的最終 `(est_dx, est_dy)` 上報前加入 `Stationary Jitter Suppression`（僅濾除真靜止微小抖動）或維持現有純累積精度評估。
2. **RTL / ASIC Verilog 實作對接**：依 [`reports/stage_d_latest/rtl_handoff_spec.json`](reports/stage_d_latest/rtl_handoff_spec.json) 撰寫 RTL 模組並以 `run_normal_mode.py --numeric-mode fixed` 匯出之逐幀位元向量做 RTL testbench bit-true 比對。
3. **實機感測器序列驗證**：於更多材質（磨砂鋁、深色木紋、玻璃貼膜）實拍 `.raw` 序列上執行 `run_normal_mode.py --surface-mode auto --ae-scalar raw_sum`，驗證四象限切換門檻泛化性。
