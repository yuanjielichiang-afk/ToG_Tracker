# ToG_Tracker 專案交接文件 (Session Handoff)

> 本文件遵循 [`交接規範.md`](交接規範.md) 撰寫，供跨環境或新對話快速無縫接手與量產簽核。專案規範亦已固化於 [`AGENTS.md`](AGENTS.md) 與 [`.agents/skills/tog-handoff/SKILL.md`](.agents/skills/tog-handoff/SKILL.md)。

---

## 1. 目前階段、最新 Git Commit 與一鍵重現指令
- **當前進度**：**Release v1 ～ v5 五階段演進路線圖全數完成 (`v5 Final Release`: CSBC-Aware 多段省電喚醒＋全場景 Desk/Glass Skating 防抖＋全 46 鍵 CLI/cfg/Python/C99 對齊＋一鍵 CI 回歸腳本＋`2601 vs 2602 vs ToG` 完整 IC 交接規範)**，全驗證 **`Overflow = 0`**、Python vs C99 Bit-True 26 大案例 **`0` 差異**。
- **v1 ～ v5 Git Commit Traceability 總表**：

| 版本 | Commit Hash | 核心里程碑內容 | 驗證報告 |
|---|---|---|---|
| **v1** | `7803f35` | 41 鍵 CLI/cfg/C99 1:1 對齊、`difflib` 拼字告警、滑鼠墊覆寫保護 | [`v1_cli_cfg_report.md`](reports/v1_cli_cfg_latest/v1_cli_cfg_report.md) |
| **v2** | `33bffe1` | 0-mul `CLZ S7/S8` 2D 次像素化簡、2,500 筆 `/W4 /WX` 驗證、`15/16/17_NG` 消鋸齒 | [`v2_subpel_report.md`](reports/v2_subpel_latest/v2_subpel_report.md) |
| **v3** | `5c2e2bf` | 5 組 0-mul 等向微塵強化濾波器（`box2_lap8`、`bp3x7_r0` 等）126 組雙戰場消融 | [`v3_filter_report.md`](reports/v3_filter_latest/v3_filter_report.md) |
| **v4** | `7ac4b02` | `mini_anchor_cold` (`-75%` Anchor SRAM)、`lifecycle_0a` (`0 B` Anchor) 與無 Flash 對照 | [`v4_csbc_fpn_report.md`](reports/v4_csbc_fpn_latest/v4_csbc_fpn_report.md) |
| **v5** | **Latest (`HEAD` on `origin/main`)** | `Run0..3`＋`1-pt` 破玻璃休眠鎖死、全場景 Skating、46 鍵對齊、`run_regression_suite.py` 與 IC Handoff | [`v5_power_skating_ic_report.md`](reports/v5_power_skating_ic_latest/v5_power_skating_ic_report.md) |

- **一鍵重現與 CI 驗證指令**：
  1. **全專案 5 大回歸測試套件一鍵閘門（建議每次修改後必跑，約 `20.7s`）**：
     ```powershell
     python run_regression_suite.py
     ```
  2. **建置獨立 x64 Zero-OpenCV `libnavi.dll` (`~108 KB`) ＋ Bit-True / Standalone DLL / Skating 全驗證**：
     ```powershell
     cmd /c build_tog_dll.bat
     ```
  3. **執行 v5 功耗喚醒＆全場景 Skating 基準測試 / 真實 Leo 64×64 Skating 壓測 (`C:\Data\Skating_Test`)**：
     ```powershell
     python run_v5_power_and_skating_benchmark.py
     python c_core/test/bench_leo_skating.py
     ```
- **核心交付檔案總覽**：
  - [`c_core/`](c_core/) 與 [`c_core/standalone_dll/`](c_core/standalone_dll/)：100% 獨立零相依 C99 定點核心與 37 匯出 ABI `libnavi.dll`（含 `tog_power.h/.c` Multi-Stage `Run0..3`＋`CSBC 1-pt` 喚醒、`tog_landing.c` 與 `tog_tracker.c` 全場景 Desk/Glass 空中重捕獲）。
  - [`fixed_point_core.py`](fixed_point_core.py) & [`run_normal_mode.py`](run_normal_mode.py) & [`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg)：`47` 個 `CANONICAL_CFG_KEYS`（含 5 個 `Landing*` 鍵與 `GthMode`）＋ `9` 個 `DLL_ONLY_CFG_KEYS`，100% 同步 C99 `FixedPointLandingAcq`；含 5 個 Python 端實驗用次像素消融模式（`parabolic_2d_force`、`parabolic_2d_zero`、`parabolic_2d_tikhonov`、`parabolic_2d_decomp_guard_m`、`parabolic_2d_approx_guard_m`）、`--clz-mag-bits`、`--tikh-cond-shift` / `--tikh-damp-shift`、輸出別名 CSV 與 `latest/` 同步（含 `PermissionError` 防護）、以及 `--gth-mode` / `--no-circle-gth` 單欄放大主軌跡繪圖。
  - [`handoff_2602/`](handoff_2602/) & [`export_rtl_vectors.py`](export_rtl_vectors.py)：2602 2D 次像素 2,500 筆向量 C99 交接包與全管線 RTL Testbench `.hex` 匯出工具。
  - [`run_regression_suite.py`](run_regression_suite.py)：涵蓋 `v1..v5` 五大端到端測試閘門。

---

## 2. 已定案架構、關鍵參數與禁改紅線
1. **Sensor 自動識別與 ROI 規則（紅線）**：
   - **凡 `64×64` RAW 即視為 Leo Sensor**（無須檢查檔名/路徑是否含 `fams`/`leo`/`mousepad`），未覆寫 `--roi` 時自動套用 **`ValidRegion = (12, 12, 40, 40)`**；P3950 為 `36×36`。
2. **純整數、0 執行期除法、禁止逐像素 Gain 乘法與 Kalman Filter（紅線）**：
   - 相關面積歸一化採用 `INV_Q16[w/h]` 72B LUT 雙乘移；AE 亮度聯動採用 `AE_SUM >> 4` ＋ `ratio_q8_clamp_2x` 純量縮放；CSBC 表上限 `41 × S24 = 123 B`（NVM 可壓至 82B）。
   - `OpmIntStat` / `OpmUsrStat` (`tog_opm_abi.h`) 與 37 個 C ABI 匯出簽章**禁止變動結構體佈局**。
3. **兩大產品線最佳建議預設**：
   - **2602 高速抗鋸齒鼠墊**：`box2_saddle3 (3 LB, 4b>>5)` + `fpn=none` + `parabolic_2d_clz_s7 (0-mul)` 或 `clz_s9` + `LandingPredMode=proj1d`。
   - **ToG 雙路徑玻璃／鼠墊全能**：`bandpass3x7 (2 LB, 4b>>8)`（或 P3950 `box2_lap8 4b>>5`）+ `OnlineCsbcMode=cold, K=2`（`bs_valid=false` 時鎖定 `Run0` 全速）+ `AeScalarMode=raw_sum` + `SurfaceMode=auto` + `parabolic_2d_clz_s9` + `CoastSharpThdQ8=128` + `LandingPredMode=proj1d` + `DynamicFpsEnable=1, DeepSleepClearBs=0`。

---

## 3. 最新基準測試關鍵數據（v5 全數 `Overflow = 0`）
- **一鍵回歸閘門 (`python run_regression_suite.py`, `20.69s`)**：
  - `1. CLI<->cfg 47+9 Alignment`：PASS（含別名 CSV 命名/複製與 `--no-circle-gth` / `GthMode` 驗證）
  - `2. 2602 Subpixel Golden Vectors (MSVC /W4 /WX)`：**`2,500 / 2,500` 筆 `0` 差異** (`2.99s`)
  - `3. Python vs C99 Bit-True (26 案例)`：**`0` 差異、`Overflow = 0`** (`11.00s`)
  - `4. Standalone libnavi.dll Host Sim`：AE/AG、3-Tier LoD、`Run0..3`＋`CSBC 1-pt Glass Wakeup` **PASS (`skips=129, Ovf=0`)**
  - `5. Landing Skating A/B`：`proj1d / pyramid / sparse_probe` 5 組速度全數 **PASS (`Ovf=0`)**
- **v5 Part A 多段省電與破除玻璃休眠鎖死 (`P3950` 實測光譜序列, `1,720` 幀)**：
  - `Naive Similarity (<0.75)`：`min_glass_ratio = 0.776 >= 0.75` → **玻璃永久睡死 (`GlassWoke = False`)**。
  - `ToG Dynamic Run0..3 + HoldOn + CSBC 1-pt Wakeup (Retention)`：`EstCorrEvals = 6,451.5` vs `19,780.0`（**-67.4%**）、`Skipped = 1,135`、`FalseWake = 0`、**`GlassWoke = True` (`DecorrWakes = 3`, `54f @Sleep2`, `156f @Sleep3`, `Overflow = 0`)**。
- **v5 Part B 全場景 Skating（合成 Desk/Glass + 實拍 `C:\Data\Skating_Test` 21 檔 / 202 段）**：
  - **真實 Leo `Skating_Test`**：`off` `Hit@+25 = 135/202 (66.8%), DirOK = 83.2%` → **`proj1d / pyramid` `193/202 (95.5%), DirOK = 202/202 (100.0%), Fuse = 24, AvgUs = 16.6/16.9, Ovf = 0`**（其中 `AEOFF` 達 **`94/94 = 100%`**）。
  - **合成 Desk & Glass CSBC**：`Desk Lift-Land (8,-5)` `pyramid` `2f, VelRMSE=0.012 px/f`；`Desk Mid-Flight Reversal (7,4)` `proj1d/pyramid` `reacq=2, 2f, VelRMSE=0.005 px/f`；`Glass CSBC Lift-Land (4,-2)` `proj1d` `3f, VelRMSE=0.000, DispErr=17.89 px`（`off=332.90 px`）；`Glass CSBC Mid-Flight Reversal (3,2)` `proj1d` `reacq=1, 2f, VelRMSE=0.000, DispErr=17.39 px`（`off=356.88 px`）。
- **FrogEye 實機 8 檔（`5MHz / 10MHz / 20MHz`, 各 10k 幀, `C:\PROJECT\ToG_Tracker\data\`）壞幀守門員＋`CsbcColdRobust=1` 實測（全數 `Overflow = 0`）**：
  - **硬體壞幀守門員（`tog_opm_exports.c`）**：偵測 `20MHz-1,2,4,5,6` 內 1~100 幀超出 10-bit 範圍（`-23,698 ~ +23,270`）之 FX3/FPGA 錯位破圖並丟棄保護（附 30 幀穩定緩衝），全 8 檔 **`ovf` 由 `87 / 52 / 7` 全部歸 `0`**。
  - **`CsbcColdRobust=1`（`tog_config.h/.c` + `tog_tracker.c`, 預設 `0` 保離線 Bit-True 0 差異）**：延後初次建表至 `>=60f`（要求 `<0.50` 嚴格去相關）、允許 `B_S` 向下快速收斂回真正 FPN 地板、並防止強微塵（`10MHz-1` `Resid/FPN=1105%`）卡死在 `upd=0`：
    - `20MHz-3.raw` 亂飄 `NetR` 由 `8,841 -> 1,049 counts` (**-88.1%**, `upd=13`)；`20MHz-5.raw` 由 `+5,981 / ovf=52 -> NetR=477 / ovf=0` (**-92.0%**)；`20MHz-6.raw` 由 `-1,738 -> NetR=282` (**-83.8%**)；`20MHz-4.raw` 由 `0.0%` 卡死恢復至 `NonZ=53.9%`；`10MHz-1.raw` 由 `NonZ=41.8% (upd=3) -> 68.4% (upd=7)`。
  - **`CoastSimThdQ8` 無特徵白雜訊防亂飄閘門＋煞停刷新 `ref_feat`＋負分毒表消腫（`10MHz-亂跳*.raw` 5 檔實測，全程 `Overflow = 0`）**：
    - 物理成因：Leo 10-bit 讀取白雜訊於無特徵乾淨玻璃仍有 `cur_var_q8 ≈ 21,000`，但跨幀互相關僅 `2,500~2,900`（`rho = 0.12~0.23`），其 9 格獨立尖刺可繞過 `CoastSharpThdQ8` 引發亂跳；此外舊版 `MaxCoastFrames` 煞停未刷新 `ref_feat` 導致滑回微塵區仍被舊參考幀死鎖。
    - 實測成果（`CoastSimThdQ8=64 (0.25) + MaxCoastFrames=6 + CoastDecayInterval=2 + CoastExitCount=2 + CsbcColdRobust=1`）：`10MHz-亂跳` `NetR` **`8,891 -> 159` (-98.2%)**、`Fast>=3` **`4,981 -> 9 幀` (-99.82%)**；`亂跳1` `Fast` `896 -> 44` (-95.1%)；`亂跳2` `887 -> 322` (-63.7%)；`亂跳3` `NetR` `2,669 -> 308` (-88.5%)、`Fast` `1,151 -> 199` (-82.7%)；`亂跳4` `NetR` `3,206 -> 2,021`、`Fast` `638 -> 372`（相較 `rob0` 的 `2,288` 降幅顯著）。
  - **P3950 實機 8 檔（`p3950-normal*.raw` 3 檔 + `p3950-runaway*.raw` 5 檔, `36×36 8-bit 600fps`）表外 `B_S` 邊界夾限＋柯西許瓦茲 2× 防護＋高條紋 FPN 解鎖實測（全數 `Overflow = 0`）**：
    - 物理成因：P3950 垂直條紋 FPN 沿 Y 軸具超強長程正相關（`B_S(0,0..4) ≈ 110k -> 101k`），舊版 `|uy| > L(4)` 表外不扣 `B_S` 導致 `|uy|=5` 瞬間暴衝 `+95,260`（11× 於 `cur_var`）形成 Y 軸吸力黑洞；且超乾淨開機區 `obs00/min_var ≈ 0.92 > 0.75` 導致 `runaway2` 卡死 `upd=0`。
    - 修復後（包於 `CsbcColdRobust=1` 維持既有 26 案例 0 差異）：`normal` `NetR` **`6,544 -> 201` (-96.9%)**、`normal2` **`15,679 -> 381` (-97.6%)**、`runaway1` **`5,776 -> 556` (-90.4%)**、`runaway2` 由 `0x0` 永久卡死解鎖於 `f245`（`0.4s`）、`runaway3` `1stUpd` 由 `f4316 -> f296` 且 `Fast>=3` **`593 -> 38` (-93.6%)**、`runaway4` `NetR` **`9,277 -> 439` (-95.3%)**。
    - **ZCC 原點比對防中途溜滑梯（`p3950-runaway_a1..4`, `|lag|>=2` 時 `+1` 次 `zcc >= best_score` 查核）**：解決 `bandpass3x7` 於 1D 平滑邊緣產生 `±5..6 px` 週期振鈴副峰引發的中途加速飄走：`runaway_a3 f[400..500]` 誤差 **`287 -> 17` (-94.1%)**、`f[500..600]` **`125 -> 37` (-70.4%)**；`runaway_a4 f[2900..3000]` **`306 -> 121` (-60.5%)**、`f[3000..3100]` **`135 -> 37` (-72.6%)**；`runaway_a2` 高速段 `err=22` 零誤殺，全程 `Overflow = 0`。
    - **1D 平行線孔徑跳開防護（`box2_lap8 8b>>2` + `CoastRidgeThdQ8=48`, `p3950-跳開_1..3_直線.raw` 實測，全數 `Overflow = 0`）**：
      - 物理成因：治具畫直線經過斜向 `30°~41°` 平行線（結構張量 1D 同調度 `coherence = 0.43~0.62`）時，`bandpass3x7` 方向性濾波放大 1D 條紋並產生孔徑效應（Aperture Problem），使 2D 追蹤器沿法線 45° 側跳。
      - 實作與成效：新增旋轉不變 3×3 Hessian 脊比閘門 `CoastRidgeThdQ8`（`4*det(H)/tr(H)^2 >= thd/256`，CLZ 移位至 12-bit 運算、S26 零溢位、預設 `0` 保 26 案例 Bit-True 0 差異），並將 P3950 實機切換為 0-mul 等向濾波器 `box2_lap8 (8b>>2)` + `CoastRidgeThdQ8=48`：`跳開_1` 側跳 `Y` **`241 -> 24` (-90.0%)**、`perp_max` **`149.3 -> 13.8 px` (-90.8%)**；`跳開_2` `Y` **`194 -> 32` (-83.5%)**、`perp_max` **`129.4 -> 15.6 px` (-87.9%)**；`跳開_3` `Y` **`133 -> 43` (-67.7%)**、`perp_max` **`64.8 -> 24.0 px` (-63.0%)**；既有 11 檔 P3950 平均 `NetR` `437.6 -> 426.7`、零暴衝、全數 `Overflow = 0`。
    - **抬鼠懸空 `B_S` 抹除修復 ＋ 超乾淨擦拭玻璃 `FpnMode : pixel_med3`（`p3950-水平來回，滑不動*.raw` / `正常.raw` 實測，全數 `Overflow = 0`）**：
      - 物理成因 (1) **抬鼠再放回玻璃滑不動**：`LiftMode=0` 下滑鼠抬至空中亮度驟降（`<0.5x`），AE 比值夾限於 `0.25x` 使 `cur_raw_var < 0.75*csbc_bs00`（且空中 `best_score < 0`），每 24 幀觸發 `0.75x` 衰減把 `B_S` 抹成 `~0`，放回玻璃即被 `52.9 DN` 靜態 FPN 鎖死原點。已於 `CSBC` 與 `pixel_med3` 同步加入懸空亮度包絡凍結保護（`<65%` 或 `>145%` 校準亮度時凍結背景表並重置 `ref_feat`），抬鼠落地前後行程比恢復 **`1.04x`（`Air_Path=0`）**。
      - 物理成因 (2) **玻璃擦到極乾淨時 CSBC 卡頓比原生 P3950 更嚴重**：實測擦拭後微塵 `Resid_std = 1.14~1.26 DN`（僅為 `FPN_std = 52.88 DN` 之 `2.2%`），相關域 CSBC 存在 $\langle F, D \rangle \approx 4.9\text{ DN}^2 > \sigma_D^2 = 1.3\text{ DN}^2$ 交叉干擾且門檻 `5.1%*B_S(0,0)` 過高導致 `84~85%` 幀滑行鎖死。新增純整數零除法 **`FpnMode : pixel_med3`**（`0-4-8px` 與 `0-8-16px` 雙階去相關三幀中位數 `med3` 零鬼影建表 ＋ `16px` 步距 `±1 DN` Huber 夾限更新）：`滑不動.raw` 有效行程 `PathY` **`55 -> 284` (`5.2x`)**、`滑不動1.raw` **`26 -> 1,131` (`43.5x`, `BBox 24 -> 372`)**、`正常.raw` **`1,330 -> 2,914` (`Coast 44.6% -> 5.8%`)**；三支直線 `PerpMax` 維持 `9.7 / 17.9 / 15.7 px`（`>>0` 達 `8.5 / 8.0 / 5.0 px`），`Clean_0.1ips` 26k 幀 `1499×1512` 零慢塵鬼影，26 組離線 Bit-True 維持 `0` 差異、`Overflow = 0`。
- **2D Parabolic 退避機制與 `guard_M` 消融實驗（Python 端，不改 C99 / 預設值，`15/16/17_NG`, `box2_saddle3 4b>>5`, `fpn=none`, 全數 `Overflow = 0`）**：
  - `parabolic_2d_force` / `parabolic_2d_zero`（`CLZ S13` 取消 1D 退避）：三檔共 240,000 幀 `GuardTrig = 0 / Zeroed = 0 / FB1D = 0`，與 `parabolic_2d` 逐位元一致（`perp_RMSE = 0.0420 / 0.0265 / 0.0268 px`, `rev_glitch = 5,546 / 6,370 / 5,717`）。
  - `parabolic_2d_decomp_guard_m`：`FB1D` 由 `17,612 / 17,586 / 16,740` 歸 `0`，`perp_RMSE` 由 `0.2044 / 0.1905 / 0.1559` 降至 `0.0383 / 0.0285 / 0.0335 px`，但 `rev_glitch` 仍達 `15,111 / 15,764 / 13,511`（遠高於 `parabolic_2d`）。
  - `parabolic_2d_approx_guard_m`：`FB1D` 由 `16,578 / 17,610 / 16,272` 歸 `0`，`perp_RMSE` 降至 `0.0468 / 0.0348 / 0.0390 px`，惟 `perp_ptp` 擴大至 `0.2765~0.2994 px` 且 `17_NG` `rev_glitch` 升至 `14,861`。
- **旋轉不變條件式對角線阻尼 `parabolic_2d_tikhonov` 消融（Python 端，不改 C99 / 47 鍵 cfg，全 55 組 `Overflow = 0`）**：
  - `C_L_Stripes.raw`（`box2_saddle3 4b>>5, none`, 30k 幀）：`parabolic_2d` `FB1D=1,556, border_hit=70.67%, E_close=1.42 px, Leg2 perp_RMSE=0.3416 / ptp=1.9771 px` → 預設 `tikh_S13_c1_d4` 降至 `FB1D=0, DampTrig=29,266, border_hit=3.66%, E_close=0.38 px, Leg2 perp_RMSE=0.0787 / ptp=0.4886 px`；`tikh_S9_c1_d4` `FB1D=0, border_hit=4.32%, E_close=0.43 px, Leg2 perp_RMSE=0.0727 / ptp=0.4684 px`；`tikh_S13_c1_d5` Leg2 最佳 `perp_RMSE=0.0439 / ptp=0.2477 px`（惟 `border_hit=16.35%`）；全阻尼組於極慢速條紋之 `rev_glitch`（`10,061~14,094`）高於 `parabolic_2d`（`5,268`）。
  - `15/16/17_NG`（`box2_saddle3 4b>>5, none`, 各 80k 幀）：`tikh_S13` 與 `tikh_S9` 皆 **`DampTrig = 0 / 0 / 0`**，與既有 `parabolic_2d` / `clz_s9` 100% 逐位元一致（零誤觸發）；`tikh_S7` 僅於 `15_NG` 觸發 2 次。
  - `P3950_Circle_0.8inch_1rev_0.1ips-1.raw`（`bandpass3x7, csbc, 8b>>5`, 26,068 幀）：全 9 組 `DampTrig` 僅 `43~60` 次（`<0.23%`），`radius = 664.48~666.38 px`（基準 `664.89 px`），**零增益縮水**；`tikh_S13_c1_d4` `E_close` 由 `21.32` 降至 `15.11 px`、`RadRMSE` 由 `13.35` 降至 `13.19 px`。

---

## 4. 未解決問題與誠實邊界／踩坑紀錄
1. **Glass CSBC 高速 Skating 上界 (`> L=4 px/f`)**：受限於 `CSBC 9×9` 表格最大延遲半徑 `L=4`，當玻璃上速度超過 `4 px/f`（壓測 `7.0 px/f`）時 `eff_r` 被夾限於 `4` 造成逾時或誤鎖定（`pyramid timeout`, `proj1d VelRMSE=10.16`）；若需更高速玻璃重鎖，下一階段須擴展 CSBC 至 `L=8` 或在 `ACQUIRING` 改用免查表 `bp3x7_r0` 粗搜。
2. **`Sleep2 / Sleep3` 喚醒延遲量化與 `DeepClearBs=1` 盲區**：`div 64 / 256` 輪詢在極端省電下會產生對應 `54~156 ms (@1kHz)` 喚醒量化延遲；若設 `DeepClearBs=1` 清空 `B_S`，深睡醒後無灰塵乾淨玻璃將因 `obs00/min_var >= 0.75` 無法快速重建冷啟動表，故強烈建議保持預設 `DeepSleepClearBs : 0`（Retention Reg 保留 `123 B B_S`）。
3. **跨環境數據相依提示**：`C:\Data\Skating_Test` 與 `14_鋸齒不對稱` 為本機大型 `.raw` 資料集（依規範不入版控）；若於無 `C:\Data` 環境執行 `verify_bittrue.py`，會自動退回 `data/leoDATA_FAMS/` 內建資料集。
4. **實機 20MHz 時脈硬體壞幀與高 FPN 提醒**：實測 `20MHz (4024 fps)` 下 5/6 支錄影在開頭 40~180 幀（與 `20MHz-2` 尾段 `f>=9880`）出現超出 10-bit 範圍之錯位像素，且靜態 `FPN_std ≈ 24.5` 為 `5MHz (3.95)` 的 6.2 倍；DLL 端已加 10-bit 壞幀守門員與 `CsbcColdRobust=1` 保護，但實機測試仍強烈建議優先使用 **`10MHz (2012 fps)`**（0 壞幀、`resid_corr = 0.885`）。

---

## 5. 下一步行動清單（Next Steps / RTL & FW 簽核建議）
1. **RTL Bit-Exact 向量匯出與 FPGA / Chip 驗證**：執行 `python export_rtl_vectors.py --profile tog` 與 `--profile 2602` 產生 `.hex` 測試向量對拍 RTL（`subpixel CLZ S7/S9`、`box2_saddle3`、`bandpass3x7`、`box2_lap8`、`CSBC 123B`）。
2. **韌體實機調參與量測**：使用 `dist_dll\plan_b_standalone\libnavi.dll` 搭配實機設定 `DynamicFpsEnable : 1`、`HoldOnMs : 40`、`DeepSleepClearBs : 0`、`LandingPredMode : proj1d`，依機構光學特性調整 `SleepWakeSadQ4 / SleepWakeDecorrQ8` 實測待機電流與乾淨玻璃喚醒手感度。
