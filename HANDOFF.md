# ToG_Tracker 專案交接文件 (Session Handoff)

> 本文件遵循 [`交接規範.md`](交接規範.md) 撰寫，供跨環境或新對話快速無縫接手開發。

---

## 1. 目前階段與最新 Git Commit
- **當前進度**：**Stage A ~ Stage D + Leo Sensor 跨感測器驗證 + Stage E (`OptNavi` 輸出微抖與遲滯後處理) + 參數集中化 (`cfg/tog_tracker.cfg`) 已全數完成並驗證通過（全程 `0 Overflow`）**。
- **基準 Commit**：基於 `c7b7671`（本次即將提交 Leo `40×40` ROI、`cfg/tog_tracker.cfg`、`OutputPostProcessor` 與本 `HANDOFF.md` 至 `origin/main`）。
- **核心交付檔案**：
  - [`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg)：仿 `optmouse.cfg` 風格之唯一參數權威設定檔（Sensor ROI、Filter/Feature、Search/Predictor、Stage C AE/CSBC、Stage D Auto Switch、Output Post-Processing）。
  - [`fixed_point_core.py`](fixed_point_core.py)：Bit-True 純整數追蹤黃金模型（含 `load_tracker_cfg`、`FixedPointTracker`、`OutputPostProcessor` 與 `CSBC`）。
  - [`tracker_core.py`](tracker_core.py)：Float32 Golden Reference 對照模型（`NormalModeTracker`）。
  - [`run_normal_mode.py`](run_normal_mode.py)：獨立 CLI 執行器（支援 `--cfg`、`--roi`（FAMS/Leo `64×64` 自動套用 `12,12,40,40`）、`--numeric-mode {float,fixed}`、`--ae-scalar`、`--csbc-online`、`--csbc-seed`、`--surface-mode`、`--sup-jtr`、`--hyster-mode`、`--hyster-thd`）。
  - 基準驗證腳本與報告：[`run_stage_b_benchmark.py`](run_stage_b_benchmark.py)、[`run_stage_c_benchmark.py`](run_stage_c_benchmark.py)、[`run_stage_d_benchmark.py`](run_stage_d_benchmark.py)、[`run_leo_and_postproc_benchmark.py`](run_leo_and_postproc_benchmark.py) 及 `reports/{stage_b,stage_c,stage_d,leo_postproc}_latest/`。
  - RTL 硬體規格書：[`reports/stage_d_latest/rtl_handoff_spec.json`](reports/stage_d_latest/rtl_handoff_spec.json)。

---

## 2. 已定案的架構與關鍵參數（不可隨意更動）
1. **高精準 Ground Truth (GTH) 建立規範**：P3950 各測試集以幾何閉環對齊 GTH 比對 `Global_RMSE`；Leo (`C:\Data\DATA_FAMS\FAMS_GLASS`) 因無真值參考且多圈連續旋轉，採 **Kasa 圓擬合 (`R`、`RadRMSE`、`X/Y`)** 與 **`1.0 : 1.2 : 1.4` 物理半徑線性度** 作為客觀基準。
2. **Sensor ROI 與雙路徑共用單級濾波器（僅 2 條 Line Buffer，0 硬件乘法器）**：
   - **ROI**：P3950 為 `36×36`（`ValidRegion : 0 0 0 0`）；Leo Sensor (`64×64 10-bit`, `2012 FPS`) 裁切中央 **`40×40`**（`ValidRegion : 12 12 40 40`，對齊 `C:\git\cfg\optmouse.cfg`），濾波有效區 `38×34`（Ref SRAM `1,292 B`）。
   - **玻璃路徑**：CSD `bandpass3x7` 扁長方形零均值核（輸出 `8b>>5` 對稱四捨五入 `S8`；P3950 `34×30 = 1,020 B` Ref SRAM）。
   - **桌面 / 重複條紋路徑**：OptNavi `4-Corner 3×3`（輸出 `4b>>2` `S4`，0 B FPN SRAM）。
3. **無圖片 FPN 儲存 + AE 純量連動**：
   - 採 **CSBC（互相關域靜態對稱偏置表）**：僅 41 個對稱純量（`41 × S24 = 123 B`），取代整張 Frame FPN SRAM（`1,296 B`）。
   - **Stage C AE 純量調制 (`ae_scalar='raw_sum'`)**：複用 `AE_SUM >> 4` 以單次純量乘移 `rr*rc >> 8` 即時縮放 `B_S` 與滑行/KF 門檻；**嚴禁使用逐像素 Gain 乘法**。
   - **Stage C 線上因果 CSBC FSM**：`adapt` 強制累積位移 `>= 24.0 px`（非滑行）+ 峰形/對稱檢查 + Huber 限幅 `>>6` 更新；`cold` 適用 `>= 0.02 ips`，`0.005 ips` 由 82B NVM 出廠種子 + `adapt` 覆蓋。
4. **搜尋、次像素與預測器（Stage A/B 黃金規格）**：
   - 搜尋半徑固定 `r=1`（3×3 = 9 點），`max_phys_v=4.0`、`max_accel=4.0`；**2D 橢圓拋物面解析解** + `OptNavi xDivision2`（`Q.5 = 1/32 px`，0 通用除法器）+ `INV_Q16` 72B ROM。
   - 速度預測採 `shift_iir`（正常 `>>2`、突波鉗位 `>>4`，`Q.8`）與平方距離 Keyframe 更新（0 開根號）。
5. **Stage D 自動切換狀態機（0 額外 SRAM / 0 額外 LineBuf）**：
   - `Glass -> Desk`：`cur_raw_var_q8 > 350,000` **且** 四象限最小活躍像素數 `min_quad_act(|feat|>=16) >= 140` 連續 `24` 幀。
   - `Desk -> Glass`：`4-bit Corner` 總能量 `< 6,000` 連續 `24` 幀。
6. **Stage E 輸出微抖抑制與換向遲滯 (`OutputPostProcessor`，可由 `.cfg` / CLI 隨時 ON/OFF)**：
   - 移植自 [OptNavi.cpp](file:///C:/PROJECT/Navi/modules/navi/src/OptNavi.cpp) 的 **Stationary Jitter Suppression (`SupJtrMode`)** 與 **Output Hysteresis (`HysterMode=1 獨立 / 2 對角連動`)**。
   - 掛載於 `FixedPointTracker.step()` 最終出口且**零損失保留次像素餘數 (`rem_x/y_q8`)**，不干擾內部 `shift_iir` 預測器；預設在 `tog_tracker.cfg` 為 `OFF (0)` 以保持純累積精度基準，開啟僅需 `< 120 gates` 暫存比較器（0 SRAM）。
7. **硬體位寬上限**：濾波累加器 **S20**（P3950 峰值 `19,142`、Leo 10-bit 峰值 `18,224`）、相關累加器 **S26**（P3950 `16,451,580`、Leo `4,257,439`）、中間乘積 **S40**；P3950 總儲存 **1,287 B**（不含 Anchor SRAM）或 **2,307 B**（含 Anchor SRAM）。

---

## 3. 最新基準測試關鍵數據（全程 `Overflow = 0`）
- **Leo Sensor 全 9 組序列 (`40×40 ROI`, `10-bit`, `2012 FPS`, 見 [`reports/leo_postproc_latest/leo_postproc_report.md`](reports/leo_postproc_latest/leo_postproc_report.md))**：
  - `1.0 inch (1/2/4 ips)`：`R = 926.72 / 933.65 / 955.27 px`（平均 `938.5 px`）、`RadRMSE = 37.19 / 75.63 / 94.93`、`Coast = 0.0%`、`Sat <= 0.076%`、`Ovf = 0`。
  - `1.2 inch (1/2/4 ips)`：`R = 1142.80 / 1110.10 / 1134.38 px`（平均 **`1129.1 px = 1.203×`**，理論 `1.200×`）、`RadRMSE = 104.07 / 52.59 / 110.87`、`Coast <= 0.01%`、`Ovf = 0`。
  - `1.4 inch (1/2/4 ips)`：`R = 1372.71 / 1334.65 / 1301.35 px`（平均 **`1336.2 px = 1.424×`**，理論 `1.400×`）、`RadRMSE = 127.39 / 68.95 / 45.80`、`Coast <= 0.01%`、`Ovf = 0`。
- **Stage E (`SupJtr + Hysteresis` A/B 實測, 見 [`reports/leo_postproc_latest/leo_postproc_report.md`](reports/leo_postproc_latest/leo_postproc_report.md))**：
  - **實驗 2A（300 幀靜止 `±1 LSB` 讀出雜訊）**：`P3950_Clean_Static300` 由 `NonZero = 223/300`（毛刺 `214`）降為 **`0/300` (`Drift = 0.000 px`)**；`Leo_1in_4ips_Static300` 由 `4/300` 降為 **`0/300` (`Drift = 0.000 px`)**。
  - **實驗 2B（動態全速域）**：反向毛刺數大幅減少而圓度零損失：`0.1in_Glass_0.005ips` `4749 -> 782` (**-83.5%**, `Rad=1.03->1.03`)；`P3950_Clean_1.0ips` `541 -> 14` (**-97.4%**, `Rad=4.99->4.98`)；`Leo_1.0inch_4ips` `1932 -> 105` (**-94.6%**, `Rad=94.93->94.93`)。
- **Stage B/C/D P3950 黃金基準摘要**：
  - **Stage B (Fixed 8b vs Float)**：`0.1in_0.005ips Glb=14.44`, `0.2in_0.02ips Glb=17.13`, `MousePad (4b Corner) Glb=19.56`, `Dirty_0.1ips Glb=13.59`, `Clean_1.0ips Glb=26.14`。
  - **Stage C (`+AE +Adapt`)**：`Clean_1.0ips` 無干擾 `Glb=18.99~19.92`；`AE Step ±25%` 誤差 `-90.9%` (`394.29 -> 36.01`)；`AE Sine ±20%` `-80.0%` (`149.92 -> 30.04`)；靜止 300 幀 `upd=0`。
  - **Stage D (Auto Switch)**：6 大資料集盲測 `0` 震盪；1D 重複條紋強制 `8b 3×7` `110.87 px -> Auto 3.48 px` (**-96.9%**)；`Glass→MousePad→Glass` 精準 2 次切換。

---

## 4. 未解決問題與踩坑紀錄（避免重蹈覆轍）
1. **早期合成大底圖與舊版 Leo GTH 錯路**：
   - `experiments/FAMS_GLASS/FAMS_Glass_Circle_1.0inch_4ips_ground_truth.csv` 為早期錯版真值（半徑 `~318 px` 且方向相反），不可直接用來對齊現有 `40×40` Leo 結果（實際 `R ~ 940 px/inch`）。
2. **大尺寸與串聯濾波器 / Kalman & Skating 錯路**：
   - 淘汰 `9×9`、`7×7` 及 `bandpass + saddle + corner` 串接；淘汰 Kalman 與 Skating（ToG 間歇 TL 恢復瞬間發散）；`max_accel=1.5` 會誤傷 TL 追趕跳變（必須 `4.0`）。
3. **想法 A 驗證地雷（用 TL 區自相關估 `B_S` 以省掉 `1,020 B` `anchor_feat`）**：
   - 實測 TL 區自相關等於 `B_S + B_dust_residual >= B_S`（微塵偏置恆為正）。`P3950 Clean_1.0ips` TL `B(0,0)` 高出真實 Offline `B_S` **`1.206×`**（`22,583 vs 18,723`）；`Leo 1.0in_4ips` 因 `Coast=0.0%` 無純 TL 區，最乾淨 10% 幀仍高出 **`3.044×`**（`5,019 vs 1,649`），會嚴重過減特徵能量導致弱特徵幀失明。若要拿掉 `anchor_feat`，可行替代為「僅用出廠 `82B` NVM 種子 + AE 純量（`1,287 B`）」或「`Ref SRAM` 慢速分時複用」。
4. **想法 B 評估結論（縮小 `8b>>5` 位寬 / 動態位移）**：
   - 固定 `6b>>5` 會因 `2.33%` 飽和削波破壞 CSBC 線性減法（`Clean_1.0ips Glb` 崩至 `181.5 px`）。
   - 若要縮 SRAM：可先評估 **固定 `7b>>6`**（先前 Stage B 已證實 `Sat 0.10~0.60%`、`Clean Glb=24.72`、`Dirty Glb=13.55`，零動態邏輯直接省 **12.5%** Ref SRAM）；若要壓到 **6b（省 25%）**，須借鏡 OptNavi `AlignShiftMode`，但改變 `>>sh` 時**必須同步對 `B_S` 右移/左移 `2*(5 - sh)` 且清理/重縮放 `Ref SRAM`（`AlignCleanRefBuffer`）**。
5. **待進一步分析現象**：
   - Leo `1.2/1.4 inch @ 1 ips` 出現局部軸比偏離（`X/Y = 1.115 / 1.228`）與多圈徑向飄移（`RadRMSE 104 / 127 px`），研判與 Leo 光學鏡頭週邊畸變或 10-bit `>>5` 輕微特徵動態調變有關，需在下一步評估 `7b>>6` / `8b>>6` 與鏡頭畸變補償。

---

## 5. 下一步行動清單（Next Steps）
1. **驗證固定 `7b>>6` 與動態 `AlignShiftMode` 對 P3950 + Leo 之取捨**：於 [`fixed_point_core.py`](fixed_point_core.py) 實測 Leo 在 `>>6` / `7b>>6` 與動態 `AlignShiftMode`（含 `B_S` 位移縮放與 `AlignCleanRefBuffer`）下的 `RadRMSE`、`X/Y` 與 SRAM 節省收益，確認是否可從 `8b` 降至 `7b` 或 `6b動態`。
2. **評估「零 Anchor SRAM」雙 SKU 策略**：對比僅用 `NVM 82B Seed + AE Scalar`（`1,287 B`）在真實鏡頭 AE 漂移與長期跑偏下的邊界條件，並驗證 `Ref SRAM` idle 時分時取樣取代 `anchor_feat` 之可行性。
3. **RTL / ASIC Verilog 實作對接**：依 [`reports/stage_d_latest/rtl_handoff_spec.json`](reports/stage_d_latest/rtl_handoff_spec.json) 與 [`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg) 匯出 `run_normal_mode.py --numeric-mode fixed` 逐幀向量，啟動 RTL testbench bit-true 比對。
