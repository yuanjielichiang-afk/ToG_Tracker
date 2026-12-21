# ToG_Tracker 專案交接文件 (Session Handoff)

> 本文件遵循 [`交接規範.md`](交接規範.md) 撰寫，供跨環境或新對話快速無縫接手開發。專案規範亦已固化於 [`AGENTS.md`](AGENTS.md) 與 [`.agents/skills/tog-handoff/SKILL.md`](.agents/skills/tog-handoff/SKILL.md)。

---

## 1. 目前階段與最新 Git Commit
- **當前進度**：**Release v4 完成（實作 CSBC Center-1/4 `mini_anchor_cold` `-75%` Anchor SRAM + 共用 `ref_feat` 之 `lifecycle_0a` `0 B` Anchor / Boot / Lift-Land / 16 幀高估自癒 + 非 CSBC 無 Flash 對照 `spatial_dz1/2` / `online_feat_iir`，通過 21 組 Python vs C99 Bit-True `0` 差異與 55 組消融全程 `Overflow = 0`）**；正依序推進五階段演進計畫（`v1: 7803f35` → `v2: 33bffe1` → `v3: 5c2e2bf` → `v4` 本版 → 下一版 `v5`）。
- **基準 Commit**：本版提交將建立 `v4` 里程碑於 `origin/main`（詳見 [v4_csbc_fpn_report.md](reports/v4_csbc_fpn_latest/v4_csbc_fpn_report.md)、[v3_filter_report.md](reports/v3_filter_latest/v3_filter_report.md)、[v2_subpel_report.md](reports/v2_subpel_latest/v2_subpel_report.md) 與 [v1_cli_cfg_report.md](reports/v1_cli_cfg_latest/v1_cli_cfg_report.md)）。
- **核心交付檔案**：
  - [`run_v4_csbc_and_fpn_alternatives.py`](run_v4_csbc_and_fpn_alternatives.py) 與 [`reports/v4_csbc_fpn_latest/v4_csbc_fpn_report.md`](reports/v4_csbc_fpn_latest/v4_csbc_fpn_report.md)：`v4` 8 種無 Flash FPN 方案 48 組真實玻璃實測 + 7 組動態擾動自癒消融腳本、圖表與報告。
  - [`run_v3_filter_ablation.py`](run_v3_filter_ablation.py) 與 [`reports/v3_filter_latest/v3_filter_report.md`](reports/v3_filter_latest/v3_filter_report.md)：`v3` 5 組 0 乘法器新濾波器於方波／玻璃雙戰場共 126 組消融腳本、圖表與報告（Commit `5c2e2bf`）。
  - [`run_v2_subpel_simplification.py`](run_v2_subpel_simplification.py) 與 [`reports/v2_subpel_latest/v2_subpel_report.md`](reports/v2_subpel_latest/v2_subpel_report.md)：`v2` `CLZ S7 0-mul / S8 / S9` 63 組消融腳本、圖表與報告（Commit `33bffe1`）。
  - [`test_cli_cfg_alignment.py`](test_cli_cfg_alignment.py) 與 [`reports/v1_cli_cfg_latest/v1_cli_cfg_report.md`](reports/v1_cli_cfg_latest/v1_cli_cfg_report.md)：`v1` CLI/cfg/C99 1:1 對齊驗證測試與報告（Commit `7803f35`）。
  - [`c_core/`](c_core/) 與 [`c_core/standalone_dll/`](c_core/standalone_dll/)：**100% 獨立零依賴標準 C99 定點核心與方案 B 獨立 `libnavi.dll`**（`tog_ae.c` 自研硬體 AE/AG 回呼、`tog_lift.c` 抬鼠與超暗 CSBC 防汙染保護、`tog_opm_exports.c` 完整 37 個純 C ABI 匯出 + 選配 `TogDiagLog` 實機診斷探針；產出僅 **69 KB**、0 OpenCV、0 `C:\git` 相依）。
  - [`build_tog_dll.bat`](build_tog_dll.bat)：一鍵建置與雙驗證腳本（編譯 `tog_core` + 69 KB 獨立 `libnavi.dll` → 跑 11,000 幀 Bit-True 0 差異驗證 + `verify_standalone_dll.py` 模擬 Mouse App 測試 → 打包 `dist_dll\plan_b_standalone\` 與選配 `dist_dll\plan_a_legacy_hook\`）。
  - [`cfg/optmouse_tog_sample.cfg`](cfg/optmouse_tog_sample.cfg)：實機 Mouse App / `optmouse-test.exe` 設定範本（`OptmouseMode : tog` + `TogConfigFile : tog_tracker.cfg`，已補齊舊版 `AlignMarginOutUB/LB` 啟動檢核參數）。
  - [`AGENTS.md`](AGENTS.md) 與 [`.agents/skills/tog-handoff/SKILL.md`](.agents/skills/tog-handoff/SKILL.md)：常駐開發／彙報規則，及驗證改善後自動更新 Handoff + 推送 GitHub 的標準流程。
  - [`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg)：唯一權威可調輸入設定檔（維持既有 Key 相容；檔頭已註明衍生位寬詳見 `fixed_point_core.py`）。
  - [`fixed_point_core.py`](fixed_point_core.py)：RTL Bit-True 黃金模型與唯一位寬規格來源（`SurfaceMode=auto` 已同步依最大可能位寬 `glass 8b` 配置避免切換假溢位；次像素 docstring 統一採 `P-bit` 標示）。
  - [`tracker_core.py`](tracker_core.py)：Float32 Golden Reference（核心函式定名：`k_box2_saddle3`、`apply_feature_filter`、`eval_corr_cov`、`parabolic_1d`；`remove_fpn` 與 `normalize_frame_gain` 已解耦）。
  - [`run_normal_mode.py`](run_normal_mode.py)：`bitwidth_report` 固定寫入 `run_meta.json`，終端機預設靜音（僅超限警示，加 `--bw-report` 才印出完整體檢表）；CLI help 字串已同步更新。
  - [`handoff_2602/`](handoff_2602/)：2602 C-model 零外部相依標準 C99 交接大禮包（`subpel_2602_ref.h`、`subpel_2602_ref.c`、`test_subpel_2602.c`、`subpel_golden_vectors.csv` 共 **2,500 筆向量**，含 **500 筆高各向異性 `@Certain Angle` 實測/合成向量**；支援 `decomp_max Q6/Q7/Q8`、`CLZ S9/S10/S11/S13`、`approx_s7`、`CLAMP_Q6_63=0/1` 與 `DEN_DAMP_Q12=0/128`，MSVC `/W4 /WX` 編譯實測全數 `0` warning、`0` 差異）。
  - [`run_subpel_angle_ablation.py`](run_subpel_angle_ablation.py) / [`run_subpel_angle_ablation.bat`](run_subpel_angle_ablation.bat)：`decomp_max (Q.6/Q.7/Q.8)` vs `CLZ (S9/S10/S11/S13)` 10 變體 × 4 資料集並排消融與團隊報告產生腳本（輸出至 `ablation_output\subpel_decomp_max_vs_clz\`）。
  - [`export_rtl_vectors.py`](export_rtl_vectors.py)：全管線 RTL Testbench 向量匯出工具（支援 `--profile 2602 / tog`、`--start-frame`、`--num-frames`，匯出 `config_and_tables.json`、`frame_summary.csv`、`raw_frames.hex`、`feat_frames.hex`、`init_ref_frame.hex` 與 `README_VECTOR_FORMAT.md`，內建與原生 `FixedPointTracker.step()` 100% 位元一致自檢）。
  - [`verify_filter_csbc_hypotheses.py`](verify_filter_csbc_hypotheses.py)：Part B 獨立物理假說驗證腳本（Exp 0~3，結果輸出至 `ablation_output/filter_csbc_study/`）。
  - [`run_ablation.bat`](run_ablation.bat)：一鍵執行 `fpn / filter / numeric / stagec / coast / postproc / surface / all` 七大軸線消融實驗（固定輸出至 `ablation_output\`）。

---

## 2. 已定案的架構與關鍵參數（不可隨意更動）
1. **Sensor 自動識別與 ROI 規則**：
   - **凡 `64×64` RAW 即視為 Leo Sensor**（無須判斷檔名/路徑是否含 `fams`、`leo` 或 `mousepad`），未覆寫 `--roi` 時自動裁切中央 **`40×40` (`ValidRegion : 12 12 40 40`)**，濾波有效區 `38×34`（Ref SRAM `1,292 B`）；P3950 為 `36×36`（`ValidRegion : 0 0 0 0`，Ref SRAM `1,020 B`）。
2. **雙路徑共用單級濾波器（僅 2 條 Line Buffer，0 硬件乘法器）**：
   - **玻璃路徑**：CSD `bandpass3x7` 扁長方形零均值核（輸出 `8b>>5` `S8`）；**桌面／重複條紋路徑**：4 方向抗重複條紋 `4-Corner 3×3`（`4b>>2` `S4`，0 B FPN SRAM）。
   - **非 CSBC 觸邊修復**：非 CSBC 路徑當相關峰命中 `3×3` 搜尋邊界時，必須以該整數峰為中心重新取樣 `3×3` 局部曲面再做 2D 拋物面內插（禁止退回整數座標歸零，否則直線將出現鋸齒毛刺）。
3. **無圖片 FPN 儲存 + AE 純量連動**：
   - **CSBC (`41 × S24 = 123 B` / NVM 82B)** + **`ae_scalar='raw_sum'`**（複用 `AE_SUM >> 4`，嚴禁逐像素 Gain 乘法）。
4. **Coasting 銳利度防呆 (`Peak-to-Mean Sharpness`)**：
   - 不採 Stereo `Uniqueness`（健康半畫素移動會因相鄰等高降至 `0.00` 而誤殺），改採 **0 乘法／0 除法純整數銳利度**：`9 * best_score - sum9 >= (best_score * CoastSharpThdQ8) >> 5`（預設 `128 = 0.50`，`< 60 gates`、`0 B` SRAM）。
   - `CoastExitCount` 全域預設為 **`1`**（避免在 `1~4 ips` 高速段扣留真實恢復幀）；僅在極慢速重度雜訊情境（如 `0.1 ips`）才建議透過 CLI `--coast-exit-cnt 2~3` 開啟。
5. **輸出後處理 (`OutputPostProcessor`) 與工作流隔離**：
   - `SupJtrMode` + `HysterMode` 全保留 `Q.8` 餘數、`< 120 gates`，預設 `0 (OFF)`；消融測試統一寫入 `ablation_output\`，每次執行皆產出 `open_raw_folder.bat` 與（若啟用 CSBC）`static_bias_table.csv`。

---

## 3. 最新基準測試關鍵數據（全程 `Overflow = 0`）
- **v4 CSBC Anchor 縮減 / 生命週期建表 vs 非 CSBC 無 Flash FPN 消融（6 玻璃 × 8 方案 = 48 組 + 動態擾動自癒 7 組，全組 `Overflow = 0`；Python vs C99 `v4_MiniAnchorCold_K2_Glass` 與 `v4_Lifecycle0A_K2_Lift600_Glass` 全數 `0` 差異）**：
  - **`Full Anchor Cold K=2` (`633~769 B`)**：全 6 組玻璃最穩健全能（`Clean_1ips GRMSE 36.86 / Rad 17.52`、`Clean_0.1ips 95.44 / 24.37`、`Glass_0.005ips 102.10 / 17.16`、`Leo_4ips 861.80 / 73.92`）。
  - **`Center-1/4 Mini-Anchor Cold K=2` (`251~285 B`, `-75%` Anchor SRAM)**：解決 Stride-2 奇偶平移不對稱並配合 `2×` CLT 鬆綁後，於 `Leo_4ips` 達 `Rad 72.76 / E_close 249.04` 與 `Dirty_0.1ips` `Rad 5.14` 皆優於 Full Anchor，但在 P3950 光暈不均勻玻璃（`Clean_1ips Coast 19.9% / Clean_0.1ips Rad 297.27`）受限 FOV 中心邊緣差而退化。
  - **`Lifecycle 0A` (`123 B`, `0 B` Anchor)**：無抬鼠 0.6× 對比驟降測試（`Case B`）透過 16 幀高估 `0.75×` 自動衰減與 `sh=1` 重適應將第 2 圈 `RadRMSE` 從 `223.77 px` 大降至 **`20.53 px (-90.8%)`**、`E_close` 降至 **`78.17 px (-93.9%)`**；靜態玻璃極稀疏紋理（`0.005ips`）仍遜於多樣本 `Full Cold`。
  - **非 CSBC 對照**：`spatial_dz1/2` (`0 B`) 於乾淨玻璃原地鎖死（`GRMSE 467~512 px`）；`online_feat_iir` (`1,020~1,292 B`) 雖於高速表現佳（`Leo_4ips Rad 48.07`），但慢速 `Clean_0.1ips` 發生「微塵鬼影燒錄」導致 `GRMSE=1,156.20, Rad=241.75` 且 SRAM 成本為 CSBC 8~10 倍。
- **v3 0-mul 等向微塵強化濾波器雙戰場消融（7 濾波器 × 11 資料集共 `126` 組，L1 對齊 `L1/2^base_sh8 ∈ [8,11]`，全組 `Overflow = 0`；Python vs C99 10 組新增 Bit-True 全數 `0` 差異）**：
  - **`box2_lap8` (`3 LB, 0-mul, S18`)**：P3950 ToG `Online Cold K=2` 全面擊敗 `bandpass3x7`（`Clean_1ips` `RadRMSE 8.82 vs 17.52`、`-49.6%`；`Clean_0.1ips` `21.05 vs 24.37`；`Glass_0.005ips` `3.38 vs 17.16`、`-80.3%`；`Dirty_0.1ips` `GRMSE 15.01 vs 15.75`），且於一般鼠墊 (`13_NG / 14_NG`) 顯著壓低 `45°` 交叉偶合 `-36%`（`0.256/0.212` vs `0.400/0.338`）及 `rev_glitch -35%`（`3,919` vs `6,063`）。
  - **`bandpass3x7_r0` (`2 LB, 0-mul CSD, S20`)**：Leo 10-bit `Offline CSBC` (`Leo_2ips` `RadRMSE 41.09 vs 63.03`、`Leo_4ips` `72.05 vs 89.72`) 與 `@Certain Angle 15/16_NG` (`perp_RMSE 0.0395/0.0243`) 表現最尖銳，但受限水平消失矩導致 `|d_x/d_y| = 1.79~3.16` 及 `0.005ips` Cold Start 發散 (`RadRMSE 971.03`)。
  - **誠實負面揭露**：在 `@Certain Angle 15/16_NG` 斜紋上，`box2_saddle3` (`perp 0.0400/0.0245`) 仍略優於 `box2_lap4` (`0.0488/0.0372`) 與 `box2_lap8` (`0.0573/0.0481`)；此外 Leo `2ips/4ips` `Cold K=2` 下除 `bp3x7` 外其餘 6 核受限 `192/256` (75%) FPN 暖機閘門鎖死在 `E_close=0.00`，將由 v4 修正。
- **2D 次像素強各向異性 `@Certain Angle` 修復消融（`decomp_max Q6/Q7/Q8` vs `CLZ S9/S10/S11/S13`，4 資料集 × 10 變體 = 40 組，全程 `Overflow = 0`）**：
  - **C99 Bit-Exact 驗證**：`handoff_2602/test_subpel_2602.c` 經 MSVC `/W4 /WX`（0 warning）於 3 組編譯開關全數通過 **2,500 / 2,500 筆（含 500 筆高各向異性向量）0 差異 PASS**；`c_core` 同步新增 6 種模式後 11,000 幀 Bit-True 維持 **0 差異、Overflow = 0**。
  - **主戰場 `15_NG (@Certain Angle, 80,000 幀, box2_saddle3 4b>>5)`**：
    - 舊版 `02_orig_decomp_s8` 因 `|a5| >= min(d_x, d_y)` 過嚴誤殺，導致 `FB1D = 17,612 (22.0%)`、`perp_RMSE = 0.2044 px`、`perp_ptp = 0.8860 px`、`rev_glitch = 16,213`。
    - **`decomp_max (Q.6 / Q.7 / Q.8)`**：全數達成 **`FB1D = 0`**、方波徹底消失（`perp_RMSE = 0.0447 / 0.0381 / 0.0383 px`、`perp_ptp = 0.2443 / 0.2252 / 0.2032 px`），但 **`Q.6` 因小分母下 `1/64` 量化雜訊仍殘留高微抖動 (`rev_glitch = 16,275`, `std_dd = 0.0427`)**，需升至 **`Q.8` (`10×10` 乘)** 方能將 `rev_glitch` 壓至 `7,220` (`std_dd = 0.0348`)。
    - **降位寬 `CLZ (S9 / S10 / S11 / S13)`**：全數 **`FB1D = 0`** 且僅需 **2 次 `frac_div`**（比 `decomp_max` 省 **66.7%** 除法次數）；**`CLZ S9` (`9×9` 乘, `det S20`)** 即達 `perp_RMSE = 0.0400 px, rev_glitch = 6,865`（已全面優於 `decomp_max Q.8`）；**`CLZ S10` (`10×10` 乘, `det S22`)** 與 **`CLZ S11` (`11×11` 乘, `det S24`)** 更達 `perp_RMSE = 0.0382 / 0.0372 px`、`rev_glitch = 5,834 / 5,492`，與 `CLZ S13` (`0.0420 px, 5,546`) 與 `float_2d` (`0.0388 px`) 幾乎無異。
  - **回歸驗證（`13_NG` / `14_NG` / `Clean_Glass`, 全組 `Overflow = 0`）**：`13_NG` 與 `14_NG` 均零回歸（`CLZ S9~S13` `rev_glitch` 明顯優於 `decomp_max Q6/Q7`）；`Clean_Glass (bp3x7 8b>>5 + CSBC)` 全數定點 2D 變體高度一致（`Global_RMSE = 18.73~18.84 px`、`RadRMSE = 4.76~5.00 px`、`E_close = 8.16~10.01 px`）。
  - **架構建議**：2602 / ToG 下一代量產 RTL 建議優先採用 **`CLZ S9` (`9×9` 乘, `S20`) 或 `CLZ S10` (`10×10` 乘, `S22`)**（僅 2 次 `frac_div`、無中間飽和、全角度免疫假退避）；若硬體介面鎖死「先除後乘」架構，則應選 **`decomp_max Q.8`**（避免 `Q.6` 高頻微抖動）。
- **純 C99 `c_core` 引擎 Bit-True 對拍與 x64 `libnavi.dll` 端對端驗證（全數 `Overflow = 0`）**：
  - **Python vs C99 逐幀對拍（6 大真實場景共 `11,000` 幀）**：
    - `ToG_4b8_ColdK2_Decomp_Glass` (`2,000` 幀, 含 `SupJtr=1 + Hyster=2`)：**`0` 差異**、`avg = 11.25 µs/幀`、`MaxEvals = 14`。
    - `ToG_8b5_OfflineCSBC_CLZ_Glass` (`2,000` 幀)：**`0` 差異**、`avg = 10.67 µs/幀`。
    - `ToG_4b8_ZeroAnchorCold_K2` (`2,000` 幀)：**`0` 差異**、`avg = 10.32 µs/幀`。
    - `2602_b2s3_4b5_Decomp_LeoMP14` (`2,000` 幀, 40×40 Leo)：**`0` 差異**、`avg = 13.19 µs/幀`。
    - `StageD_AutoSurface_4b8_Glass_MP_Glass` (`1,000` 幀)：**`0` 差異**、`avg = 14.35 µs/幀`。
    - `ToG_4b8_ColdK2_Leo64x64_4ips` (`2,000` 幀, 40×40 Leo 10-bit)：**`0` 差異**、`avg = 10.15 µs/幀`。
  - **x64 Release `libnavi.dll` 端對端驗證（`37` 個純 C ABI 匯出 100% 相容）**：
    - `Triangle_QCK_LensP_1inch_45deg_5ips-2.raw` (`6,000` 幀, `@1600 CPI`)：校準 `InvertAxisX=1, InvertAxisY=1` 後，`OptmouseMode=basic` vs `tog` 完全同號且位移緊密貼合（`f=5999`: `BASIC=[-22, 8985]` vs `TOG=[15, 9158]`）。
    - `P3950_Circle_0.5inch_1rev_1ips-1.raw` (`2,347` 幀, 乾淨透明玻璃冷開機 `4b>>8 + cold K=2 @1600 CPI`)：`FitRadius = 748.56 counts`、`RadRMSE = 12.27 counts (0.195 mm)`、`E_close = 43.32 counts (0.688 mm)`。
  - **方案 B 獨立零依賴 `libnavi.dll` 驗證（`70,656 B ≈ 69 KB`，0 OpenCV，僅依賴 Windows CRT/KERNEL32，37/37 匯出名稱逐字一致）**：
    - 未修改之舊版 `optmouse-test.exe` 直接載入獨立版 `libnavi.dll` 實測：`Clean Glass` (`2,347` 幀) 與 `Triangle_QCK` (`6,000` 幀) 與方案 A DLL 逐幀輸出 **`max_abs_diff = 0`（100% 位元相等）**。
    - `verify_standalone_dll.py`（ctypes 模擬真實 Mouse App）：驗證曝光優先變亮（`expo 48->50` 後才升 `gain 0->4`）、增益優先變暗（`gain 4->0` 後才降 `expo 50->22`）、超暗與 3-Tier LoD 抬鼠、`Run -> Sleep1 -> Sleep2 -> Sleep3 -> Run` 狀態轉換與喚醒、`opm_set_cpi / opm_set_surface_filter_mode / opm_set_interpolation_mode` 熱切換全數 PASS（`Overflow = 0`）。
    - `bench_cpi_feel.py`（`Clean Glass 0.5in 1ips`, `400~8000 CPI` 跨 20× 縮放實測）：物理半徑 `FitR` 恆定 `11.880~11.883 mm`（0 累積漂移）、300 幀靜止 `StillDrift = 0 counts`；`auto_iir` 相較 `ratio_q16` 於 `400 CPI` 零延遲（`3.630`），於 `1600 / 3200 / 8000 CPI` 將高頻抖動 `NormJitter` 分別大幅壓低 **`-30% (1.089->0.764)` / `-60% (0.848->0.339)` / `-74.4% (0.750->0.192)`** 且 `E_close` 同步微幅改善。
    - `test_landing_skating.py`（電競飛燕高速落地 `Lift -> Land` 合成壓測，迴避 PixArt US 9,684,384 B2 拼貼 `3×3` 專利，全程 `Overflow = 0`）：關閉 (`off`) 於 `25~54 ips` 全部失鎖（誤差 `5.31~11.66 px/f`）；**方案 1 (`proj1d`)** 與 **方案 2 (`pyramid`)** 全 5 組均僅 **`2 幀` (`0.5 ms @4kHz`)** 精準鎖定（誤差 `0.000~0.065 px`）；**方案 3 (`sparse_probe`, 嚴格 `<= 9` 次/幀)** 全 5 組通過（水平 `8~17 幀`，極端斜向 `(9,-7)` 需 `45 幀`）。
    - **`bench_leo_skating.py`（真實 Leo `64×64 -> 40×40` 飛燕 Skating 全套 21 檔 / `320,000` 幀 / `202` 次真實 `Lift -> Land` 實測，`C:\Data\Skating_Test`）**：
      - **`off`（關閉落地捕獲）**：`Hit@+25 = 175/202 (86.6%)`、`DirOK = 181/202 (89.6%)`（`Skating_AEON` 僅 `39/53 = 73.6%`，多段反向或掉速，且於 `AEOFF-2` 失鎖區出現 `Ovf = 1`）。
      - **方案 2 (`pyramid`, 2×2 Raw 金字塔 + 3×3 細搜)**：**全場冠軍**，`Hit@+25 = 200/202 (99.0%)`（`AEOFF 94/94 = 100.0%`、`AEON 52/53 = 98.1%`）、`DirOK = 202/202 (100.0%)`、`Runaway = 0`、`Fuse = 4`、`avg = 14.9~19.5 µs/f`、**`Ovf = 0`**。
      - **方案 1 (`proj1d`, Raw ROI 1D 投影 + 5-tap 零直流零斜率高通 + NMS Top-2)**：**緊追在後**，`Hit@+25 = 199/202 (98.5%)`（`AEOFF 94/94 = 100.0%`、`AEON 51/53 = 96.2%`）、`DirOK = 202/202 (100.0%)`、`Runaway = 0`、`Fuse = 5`、`avg = 14.8~19.6 µs/f`、**`Ovf = 0`**。
      - **方案 3 (`sparse_probe`, 跨幀 X/Y 交錯稀疏試探, `<= 9` 次/幀)**：`Hit@+25 = 189/202 (93.6%)`、`DirOK = 202/202 (100.0%)`、`Runaway = 0`、`Fuse = 10`、`avg = 14.7~19.2 µs/f`、**`Ovf = 0`**（因跨幀輪詢時間較長，`Hit@+25` 略低但 100% 方向正確且零暴衝）。
      - **與舊版 `OptNavi (VelPrdMode=3)` 5 檔高難度對照**：`AEOFF-1/2/6` 雙方皆 `100%` 鎖定且總位移高度貼合（`AEOFF-1` 舊版 `(+394, -2324)` vs 我方 `(+318, -2278)`）；但在 `AEON-1`（我方 `6/6` vs 舊版 `5/6`）與 `AEON-9`（我方 `5/5` vs 舊版 `0/5`，舊版因 `VelPrdCheckAE=1` 等待 AE 穩定而延遲鎖定），我方落地鎖定速度明顯領先舊版。
- **2602 對照組（`box2_saddle3` 4-bit>>5, 無 corner, 3 LB）5 向次像素 A/B（`14_MousePad_NG` / `13_MousePad_NG`, `S26` 溢位檢查全程 `Overflow = 0`, `CorrReqBits = S16`）**：
  - **`optnavi_3x3`（2601 舊法）與 `Tier 1 (parabolic_1d_proj, 0 乘法)`**：均**無法消除方波凹凸鋸齒**（`14` 號 `std_dd = 0.0837 / 0.0777`、`13` 號 `0.1060 / 0.0971`，與 Full 2D 誤差達 `1.65 ~ 6.05 px`），證實 2D 交叉項 $a_5$ 是抹平方波的關鍵。
  - **`Tier 2 (parabolic_2d_approx, 2 步 Gauss-Seidel, 4 小乘, 中間值 S10)`**：方波徹底抑制且高頻抖動微幅優於 Tier 3（`14` 號 `std_dd = 0.0428`, `Diff vs Full 2D = 0.2022 px`；`13` 號 `std_dd = 0.0457`, `Diff = 0.7017 px`）。
  - **`Tier 3 (parabolic_2d_decomp, 3 次 S8 8×8 乘 / 加 ±63 夾限可縮為 S7 7×7 乘或 6-cycle 0 乘法)`**：**與 Full 2D 貼合度最高**（`14` 號 `std_dd = 0.0431, Diff = 0.0510 px`、`13` 號 `std_dd = 0.0483, Diff = 0.1253 px`、`Clean_1.0ips` `Glb = 18.80 vs 18.75 px`，`MaxDet <= 4,096`）。
  - **`±63` 夾限 (`S7 7×7`) 與 6-cycle 0 乘法 A/B 實測（`14_NG` / `13_NG` / `Clean_1.0ips-1`, 62,347 幀 `Overflow = 0`）**：`(A) S8 無夾限` vs `(B) S7 ±63 夾限` vs `(C) 6-cycle 移位加 0 乘法` 軌跡精度 **4 位小數完全相同**（`Clean_1.0ips` `Glb=18.80 px`、`MaxQ6: 64 -> 63`，保證 `den_q12 >= 127 > 0`），且 `(B)` 與 `(C)` **100% 位元相等（0 差異）**。`handoff_2602/` C99 參考實作經 MSVC `/W4` 編譯驗證 `CLAMP_Q6_63=0/DAMP=0`、`CLAMP=1/DAMP=0`、`CLAMP=1/DAMP=128`（含 `approx_s7`）皆為 **2,000 / 2,000 筆 0 差異 PASS**。
  - **2D 次像素 S7 位寬縮減 (`approx_s7` / `decomp S7`)、`den_q12` 阻尼與高速 1-Step Hill-Climb 消融（`ablation_output/subpel_hill_climb_ablation/`）**：
    - `A2 (approx_s7, 每步 S7 夾限 7×7->S13)` 與 `A1 (approx 原版 8×10->S16)` 在 4 大資料集 **100% 無損**（`13_NG LineRMSE=0.0357`, `Clean Glb=18.86`, `MousePad-1 Glb=4.93`），乘積實測 `<= 2,604 (S13)`；`A3 (decomp S7)` 與 `A0 (decomp S8)` **100% 位元無損**。
    - `A4 (den_damp_q12=64/128/256)`：`128` 改善 `Clean_1.0ips`（`Ec 9.96->8.60, Glb 18.80->18.74`）與 `13_NG` 直線度（`0.0572->0.0487`），但使高紋理 `Dirty_0.1ips`/`MousePad-1` 略微欠調（`MousePad Glb 6.10->6.68`），故預設維持 `0`。
    - `A5 (recenter_hill_climb)`：一般速度零副作用；高速 20~83 ips（`box2_saddle3 4b>>5`, `MaxPhysV=16.0`）於 `20/34/60/83 ips` 有效救回 `+4.7%~+8.0%` 距離並大幅降低 `FB1D`，但在 `ExtSpd_2000FPS` 與 `50ips` 因旁瓣假峰拉偏且 `MaxCorrEvals` 由 `14` 升至 `19`，故預設維持關閉（僅供選配）。
  - **0 乘 0 除 2D 位元座標逼近 (`zero_div_mul`, 獨立實驗 `ablation_output/zero_div_mul_subpel/`)**：`2-rnd/bit`（純移位加減比較，0 乘法器、0 除法器）在真實軌跡表現極佳（`14_NG`: `std_dd=0.0272, LineRMSE=0.0411 px, Diff=0.1594 px`；`13_NG`: `std_dd=0.0302, LineRMSE=0.0285 px, Diff=0.1438 px`；`Clean_1.0ips`: `Glb=18.73 px, Rad=4.92 px, Diff=0.2354 px`）；惟在極端高斜向耦合合成向量（`|a5|>=0.7*min(d_x,d_y)`）有 `±1~8 LSB` 座標下降停步誤差（2,000 筆中 `59.5%` 精確、`33.9%` `±1 LSB`、`6.6%` `>=2 LSB`），故 2602 主線仍維持數學精確的 `parabolic_2d_decomp`，`zero_div_mul (2-rnd/bit)` 列為極致低面積備選方案。
- **濾波器與 CSBC 物理假說消融實驗（Part B Exp 1~3，全程 `Overflow = 0`）**：
  - **Exp 1（`corner` 消方波 vs `3×7` 微幅波浪根因，`14`/`13` 白鼠墊 `40×40`, `fpn=none`）**：
    - `box2_saddle3` 造成極強斜向耦合 `|a5|/sqrt(d_x*d_y) = 0.514 / 0.612`；加上 4 方向 `corner`（`optnavi_ctrl`）將耦合度壓低 **6×~7.5×** 至 `0.087 / 0.081`；而 `box2_saddle3 + parabolic_2d_decomp` 雖維持 `0.513 / 0.613`，但以數學直接解 $a_5$ 使 `std_dd` 降至 `0.0431 / 0.0483`（優於 `optnavi_ctrl + optnavi_3x3` 的 `0.0620 / 0.0670`）。
    - `bandpass3x7` 直線波浪主因是結構性長寬比不對稱：`d_x / d_y = 1.338 ~ 1.385`（反觀 `b2s3` 為 `0.942 ~ 1.036`），即便切換 `8b>>5` 或 `4b>>9` 將飽和率從 `47.0%` 降至 `16.6%~18.7%`，`d_x/d_y` 仍固定於 `1.36~1.385`。
  - **Exp 2 & 3（`box2_saddle3 + CSBC` 能否取代 `bandpass3x7 + CSBC`？結論：不可取代！）**：
    - 即使做好增益對齊（`b2s3 8b>>1..2 / 4b>>4..5`）與關閉 `SharpRej (s0)`，`box2_saddle3 + CSBC` 在乾淨與慢速玻璃仍大幅落後 `bandpass3x7 + CSBC`：`0.1in_0.005ips`（`Glb 15.33~37.23` vs `7.44~14.31 px`）、`Clean_1.0ips-1`（`44.73~150.48` vs `18.80~19.00 px`）、`Clean_0.1ips-2`（`87.06~145.34` vs `67.50 px`）；在 `Leo_1.0in_4ips` 上 `b2s3 (s128)` 因四瓣旁瓣導致 `SharpRej = 5,745 (Coast = 47.9%)` 誤殺，反觀 `bp3x7` 僅 `891 (7.4%)`。
    - **Exp 3 物理實證（L1 正規化 `bp3x7/288` vs `b2s3/16`）**：`b2s3` 雖然靜態背景殘留更低（`Static_BG_Std 0.724` vs `0.959`），但連帶濾掉了微塵團塊訊號（`Moving_Dust_Std 0.950` vs `1.308`，`bp3x7` 強 **+38%~+47%**），且扣完 `B_S` 後 `bp3x7` 潔淨相關峰強度為 `b2s3` 的 **2.1×~2.4×**（`34,704` vs `16,617`）、`Peak/|NB|` 高出 **+73%**（`5.22` vs `3.01`）。**架構定論：ToG 玻璃模式不可改用 `box2_saddle3`，應維持 `bandpass3x7 + CSBC`（或雙路徑自動切換）。**
- **RTL 硬體硬化回歸（5 大資料集 9 組，全組 `Overflow = 0`、`0` 次執行期 `//` 除法、全生命週期 `MaxCorrEvals = 14 <= 14`、`MaxDet <= 66.86M < S28`）**：
  - `Clean_1.0ips`：Offline `Glb = 18.75 px`（原 `18.99`）；`AE_Step ±25%` `Glb = 20.61 px`（原 `20.63`）；PlanA `cold K=2` `Glb = 38.70 px, cos = 0.9979`；PlanB `zero_a K=2` `Glb` 由 `192.92` 大幅改善至 **`80.65 px`**（`Rad = 10.33 px`, `MaxCorrEvals = 81 -> 14`）。
  - `Dirty_0.1ips-1 (PlanA cold K=2)`：`Glb = 15.03 px, cos = 0.9501`；`Leo_1.0in_4ips (PlanA cold K=2)`：`cos` 提升至 `0.9658`（原 `0.9480`）；`14_MousePad_NG (40×40 none)`：`Glb = 7.52 px`（原 `7.53`，`SQUAL >>2` 0 溢位）。
  - **誠實揭露差異**：`Clean_0.1ips-2` 因 `CLZ S13` 與 `Q.8` 比例 ±1 LSB 差異及暖機分時化，Offline `Glb` 為 `85.12 px`（原 `69.20`），`PlanA cold K=2` 為 `176.74 px`（原 `84.03`，`cos = 0.9991`）。
- **0 NVM 方案 A (`cold, K=2`, `2.36~2.91 KB` SRAM) vs 方案 B (`zero_anchor_cold`, `1.34~1.62 KB` SRAM) A/B 實測**：
  - `Clean_1.0ips (Normal)`：方案 A `Glb = 28.52 px, Rad = 12.16 px, cos = 0.9991`（穩態峰值 `11` 次/幀）；方案 B (`n=1, K=0/2`) `Glb = 156.94 / 192.92 px, cos = 0.9982 / 0.9920`（移動後僅 `18 幀` 建表，但單筆初始表在大空洞易脫軌）。
  - `Clean_1.0ips (AE_Step ±25%)`：方案 A `Glb = 23.44 px, cos = 0.9989`；方案 B (`n=2, K=2`) `Glb = 26.91 px, cos = 0.9971`（`n=1` 仍為 `239.77 px`）。
  - `Clean_0.1ips-2`：方案 A `Glb = 84.03 px, cos = 0.9993` vs 方案 B `Glb = 166.07 ~ 521.39 px`。
  - `Dirty_0.1ips-1` / `Leo_1.0in_4ips`：方案 A `Rad = 7.45 / 52.58 px` 全面優於方案 B（`Dirty n=1` 可用 `17.34 px`，但 `n=2` 盲區暴增至 `4,755` 幀；`Leo` 方案 B `Rad = 115~195 px`）。
  - **產品生命週期驗證（方案 B 全 PASS）**：靜止 300 幀 `±1 LSB` 雜訊 `upd = 0`（零污染）；Lift / Light Sleep 保留 `123 B` `B_S` 實現 **0 延遲恢復**；Deep Sleep 清空後移動段僅 **`18 幀`（`@2kHz = 9 ms`）**重暖機；`SurfaceMode=auto` 滑鼠墊開機直接走 `desk` 0 延遲、切進玻璃才觸發一次 `INIT_CALIB`。
  - **PM 決策建議**：在 0 NVM 前提下，主力 ToG SKU **強烈建議定案方案 A（保留 1 KB `anchor_feat` + `cold` + `K=2`）**；方案 B 僅適合極低成本、對乾淨玻璃精度要求較寬鬆之 SKU。
- **Float vs Fixed Pure Cross-Correlation 1:1 對齊實測**：
  - `Clean_1.0ips-1 (csbc)`：Float vs Fixed 逐幀 `RMSE = 2.44 px`（`R=398.64` vs `398.29 px`，`Global_RMSE = 26.08` vs `26.14 px`）。
  - `14_鋸齒不對稱(白鼠墊NG) (40×40, none)`：Float vs Fixed 逐幀 `RMSE = 0.08 px`（終點 `(17.97, 6.38)` vs `(17.97, 6.44)`）。
- **Time-Sliced Online CSBC (`Burst K=0` vs `TimeSlice K=2` vs `K=1`, 全程 `Overflow = 0`)**：
  - 單幀峰值相關計算量：`90 (9+81)` → **`11 (9+2, -87.8%)`** / **`10 (9+1, -88.9%)`**。
  - `Clean_1.0ips (Normal)`：`Global_RMSE` **`22.76 -> 19.08 (K=2) / 19.81 (K=1) px`**、`cos` **`0.9994 -> 0.9999 / 1.0000`**。
  - `Clean_1.0ips (AE_Step ±25%)`：`Global_RMSE` **`26.25 -> 20.88 (K=2) / 19.94 (K=1) px`**、`cos` **`0.9984 -> 0.9998 / 0.9999`**。
  - `0.1in_Glass_0.005ips`：`Global_RMSE` `14.35 -> 18.11 (K=2) / 17.62 (K=1) px`（`cos = 0.9999`，超慢速下略有 `3.3~3.8 px` 微幅增加）。
- **Coasting Sharpness (`128, 1`) 5 組資料集 A/B 實測 (`Fixed 8b>>5 + AE=raw_sum`)**：
  - `Clean_0.1ips-2`：`RadRMSE` **`18.55 -> 15.54 px`** (**-16.2%**)、`Glb` **`78.58 -> 69.20 px`** (**-11.9%**)、`E_close` **`116.90 -> 103.09 px`**。
  - `Clean_1.0ips-1`：`E_close` **`9.10 -> 6.18 px`**、`RadRMSE` `4.99 -> 4.94 px`、`Glb` 維持 `18.99 px`（若誤開 `ExitCnt=3` 則高速 `E_close` 惡化至 `25.41 px`）。
  - `Dirty_0.1ips-1`：`RadRMSE` `7.85 -> 7.74 px`、`Glb` `13.22 -> 13.15 px`；`0.1in_0.005ips`：維持 `RadRMSE=1.03, Glb=13.74` 零退化。
  - `Leo_1.0in_4ips`：`E_close` **`366.44 -> 339.79 px`**、`RadRMSE` **`94.93 -> 88.51 px`**、`SharpRej=891`。
- **Fixed 濾波器 A/B 實測 (`Clean Glass / P3950_Circle_0.5inch_1rev_1ips-1.raw`, 全程 `Overflow = 0`)**：
  - `bandpass3x7 + csbc`（2 LineBuf）：`E_close = 6.18 px`、`RadRMSE = 4.94 px`、`Global_RMSE = 18.99 px`、`MaxFiltAcc = 13,294`。
  - `optnavi_ctrl + csbc`（5 LineBuf，`box2+saddle3+corner`）：`E_close = 85.71 px`、`RadRMSE = 21.18 px`、`Global_RMSE = 68.41 px`、`MaxFiltAcc = 668`。
  - `bandpass3x7 + none`：`E_close = 218.77 px`、`R = 171.01 px`、`Global_RMSE = 474.37 px`；`optnavi_ctrl + none`：`E_close = 224.04 px`、`R = 108.85 px`、`Global_RMSE = 464.55 px`。
  - 傳入不支援濾波器（如 `bandpass7`、`bandpass5`、`none` 無 corner）於 `FixedPointTracker.__init__` 立即拋出 `ValueError`。
- **白鼠墊 NG 序列實測 (`14_鋸齒不對稱(白鼠墊NG).raw`, `64×64 -> Leo 40×40`, `30,000` 幀)**：
  - **`3×7 + none`（Fixed 與 Float 皆已補齊觸邊重取樣）**：Fixed `recenter=2323`, `max_speed=0.322`, 終點 `(17.97, 6.44)`；Float 修復後 `recenter=2493`, `max_speed=0.309`, 終點 `(18.00, 6.44)`（修復前 Float 為 `recenter=0`, `max_speed=1.414` 劇烈毛刺）。
  - **`3×7 + CSBC + Sharp128`**：因週期性鼠墊布紋產生負偏置與寬峰，`CoastSharp=128` 誤擋 `10,356~16,953` 幀，證實 CSBC / Sharpness 僅適用於玻璃紋理。
- **ToG 低位寬玻璃量產可行性壓測（`bandpass3x7 + CSBC + parabolic_2d_decomp + AE=raw_sum`, 全程 `Overflow = 0`）**：
  - **全 9 組 Leo (`40×40`, 10-bit) 離線 CSBC**：`4b>>8` 達 **`1.000 : 1.196 : 1.426`**（`MeanRad = 78.39 px`），幾乎追平 `8b>>5`（`1.000 : 1.206 : 1.437`, `77.70 px`）；`5b>>7`（`79.01 px`）與 `6b>>6`（`76.87 px`）同樣穩定；**`4b>>9` 退化不可用**（`MeanRad = 108.29 px`, `Leo cold K=2` 無法暖機 `warm=-1`）。
  - **Stage C 線上冷開機 (`cold, K=2`)**：**`5b>>7` 精度全面封王**（`Clean_1.0ips` `23.04` vs `8b>>5` `31.35 px`、`Clean_0.1ips-2` `40.71` vs `164.23 px`、`Dirty_0.1ips-1` `13.34 px`）；**`4b>>8`** 亦全面可用且於 4/5 序列優於或持平 `8b>>5`（`Clean_1.0ips` `29.31`、`Clean_0.1ips-2` `114.06`、`Dirty_0.1ips-1` `14.82`、`Leo_4ips Rad = 51.54` vs `177.32 px`），同時省 **50% Feature SRAM、75% MAC 面積與 33% `B_S`（`41×S16 = 82 B`）**。
  - **`B_S` 壓縮至 `41 × S16 = 82 B` 驗證**：全 9 組 Leo + 5 組 Stage C（含 `AE ±25%`）中，`4b>>8` `csbc_bs_q8` 最大僅 `424`（`S10`, `+6 b` 餘裕）、`patch_cov_q8` 最大 `6,453`（`S14`）；`5b>>7` `B_S` 最大 `1,631`（`S12`, `+4 b` 餘裕），兩者皆嚴格 `0 Overflow` 可安心壓縮為 `82 B`。
  - **Stage D 解除 8-bit 寫死驗證**：8-bit 既有基準（`run_stage_d_benchmark.py`）6/6 盲測、1D 抗鋸齒（`120.20 -> 2.90 px`）與即時跨材質流（`sw=2`, `Ovf=0`）100% 位元一致；`4b>>8` 盲測於 `Clean_1.0ips` (`sw=0`)、`MousePad-1` (`sw=1@f24`) 與 `Glass->MousePad->Glass` (`sw=2@f423/823`) 全數精準零震盪，唯獨 **`Dirty_0.1ips` 極重髒污段 (`f9222..9936`) 因 `4b` 飽和壓縮動態範圍出現 1 次短暫來回切換 (`5.2%` 幀)**，此為 4-bit 飽和物理限制，若產品重視極髒玻璃不誤切，建議採 **`5b>>7`** 或於 Stage D 改採未截斷之 `max_filt_acc` 輔助判別。

---

## 4. 未解決問題與踩坑紀錄（避免重蹈覆轍）
1. **非 CSBC 路徑曾漏掉「觸邊 3×3 重取樣」的程式 Bug（Fixed 與 Float 均已修復）**：
   - 早期 `fixed_point_core.py` 與 `tracker_core.py` 的 non-CSBC 分支在峰值撞到 `3×3` 邊界時直接設次像素為 `0`，導致慢速移動於鼠墊直線產生週期性鋸齒/三角毛刺；兩端修復後純 `3×7 (fpn_mode=none)` 直線極平滑且與 Float 一致。
2. **`fixed` 模式靜默 fallback 回 `bandpass3x7` 的地雷（已移除）**：
   - 過去 `preprocess_frame_int()` 將未知濾波器默默當成 `csd_bandpass3x7_int` 執行，造成消融實驗結果假性一致；現已支援 `bandpass3x7`、`optnavi_ctrl`、`corner3x3`，其餘一律 fail-fast 拋出 `ValueError`。
3. **禁止對強紋理／週期性鼠墊套用「離線 CSBC」與「CoastSharp」**：
   - 高紋理週期白鼠墊 (`14_鋸齒不對稱`) 的離線 `B_S` 反映的是布紋週期負相關（`-48,986 ~ +11,795`, `B_S(0,0)=-21,344`）而非光學 FPN；在白鼠墊開 `CSBC` 與 `CoastSharp` 會同時遭遇 `Sat=16.6%` 與 `35.9%` 誤判滑行。鼠墊應走 `fpn_mode=none`（`3×7` 或 `4b Corner3×3`）。
4. **不可用 `box2_saddle3 + CSBC` 取代玻璃模式的 `bandpass3x7 + CSBC`**：
   - 雖然 `box2_saddle3` 每 L1 單位壓低靜態背景更多（`0.724` vs `0.959`），但其高頻對角鞍形核同時衰減 2~4 px 玻璃微塵團塊（`-27%~-32%`），並產生四瓣旁瓣使潔淨相關峰強度腰斬（`16,617` vs `34,704`）、`Peak/|NB|` 由 `5.22` 跌至 `3.01`，在乾淨玻璃與 Leo 上嚴重漂移或觸發 `47.9%` `SharpRej` 誤滑行。
5. **Stereo `Uniqueness` 與 `CoastExitCount >= 2` 的高速風險**：
   - `Uniqueness=(best-2nd)/best` 在健康半畫素點 (`f=4040`) 會歸零誤殺；`ExitCnt=3` 在 `1~4 ips` 高速玻璃會把 `Coast%` 推高至 `8.7%~15.3%` 並拉壞圓度。
6. **其餘歷史已結案紅線**：禁用 `9×9/7×7`、禁用 Kalman/Skating、禁用逐像素 Gain、禁用 `4b/6b>>5` 跑玻璃 CSBC、禁用 TL 自相關直接取代 `anchor_feat`（高估 `1.21~3.04×`）。
7. **DLL 串接實測踩坑紀錄（已修復防呆）**：
   - **X/Y 座標軸符號慣例**：`ToG_Tracker` 計算「影像紋理位移」，與舊版 `OptNavi` 輸出的「滑鼠移動方向」恰好相反；已於 `tog_config.c` 與 `cfg/tog_tracker.cfg` 預設 `InvertAxisX : 1`、`InvertAxisY : 1`，並經 `optmouse-test.exe` 6,000 幀對拍確認完全同號。
   - **舊版 `OpmCfg` 啟動參數檢核地雷**：舊版 `checkCfgParameter()` 要求 `ValidRegion` 寬高 `> 0`（P3950 寫 `0 0 36 36`，Leo 寫 `12 12 40 40`）且 `AlignMarginOutUB <= 63`（舊版程式碼預設值竟大於 63）；已於 `cfg/optmouse_tog_sample.cfg` 明確寫入 `AlignMarginInUB/LB` 與 `AlignMarginOutUB/LB` 防止 `optmouse_open()` 失敗。
   - **`C:\git` 舊碼保密與本機備份**：`C:\git` 原指向內網舊倉且具公司保密宣告，嚴禁納入公開 GitHub；已於 `C:\git` 本機保存 `backup/momentum-before-tog` (`57fc003`) 並於 `feat/tog-hook` (`fe500d4`) 僅留 100 行純轉發膠水。
8. **真實 Leo Skating 踩坑與物理根因（已全數修復驗證）**：
   - **`box2_saddle3` 不可直接做 1D 投影（Telescoping Collapse）**：初版 `proj1d` 對濾波後 `box2_saddle3`（`∂²I/∂x∂y` 鞍點算子）做欄/列加總，數學上內部紋理正負相消僅剩上下邊界暗角雜訊，加上未做 NMS 與 50% 重疊下限，導致 `skating_a` (`+9,841 px`) 與 `AEOFF-1` (`-19,675 px`) 鎖死在 `±20 px/f` 暴衝。改為對**原始 ROI (`prev_raw` vs `raw_ptr`)** 做 1D 投影 + 5-tap 零直流零斜率高通（`2p[i]-p[i-2]-p[i+2]`）+ NMS Top-2 + `>=50%` 重疊保護後，暴衝徹底歸零（`Hit@+25 = 199/202`）。
   - **Non-CSBC 路徑缺乏失鎖熔斷導致單次誤鎖一路暴衝**：加入 3×3 局部尖峰度（`cnt9*best - sum9 >= best`）、非原點須勝過 `(0,0)` 及追蹤期 2 幀相關度崩潰（`best_score * 8 < auto_var`）熔斷重捕（僅 `LandingPredMode != off` 啟用，不影響離線 0 差異 Bit-True），全 21 檔 202 次飛燕皆達 `Runaway = 0, DirOK = 100%`。
   - **真實 Leo 抬鼠亮度特性**：Leo 懸空時 `yMean8 ≈ 30~42`（非 `< 8` 的全黑），故實機抬鼠判定必須啟用 `LiftMode : 3`（依賴 `yMax - yMean` 對比跳變與遠近區梯度，不可只靠 `SuperLow`）；`tog_lift.c` 亦已補齊預設 `AeZoneFar` 對 `40×40` ROI 的自動貼齊。
9. **舊版 `parabolic_2d_decomp` 的 `|a5| >= min(d_x, d_y)` 假退避地雷與 `decomp_max Q.6` 微抖動**：
   - 在強各向異性特定角度（`15_NG`, $\lambda_1/\lambda_2 > 5.83$）下，舊版 `decomp` 會將合法 2D 橢圓峰大規模誤殺退回 1D（`FB1D = 22.0%`）產生方波；改採 `decomp_max` 可將 `FB1D` 歸零，但 `Q.6` 位寬在小分母下仍殘留 `rev_glitch = 16,275` 高頻微抖動，故 `decomp_max` 至少需 `Q.8`，或直接改採 `CLZ S9 / S10`（僅 2 次 `frac_div` 且微抖動最低）。
10. **10-bit Leo 高速 `Cold K=2` `obs00 < 0.75 * min_var` 暖機鎖死與 Mini-Anchor Stride-2 奇偶對稱地雷（v3/v4 釐清）**：
    - `Mini-Anchor` 若採 Stride-2 `[0::2, 0::2]` 下採樣，奇數平移 `(+dx, +dy)` 與 `(-dx, -dy)` 會配對到互不重疊的偶→奇與奇→偶像素集合，破壞中心反對稱相消；改為 Center-1/4 連續區塊並放大 2 倍 CLT 門檻可解鎖 `Leo_4ips`，但需注意 Center-1/4 在強邊緣暗角鏡頭（P3950）下的空間光暈落差。

---

## 5. 下一步行動清單（Next Steps）
1. **推進 Release v5（Power Saving `Run0..3 + HoldOn + Sleep1..3` CSBC 1-Point 喚醒 + 全場景 Skating 碰撞自癒 + 一鍵總回歸套件 + IC 交接架構總結）**：
   - 補強 `tog_power.h/.c` 動態降頻與單點 CSBC 喚醒（徹底消滅玻璃 Sleep-Lock）、升級 `tog_tracker.c` CSBC/非 CSBC 全場景高速碰撞自癒並移植 `landing_pred_mode` 至 Python 通過 C99 Bit-True、建立 `run_regression_suite.py`、撰寫 `reports/v5_power_skating_ic_latest/v5_power_skating_ic_report.md` 與最終 `HANDOFF.md` Commit/Hash 總索引並推送至 `origin/main`。
