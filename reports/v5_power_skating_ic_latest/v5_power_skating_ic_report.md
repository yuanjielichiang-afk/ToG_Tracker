# ToG_Tracker Release v5 技術報告：CSBC 智慧功耗喚醒、全場景高速飛燕防抖、端到端回歸驗證與 2601/2602/ToG IC 完整交接規範

> **版本里程碑**：`v1 (7803f35)` → `v2 (33bffe1)` → `v3 (5c2e2bf)` → `v4 (7ac4b02)` → **`v5 (Final Release)`**  
> **實測資料產出**：[`v5_power_benchmark.csv`](v5_power_benchmark.csv)、[`v5_skating_benchmark.csv`](v5_skating_benchmark.csv)、[`v5_power_sleep_wakeup.png`](v5_power_sleep_wakeup.png)、[`v5_skating_fullscene.png`](v5_skating_fullscene.png)  
> **核心程式交付**：[`tog_power.h`](../../c_core/standalone_dll/include/tog_power.h)、[`tog_power.c`](../../c_core/standalone_dll/src/tog_power.c)、[`tog_opm_exports.c`](../../c_core/standalone_dll/src/tog_opm_exports.c)、[`tog_tracker.c`](../../c_core/src/tog_tracker.c)、[`tog_bridge.c`](../../c_core/src/tog_bridge.c)、[`fixed_point_core.py`](../../fixed_point_core.py)、[`run_regression_suite.py`](../../run_regression_suite.py)、[`run_v5_power_and_skating_benchmark.py`](../../run_v5_power_and_skating_benchmark.py)

---

## 1. 多段智慧功耗控制 (`Run0..3` + `HoldOn`) 與破除玻璃休眠鎖死 (`Glass Sleep-Lock`)

### 1.1 物理現象與問題成因：為什麼傳統相似性喚醒會在玻璃上「睡死」？
在傳統滑鼠（或純鼠墊模式）的休眠喚醒邏輯中，感測器在 `Sleep1 / Sleep2 / Sleep3` 週期醒來取樣時，只需檢查零位移互相關比率：
$$\frac{R_{\text{cov}}(0,0)}{\min(\sigma_{\text{sleep\_ref}}^2,\ \sigma_{\text{cur}}^2)} < 0.75$$
只要相關度掉破 `75%`，即可判定「滑鼠移動了」而喚醒。但在 **ToG 透明乾淨玻璃** 下，此條件會發生嚴重物理失效（**Glass Sleep-Lock**）：
1. 乾淨玻璃的動態光學紋理極弱，特徵圖 `cur_feat` 中約 **`78% ~ 88%` 的總能量來自靜態光學固定雜訊 `FPN`（$B_S(0,0)$）**。
2. 即使使用者在乾淨玻璃上以 `1.6 px/f` 真正推動滑鼠，使僅佔 `12% ~ 22%` 變異數的玻璃微紋理完全去相關，總相關比率 $R_{\text{cov}}(0,0) / \min\sigma^2$ 仍會被固定不動的 `FPN` 撐在 **`0.776 ~ 0.88`**（本實驗實測最小值 **`0.776 >= 0.75`**），永遠無法跌破 `0.75` 門檻，導致滑鼠完全無法從休眠醒來。
3. 此外，若 `OnlineCsbcMode = cold` 剛開機或深睡清空後尚未完成第 1 筆有效建表（`has_bs_table && !bs_valid && csbc_updates == 0`）就允許 `HoldOn` 降頻進入 `Run3 (div 8)`，會使暖機幀率被稀釋 `8×` 而卡在 `upd = 0`；因此本版強制在 **CSBC 建表期間鎖定全速 `Run0 (div 1)`**，僅在 `DynamicFpsEnable : 1` 且 `bs_valid` 確立後啟動多階降頻。

### 1.2 ToG 多段升降頻與 CSBC-Aware 1-Point 喚醒架構

```mermaid
stateDiagram-v2
    [*] --> RUN_0 : Power-On / Wake
    state "Active Dynamic Scaling (DynamicFpsEnable=1)" as RUN {
        RUN_0: RUN_0 (div 1, >= 1.0 px/f)
        RUN_1: RUN_1 (div 2, >= 0.25 px/f)
        RUN_2: RUN_2 (div 4, >= 1/16 px/f)
        RUN_3: RUN_3 (div 8, < 1/16 px/f)
        RUN_0 --> RUN_1 : HoldOnMs (40ms) hysteresis
        RUN_1 --> RUN_2 : HoldOnMs hysteresis
        RUN_2 --> RUN_3 : HoldOnMs hysteresis
        RUN_3 --> RUN_0 : Immediate 0-lag upshift
        RUN_2 --> RUN_0 : Immediate upshift
        RUN_1 --> RUN_0 : Immediate upshift
    }
    RUN_3 --> SLEEP1 : still >= Sleep1Ms (Capture 128B raw grid + sync ref_feat)
    SLEEP1 --> SLEEP2 : still >= Sleep2Ms (Poll div 16 -> div 64)
    SLEEP2 --> SLEEP3 : still >= Sleep3Ms (Poll div 64 -> div 256)
    SLEEP1 --> RUN_0 : 64-pt SAD or CSBC 1-pt decorr/dust (Retention B_S 0ms track)
    SLEEP2 --> RUN_0 : 64-pt SAD or CSBC 1-pt decorr/dust (Retention B_S 0ms track)
    SLEEP3 --> RUN_0 : DeepWake (Retention if DeepClearBs=0, else Cold re-warmup)
```

在每次休眠喚醒取樣（僅執行 **1 次 `(0,0)` 相關計算** + **64 點降採樣 `SAD`**，不掃描 `3×3` 且不更動 `KF / CSBC` 狀態）時，只要滿足下列任一純整數準則即刻喚醒至 `RUN_0`：
1. **64-pt Raw SAD 準則**：對 `8×8` 均勻採樣點計算平均絕對差 `sad_q4 >= SleepWakeSadQ4`（0 乘法器，偵測大對比/灰塵/抬放變化）。
2. **CSBC-Aware 1-Point `(0,0)` 去相關準則**：顯式扣除靜態 `B_S(0,0)` 後計算超額訊號門檻：
   $$\text{decorr}_{Q8} = \min(\sigma_{\text{ref}}^2,\ \sigma_{\text{cur}}^2) - R_{\text{cov}}(0,0) > \max\Big(\text{SleepWakeDecorrQ8},\ \max(2\cdot\text{th\_coast\_var},\ \frac{\max(0,\sigma_{\text{ref}}^2 - B_S(0,0))}{8})\Big)$$
   物理上直接消去靜態 `FPN` 直流基底，同時以 `2 * th_coast_var` 為噪音下界防止靜止熱雜訊誤醒。
3. **新生微塵突入準則**：休眠期間若有新灰塵飄入視野，超額變異數突增 `(cur_var - B_S(0,0)) > excess_ref + max(2*th_coast_var, decorr_floor)` 且超過 `3*th_coast_var` 即立刻喚醒。

### 1.3 Part A 實測數據：玻璃休眠喚醒與算力節省（`P3950 Clean_Glass` 實測光譜序列，1000 FPS，1,720 幀）

> 測試條件：於 `Sleep2` 進入後第 `650..750` 幀施加無灰塵純乾淨玻璃微移動（`1.6 px/f`），並於長靜止進入 `Sleep3` (`div=256`) 後於 `1380..1720` 幀施加恢復滑動（全數由 Standalone Zero-OpenCV `libnavi.dll` 實測，詳見 [`v5_power_benchmark.csv`](v5_power_benchmark.csv)）。

| 功耗控制策略 | `TotalF` | `ActiveSteps` | `SleepPolls` | `SkippedF` | `EstCorrEvals` | `Saving%` | `FalseWake` | `GlassWoke` | `GlassWakeLat` | `DeepWakeLat` | `DecorrWakes` | `Overflow` |
|---|---:|---:|---:|---:|---:|---:|---:| :---: |---:|---:|---:|---:|
| `Naive Similarity (<0.75)` | 1720 | 1720 | 300 | 0 | 19,780.0 | 0.0% | 0 | **False (LOCK)** | -1 f | LOCKED | 0 | **0** |
| `Always-Run (SleepEnable=0)` | 1720 | 1720 | 0 | 0 | 19,780.0 | 0.0% | 0 | True | 0 f | 0 f | 0 | **0** |
| `ToG Dynamic Run0..3+1pt (Retention)` | 1720 | **559** | **23** | **1,135** | **6,451.5** | **67.4%** | **0** | **True** | **54 f** | **156 f** | **3** | **0** |
| `ToG Dynamic Run0..3+1pt (DeepClearBs=1)` | 1720 | 560 | 23 | 1,134 | 6,463.0 | 67.3% | **0** | **True** | 54 f | 156 f | 3 | **0** |

**欄位圖例與判斷方向**：
- `ActiveSteps`（越低越省電）：完整執行 `3×3` 搜尋之活躍幀數；平均每幀約 `11.5` 次相關計算。
- `SleepPolls` / `SkippedF`：休眠期 `1-pt` 喚醒探測次數（每次僅 `1` 次相關，比完整追蹤省 `91.3%`）與完全跳過不運算幀數。
- `EstCorrEvals` / `Saving%`（`EstCorrEvals` 越小越好、`Saving%` 越大越好）：總等效相關運算次數與節省比例。
- `FalseWake`（越小越好，必須為 `0`）：完全靜止期間（`500..650` 幀）誤喚醒次數。
- `GlassWoke` / `GlassWakeLat`（必須為 `True`）：純乾淨玻璃移動是否成功打破 **Sleep-Lock** 與喚醒延遲（幀數）。
- `Overflow`：定點溢位次數（必須為 `0`）。

**硬體實作代價與誠實邊界揭露**：
- **硬體代價**：新增 `128 B` 暫存器（`sleep_ref_raw_sub[64]` int16）＋ `8 B` 狀態計數器與比對器（`< 180 gates`、`0` 乘法器、`0` 除法器），無任何額外 Line Buffer。
- **誠實邊界揭露**：
  1. `GlassWakeLat = 54 f` 與 `DeepWakeLat = 156 f` 源自 **`Sleep2 (div=64)` 與 `Sleep3 (div=256)` 降頻採樣間隔量子化誤差**（下一次取樣輪詢正好落在動作開始後 `54 ms` / `156 ms`），取樣當幀即以 `decorr` 立刻喚醒。若電競 SKU 要求 `< 10 ms` 深睡喚醒反應，可透過縮短 `Sleep2/3` 時鐘分頻達成，代價為待機功耗微幅上升。
  2. `DeepClearBs = 1` 會於 `Sleep3` 醒來時強制清空 `123 B B_S` 表；在完全無灰塵的乾淨玻璃上醒來後將退回 `COLD_WARMUP` 盲區直到遇到微塵去相關為止，故量產預設強烈建議維持 **`DeepSleepClearBs : 0`（Retention Flip-Flop 保留 `123 B B_S`）**。

![Part A Multi-Stage Power & CSBC-Aware Glass Wakeup](v5_power_sleep_wakeup.png)

---

## 2. 全場景高速飛燕防抖 (`Full-Scene Skating`：桌面 + 玻璃 + 空中突變)

### 2.1 物理現象與演算法補強
舊版高機動落地捕獲器僅覆蓋「經由 `LoD` 抬鼠後落地（`Lift -> Land`）的桌面非 CSBC 路徑」，且若在無抬鼠觸發的「空中急煞反向（Mid-Flight Reversal）」發生失鎖，`loss_reacq` 直接清零 `vx/vy` 而未記憶急煞前速度向量供 `sparse_probe` 優先試探。本版將防抖防護網補全至 **全場景**：
1. **Non-CSBC 桌面路徑**：於 `loss_reacq` 清零 `vx_q8/vy_q8` **前** 先行呼叫 `tog_landing_on_lift(&t->landing, t->vx_q8, t->vy_q8)` 保存急煞前主方向，使 `sparse_probe` 第 2~3 個探針即可命中反向軌跡。
2. **CSBC 玻璃路徑**：增設「高微塵能量 + 高速失鎖」雙重保險絲（`!raw_energy_ok && cur_var_q8 >= 2 * th_kf_var_q8 && (|vx_q8|>512 || |vy_q8|>512)` 連續 `2` 幀），精準區分「正常乾淨玻璃無紋理慣性滑行（低 `cur_var_q8`，不可中斷）」與「玻璃有灰塵但高速急彎甩出 `3×3` 視窗（立即重捕獲）」。
3. **Python RTL Model & 1:1 Schema 完全對齊**：將 `FixedPointLandingAcq`（Plan 1/2/3 + `loss_reacq`）100% Bit-Exact 移植至 [`fixed_point_core.py`](../../fixed_point_core.py)，並將 5 個 `Landing*` 參數升級納入 `CANONICAL_CFG_KEYS`（共 **`46` 個 1:1 CLI<->cfg 核心鍵**）與 [`run_normal_mode.py`](../../run_normal_mode.py) `--landing-*` 旗標。

```mermaid
flowchart TD
    A["Normal 3x3 Tracking (CSBC Glass or Non-CSBC Desk)"] --> B{"LandingPredMode != off?"}
    B -- No --> A
    B -- Yes --> C{"LoD Lift -> Land?"}
    C -- Yes --> D["on_lift(): save pre_lift_vx/vy, arm IDLE->ARMED"]
    C -- No --> E{"Mid-Flight Loss 2 frames? (Desk: corr_lost & fast_vel | Glass: !energy_ok & dust>=2x & fast_vel)"}
    E -- Yes --> F["_trigger_loss_reacq(): preserve pre-loss vel -> ACQUIRING"]
    D --> G["ACQUIRING Engine: Plan1 proj1d / Plan2 pyramid / Plan3 sparse_probe (eff_r = min(16, csbc_L, geom/2))"]
    F --> G
    G --> H{"confirm_cnt >= 2 & sharpness & sim_thd_q6 >= 22?"}
    H -- Yes --> I["Seed vx_q8, vy_q8 -> Instant Normal 3x3 Lock"]
    H -- Timeout --> J["Reset vel=0, fallback Normal 3x3"]
```

### 2.2 Part B 合成全場景對照實測（桌面 `Lift-Land / Mid-Flight Reversal` 與玻璃 `CSBC L=4`）

| 測試場景 (`Scenario`) | `Mode` | `Trigs` | `Locks` | `Timeouts` | `Reacq` | `LockF` | `PostVelRMSE (px/f)` | `GT Disp (px)` | `DispErr (px)` | `Overflow` |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `Desk_LiftLand (8,-5)` | `off` | 0 | 0 | 0 | 0 | 0 | 10.908 | 471.70 | 522.09 | 0 |
| `Desk_LiftLand (8,-5)` | `proj1d` | 1 | 1 | 0 | 0 | 3 | **0.012** | 471.70 | 37.65 | **0** |
| `Desk_LiftLand (8,-5)` | **`pyramid`** | 1 | 1 | 0 | 0 | **2** | **0.012** | 471.70 | **28.22** | **0** |
| `Desk_LiftLand (8,-5)` | `sparse_probe` | 1 | 1 | 0 | 0 | 31 | 6.844 | 471.70 | 301.85 | 0 |
| `Desk_MidFlight_Rev (7,4)` | `off` | 0 | 0 | 0 | 0 | 0 | 5.129 | 362.80 | 229.98 | 0 |
| `Desk_MidFlight_Rev (7,4)` | **`proj1d / pyramid`** | 2 | 2 | 0 | **2** | **2** | **0.005** | 362.80 | **40.46** | **0** |
| `Desk_MidFlight_Rev (7,4)` | `sparse_probe` | 1 | 1 | 0 | 1 | 32 | **0.005** | 362.80 | 72.53 | 0 |
| `GlassCSBC_LiftLand (4,-2)` | `off` | 0 | 0 | 0 | 0 | 0 | 7.366 | 223.61 | 332.90 | 0 |
| `GlassCSBC_LiftLand (4,-2)` | **`proj1d`** | 1 | 1 | 0 | 0 | **3** | **0.000** | 223.61 | **17.89** | **0** |
| `GlassCSBC_LiftLand (4,-2)` | `pyramid` | 1 | 1 | 0 | 0 | 7 | **0.000** | 223.61 | 35.78 | 0 |
| `GlassCSBC_LiftLand (4,-2)` | `sparse_probe` | 1 | 1 | 0 | 0 | 5 | **0.000** | 223.61 | 26.83 | 0 |
| `GlassCSBC_MidRev (3,2)` | `off` | 0 | 0 | 0 | 0 | 0 | 8.155 | 162.25 | 356.88 | 0 |
| `GlassCSBC_MidRev (3,2)` | **`proj1d`** | 1 | 1 | 0 | **1** | **2** | **0.000** | 162.25 | **17.39** | **0** |
| `GlassCSBC_MidRev (3,2)` | `pyramid` | 1 | 1 | 0 | 1 | 22 | 2.199 | 162.25 | 95.13 | 0 |
| `GlassCSBC_MidRev (3,2)` | `sparse_probe` | 1 | 1 | 0 | **1** | **4** | **0.000** | 162.25 | 24.60 | 0 |
| **`GlassCSBC_Stress (7,0 > L=4)`** | `off / pyr / proj / sp` | 0~2 | 0~2 | **0~1** | 0~1 | 0~15 | **5.512 ~ 10.160** | 350.00 | **369.1 ~ 465.4** | 0 |

### 2.3 真實硬體 `C:\Data\Skating_Test`（Leo 64×64 實拍 21 檔 / 202 次 Lift-Land 實測）

| `LandingPredMode` | `Hit@+25 (202 segs)` | `DirOK` | `Runaway` | `FuseTriggers` | `AvgTime (us/f)` | `Overflow` |
|---|---:|---:|---:|---:|---:|---:|
| `off` (Baseline 3×3) | 135 / 202 (`66.8%`) | 168 / 202 (`83.2%`) | 0 | 0 | 17.1 | 0 |
| **`proj1d` (Plan 1)** | **193 / 202 (`95.5%`)** | **202 / 202 (`100.0%`)** | **0** | **24** | **16.6** | **0** |
| **`pyramid` (Plan 2)** | **193 / 202 (`95.5%`)** | **202 / 202 (`100.0%`)** | **0** | **24** | 16.9 | **0** |
| `sparse_probe` (Plan 3, `<=9 evals/f`) | 160 / 202 (`79.2%`) | 201 / 202 (`99.5%`) | 0 | 18 | **16.3** | **0** |

**欄位圖例、硬體代價與誠實邊界揭露**：
- `Hit@+25`（越大越好）：落地後第 25 幀內成功追蹤到與 Full-Search GT 一致（誤差 `<= max(1.5px, 25%)`）之比例。在 `Skating_AEOFF` 8 檔 94 次落地中，`proj1d` 與 `pyramid` 皆達 **`94/94 (100.0%)`**。
- `LockF` / `PostVelRMSE` / `DispErr`（皆越小越好）：鎖定所需幀數、鎖定穩定後速度均方根誤差、總位移誤差。
- **誠實物理邊界揭露 (`GlassCSBC_Stress_7_0_GtLag4`)**：因為玻璃模式下 `CSBC 9×9` 靜態偏置表僅涵蓋 `[-4, +4]` (`L=4`)，當單幀位移達到 `7.0 px/f (> L=4)` 時，`eff_r` 被限制於 `4` 像素，故 **`pyramid` 發生 Timeout、`proj1d / sparse_probe` 落入次級相關峰值（`VelRMSE ~ 9.9~10.2 px/f`）**；若未來玻璃 SKU 需支援超過 `4 px/f`（`>20 ips @ 2kHz`）的高速飛燕重鎖，必須擴充 CSBC 表半徑至 `L=8` 或在粗搜階段切換 `bp3x7_r0` 免查表粗鎖定。

![Part B Full-Scene Skating Recovery](v5_skating_fullscene.png)

---

## 3. US 9,684,384 B2 高速落地專利迴避分析表

| 比較維度 | PixArt **US 9,684,384 B2** (對照專利特徵) | Plan 1: **`proj1d`** (ToG 原創) | Plan 2: **`pyramid`** (ToG 原創) | Plan 3: **`sparse_probe`** (ToG 原創) |
|---|---|---|---|---|
| **參考幀結構** | 強制採集連續 **2×2 / 3×3 多幀影像拼貼**成大型 Mega-Reference Frame | **單幀 Raw ROI 橫縱雙 1D 投影**（純加法＋5-tap 零斜率高通） | **單幀 2×2 Raw 降採樣金字塔**（16×16/18×18 特徵圖，無拼貼） | 單幀 `ref_feat` + **歷史 `pre_lift_vx/vy`** 暫存器 (`8 B`) |
| **搜尋機制** | 在拼貼後的大尺寸複合參考圖上做大範圍 2D 相關 | Dual 1D 相關找 Top-2 峰值 ＋ 僅驗 Top-2×2 ＋ `3×3` 細搜 | 降採樣 2D 粗搜（僅 1/4 面積，面積縮 `16×`）＋ 原解析度 `3×3` | **確定性交錯螺旋探針**（每幀嚴格 `<= 9` 次相關評估） |
| **額外 SRAM 成本** | 高（大於 `4×~9×` ROI 拼接記憶體） | **~160 B**（1D 投影向量暫存 ＋ Raw ROI 複製或特徵投影） | **~1 KB**（2×2 降採樣特徵 ＋ 暫存 `prev_raw`） | **0 B** 影像 SRAM（複用現有 `3×3` 相關引擎，僅 `+8 B` 暫存） |
| **真實 Leo 202 段鎖定率** | — | **`95.5%` (`DirOK 100%`)** | **`95.5%` (`DirOK 100%`)** | `79.2%` (`DirOK 99.5%`) |
| **專利迴避關鍵** | **無任何跨幀大圖拼貼 (`Image Stitching`) 步驟** | 完全以 1D 邊際積分向量替代大範圍 2D 搜尋 | 用標準多解析度金字塔替代空間拼貼 | 用單引擎跨幀時間分時掃描替代大圖搜尋 |

---

## 4. `2601 vs 2602 vs ToG` 完整 IC 架構交接總表 (IC Handoff Master Matrix)

> 下表彙總 `v1..v5` 歷經全量化驗證且確定 **`Overflow = 0`、0 執行期除法**之最終 IC 規格，供 RTL / FW / System 團隊直接簽核交接。

| 架構模組 / 指標 | **2601 舊架構** (Legacy Baseline) | **2602 量產線** (`v2/v5` 高速抗鋸齒桌面版) | **ToG 量產線** (`v1..v5` 玻璃＋雙路徑全能版) |
|---|---|---|---|
| **適用表面 / ROI** | 鼠墊為主 | 全鼠墊 / 重複條紋 (`40×40` Leo / `36×36` P3950) | **玻璃 (CSBC) ＋ 鼠墊 (`SurfaceMode=auto` 雙路徑自動切換)** |
| **空間前處理濾波器** | `box2 + saddle3 + corner` (雙級 `5 LB`) | **`box2_saddle3` 單級 0-mul (`3 LB`, `S4/S14`)**；可選 `box2_lap8` (`3 LB, S18`) 強化微塵 | **玻璃 `bandpass3x7` (`2 LB`, 0-mul CSD, `S8`/`S4`)** 或 **`box2_lap8` (`3 LB`, `4b>>5`, P3950 最佳)**；**桌面共用 `corner3x3` (`2 LB`, `4b>>2`)** |
| **FPN 背景抑制 SRAM** | 無 / 離線 | **0 Bytes** (`FpnMode = none`) | **123 B** (`41 × S24` 對稱 CSBC 表，NVM 可壓至 82B) ＋ **0 Flash 整圖** |
| **線上 CSBC 自校準 SRAM** | 無 | 0 Bytes | **主力 SKU (`Cold K=2`)**：`1,020~1,292 B` Full Anchor ＋ `123 B` Sync Buf（峰值 `<=14 evals/f`）<br>**極省 SKU (`Mini-Anchor`)**：`128~162 B` (`-75%` Anchor, `40×40` 等高光學最佳)<br>**0B Anchor SKU (`Lifecycle 0A`)**：`0 B` Anchor（16 幀 `0.75×` 過估自癒） |
| **AE 亮度聯動機制** | 逐像素 Gain / 重新正規化 | 不需 Gain 除法 | **`ae_scalar = raw_sum`**（複用 `AE_SUM >> 4` ＋ `clamp_2x` 純移位比例，0 逐像素乘法） |
| **次像素內插器 (2D)** | `optnavi_3x3` (1D 分離，**有方波凹凸鋸齒**) | **`parabolic_2d_clz_s9` (`9×9` 乘, `det S20`, `2× frac_div`, `FB1D=0`)** 或 **`CLZ S7` (`6-cyc 0-mul shift-add`, `det S16`)** | **`parabolic_2d_clz_s9`**（全角度 `@Certain Angle` 免疫假退避，比 `decomp_max` 省 `66.7%` 除法器） |
| **協方差相關器資料路徑** | 除法歸一化 | **雙 LUT 乘移 (`INV_Q16[w/h]` 72B ROM)**；累加 `S18` / `mul_w S29` | 同左；Glass 8-bit 峰值累加 **`S26` (`<=33.5M`)** / `mul_w S40`；0 通用除法 |
| **Skating 落地捕獲** | `VelPrdMode=3` | **`proj1d` 或 `pyramid` (`95.5%` / `AEOFF 100%` / `DirOK 100%`)** | **`proj1d` / `pyramid` / `sparse_probe`**（`Desk <=16px`, `Glass CSBC <=4px`, 含空中急煞 `2f` 重捕獲） |
| **功耗喚醒 FSM** | Traditional similarity (`<0.75` **玻璃會睡死**) | `Run0..3` (`HoldOn 40ms`) + `Sleep1..3` (`div 16/64/256`) | **`Run0..3` + `HoldOn` + `128 B` 64-pt SAD ＋ CSBC 1-pt `(0,0)` 去相關喚醒** (`-67.4%` 算力, `0` 誤醒, 破除 Sleep-Lock) |
| **DLL 封裝交付** | Legacy OpenCV 相依版 | Zero-OpenCV 純 C99 (`37` 匯出 100% 相容) | **`dist_dll/plan_b_standalone/libnavi.dll`** (`108,032 B`, Pure C99 Bit-True) ＋ `plan_a_legacy_hook` |

### 4.1 推薦量產組態 (`.cfg` Reference Profiles)
- **2602 抗鋸齒＋電競飛燕鼠墊版**：`FilterType : box2_saddle3`、`FeatureBits : 4`、`FeatureShift : 5`、`FpnMode : none`、`SubpixelMode : parabolic_2d_clz_s7` (0-mul) 或 `parabolic_2d_clz_s9`、`CoastSharpThdQ8 : 0`、`LandingPredMode : proj1d`（或 `pyramid`）。
- **ToG 主力全能（玻璃 ＋ 鼠墊雙路徑＋省電＋防抖）**：`FilterType : bandpass3x7`（P3950 低雜訊優先可選 `box2_lap8` ＋ `4b>>5`）、`FeatureBits : 4`、`FeatureShift : 8`、`FpnMode : csbc`、`OnlineCsbcMode : cold`、`CsbcScanLagsPerFrame : 2`、`AeScalarMode : raw_sum`、`SurfaceMode : auto`、`SubpixelMode : parabolic_2d_clz_s9`、`CoastSharpThdQ8 : 128`、`LandingPredMode : proj1d`、`DynamicFpsEnable : 1`、`DeepSleepClearBs : 0`。

---

## 5. 端到端 CI 回歸驗證結果 (`run_regression_suite.py`)

執行 `python run_regression_suite.py`（總耗時 **`20.69s`**，全數 `rc = 0`）：
1. **`CLI<->cfg` 1:1 Schema 對齊 (`test_cli_cfg_alignment.py`)**：`46` 個標準 Python/CLI 鍵 ＋ `9` 個 DLL 專屬鍵 **ALL PASS**（含拼字提示、防檔名覆寫、`raw_shrink` `Overflow=0`）。
2. **`2602` 次像素 Golden Vectors (`handoff_2602/test_subpel_2602.c`, MSVC `/W4 /WX`)**：**`2,500 / 2,500` 向量 (`500` 筆 `@Certain Angle`) Mismatches = 0**。
3. **Python vs C99 全管線 Bit-True 對拍 (`c_core/test/verify_bittrue.py`)**：`26` 組完整實拍＋高機動 Skating 案例（`v1..v5` 全覆蓋）**Mismatches = 0、Overflow = 0**。
4. **Zero-OpenCV Standalone `libnavi.dll` (`c_core/test/verify_standalone_dll.py`)**：`37` 匯出 ABI、AE/AG 階梯聯動、3-Tier LoD、`Run0..3`＋CSBC 1-pt 玻璃喚醒 **PASS (`skips=129, Overflow=0`)**。
5. **高速落地 Skating A/B (`c_core/test/test_landing_skating.py`)**：`proj1d / pyramid / sparse_probe` 5 組速度全數 **PASS (`Overflow=0`)**。
