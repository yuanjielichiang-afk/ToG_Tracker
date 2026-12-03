# ToG_Tracker 專案交接文件 (Session Handoff)

> 本文件遵循 [`交接規範.md`](交接規範.md) 撰寫，供跨環境或新對話快速無縫接手開發。專案規範亦已固化於 [`AGENTS.md`](AGENTS.md) 與 [`.agents/skills/tog-handoff/SKILL.md`](.agents/skills/tog-handoff/SKILL.md)。

---

## 1. 目前階段與最新 Git Commit
- **當前進度**：**Stage A ~ Stage E + Leo 64×64 自動識別 + Coasting 銳利度防呆 (`Peak-to-Mean Sharpness`) + 消融隔離工作流已全數驗證通過（全程 `0 Overflow`）**。
- **基準 Commit**：基於 `0220203`（本次將自動提交 `AGENTS.md`、`.agents/skills/tog-handoff/SKILL.md`、`cfg/tog_tracker.cfg`、`fixed_point_core.py`、`run_normal_mode.py`、`run_ablation.bat` 與本 `HANDOFF.md` 至 `origin/main`）。
- **核心交付檔案**：
  - [`AGENTS.md`](AGENTS.md) 與 [`.agents/skills/tog-handoff/SKILL.md`](.agents/skills/tog-handoff/SKILL.md)：常駐開發／彙報規則，及驗證改善後自動更新 Handoff + 推送 GitHub 的標準流程。
  - [`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg)：唯一權威設定檔（已支援第 0 區 `NumericMode`、`FpnMode`、`PredictorMode`，與 `CoastSharpThdQ8 : 128` / `CoastExitCount : 1` 全域最佳預設）。
  - [`fixed_point_core.py`](fixed_point_core.py)：Bit-True 純整數引擎（含 `Peak-to-Mean Sharpness` 0 除法 Coasting 防呆、非 CSBC 路徑觸邊 `3×3` 重取樣修復、`OutputPostProcessor`、`CSBC` 與 `Stage D` 切換）。
  - [`run_normal_mode.py`](run_normal_mode.py)：支援 `--out-root`（消融目錄隔離）、`64×64 = Leo (12,12,40,40)` 自動 ROI、自動產出 `open_raw_folder.bat`、`static_bias_table.csv` 與 `runs_index.csv` (`raw_path`)。
  - [`run_ablation.bat`](run_ablation.bat)：一鍵執行 `fpn / filter / numeric / stagec / coast / postproc / surface / all` 七大軸線消融實驗（固定輸出至 `ablation_output\`）。

---

## 2. 已定案的架構與關鍵參數（不可隨意更動）
1. **Sensor 自動識別與 ROI 規則**：
   - **凡 `64×64` RAW 即視為 Leo Sensor**（無須判斷檔名/路徑是否含 `fams`、`leo` 或 `mousepad`），未覆寫 `--roi` 時自動裁切中央 **`40×40` (`ValidRegion : 12 12 40 40`)**，濾波有效區 `38×34`（Ref SRAM `1,292 B`）；P3950 為 `36×36`（`ValidRegion : 0 0 0 0`，Ref SRAM `1,020 B`）。
2. **雙路徑共用單級濾波器（僅 2 條 Line Buffer，0 硬件乘法器）**：
   - **玻璃路徑**：CSD `bandpass3x7` 扁長方形零均值核（輸出 `8b>>5` `S8`）；**桌面／重複條紋路徑**：OptNavi `4-Corner 3×3`（`4b>>2` `S4`，0 B FPN SRAM）。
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
- **Coasting Sharpness (`128, 1`) 5 組資料集 A/B 實測 (`Fixed 8b>>5 + AE=raw_sum`)**：
  - `Clean_0.1ips-2`：`RadRMSE` **`18.55 -> 15.54 px`** (**-16.2%**)、`Glb` **`78.58 -> 69.20 px`** (**-11.9%**)、`E_close` **`116.90 -> 103.09 px`**。
  - `Clean_1.0ips-1`：`E_close` **`9.10 -> 6.18 px`**、`RadRMSE` `4.99 -> 4.94 px`、`Glb` 維持 `18.99 px`（若誤開 `ExitCnt=3` 則高速 `E_close` 惡化至 `25.41 px`）。
  - `Dirty_0.1ips-1`：`RadRMSE` `7.85 -> 7.74 px`、`Glb` `13.22 -> 13.15 px`；`0.1in_0.005ips`：維持 `RadRMSE=1.03, Glb=13.74` 零退化。
  - `Leo_1.0in_4ips`：`E_close` **`366.44 -> 339.79 px`**、`RadRMSE` **`94.93 -> 88.51 px`**、`SharpRej=891`。
- **白鼠墊 NG 序列實測 (`14_鋸齒不對稱(白鼠墊NG).raw`, `64×64 -> Leo 40×40`, `30,000` 幀)**：
  - **`3×7 + none`（修復觸邊重取樣後）**：`recenter=2323`、`TL=0.0%`、`max_speed=0.322 px/frame`、直線極度平滑無鋸齒（修復前為 `recenter=0`、`max_speed=1.414` 三角毛刺）。
  - **`3×7 + CSBC + Sharp128`**：因週期性鼠墊布紋產生負偏置 `B_S(0,0)=-21,344` 與雙峰平坦紋理，`CoastSharp=128` 誤擋 `10,768` 幀（`TL=35.9%`、`max_speed=1.390`），證實 CSBC / Sharpness 僅適用於玻璃紋理。
- **既有黃金基準**：Leo 9 組半徑線性度 `1.000 : 1.203 : 1.424`（`Ovf=0`）；Stage E `SupJtr+Hys2` 靜止 `223/300 -> 0/300 (Drift=0)`、動態反向毛刺 `-83.5% ~ -97.4%`。

---

## 4. 未解決問題與踩坑紀錄（避免重蹈覆轍）
1. **非 CSBC 路徑曾漏掉「觸邊 3×3 重取樣」的程式 Bug（已修復）**：
   - 早期 `fixed_point_core.py` 的 `else`（`none`/桌面無 CSBC 分支）在峰值撞到 `3×3` 邊界時直接設 `sx=0, sy=0`，導致小幅度移動於鼠墊直線產生週期性鋸齒/三角毛刺；修復後純 `3×7 (fpn_mode=none)` 直線極平滑且完全不需 CSBC。
2. **禁止對強紋理／週期性鼠墊套用「離線 CSBC」與「CoastSharp」**：
   - 高紋理週期白鼠墊 (`14_鋸齒不對稱`) 的離線 `B_S` 反映的是布紋週期負相關（`-48,986 ~ +11,795`, `B_S(0,0)=-21,344`）而非光學 FPN；在白鼠墊開 `CSBC` 與 `CoastSharp` 會同時遭遇 `Sat=16.6%` 與 `35.9%` 誤判滑行。鼠墊應走 `fpn_mode=none`（`3×7` 或 `4b Corner3×3`）。
3. **Stereo `Uniqueness` 與 `CoastExitCount >= 2` 的高速風險**：
   - `Uniqueness=(best-2nd)/best` 在健康半畫素點 (`f=4040`) 會歸零誤殺；`ExitCnt=3` 在 `1~4 ips` 高速玻璃會把 `Coast%` 推高至 `8.7%~15.3%` 並拉壞圓度。
4. **其餘歷史已結案紅線**：禁用 `9×9/7×7`、禁用 Kalman/Skating、禁用逐像素 Gain、禁用 `4b/6b>>5` 跑玻璃 CSBC、禁用 TL 自相關直接取代 `anchor_feat`（高估 `1.21~3.04×`）。

---

## 5. 下一步行動清單（Next Steps）
1. **驗證 `3×7` 不對稱核 + 低位寬 (`7b>>6` / 動態 `AlignShiftMode`) 在週期鼠墊與 Leo 上的通用性**：針對 `14_鋸齒不對稱(白鼠墊NG).raw`（目前 `8b>>5` 飽和高達 `16.6%`）與其他 SAWTOOTH / 城牆條紋 RAW 測試集，比較 `3×7 (7b>>6)` vs `box2+saddle3` vs `4b Corner3×3`，釐清 `3×7` 能否在免 4 組 Corner 卷積下穩定消除所有週期條紋鋸齒。
2. **評估「零 Anchor SRAM」雙 SKU 策略**：對比僅用 `NVM 82B Seed + AE Scalar`（`1,287 B`）在長期曝光漂移下的邊界。
3. **RTL / ASIC Verilog 實作對接**：依 [`reports/stage_d_latest/rtl_handoff_spec.json`](reports/stage_d_latest/rtl_handoff_spec.json) 與 [`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg) 匯出逐幀位元向量做 RTL testbench bit-true 比對。
