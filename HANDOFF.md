# ToG_Tracker 專案交接文件 (Session Handoff)

> 本文件遵循 [`交接規範.md`](交接規範.md) 撰寫，供跨環境或新對話輸入「**讀取 handoff，接續開發**」快速無縫接手與量產簽核。專案規範亦已固化於 [`AGENTS.md`](AGENTS.md) 與 [`.agents/skills/tog-handoff/SKILL.md`](.agents/skills/tog-handoff/SKILL.md)。

---

## 1. 目前階段、最新 Git Commit 與一鍵重現指令
- **當前進度**：**Release v1 ～ v5 完成 ＋ 實機雙平台（Leo FrogEye `64×64` ＆ P3950 FX3 `36×36`）玻璃全痛點攻克與「零 2D FPN Map」量產面積定案**。全數通過 5 大回歸測試套件、Python vs C99 26 大案例 **`0` 位元差異**、所有合成與 44 支實機錄影全數 **`Overflow = 0`**。
- **Git Commit 演進與實機強化總表**：

| 階段 / 版本 | Commit Hash | 核心里程碑內容 | 關鍵檔案 / 報告 |
|---|---|---|---|
| **v1 ~ v4** | `7803f35`..`7ac4b02` | 47+9 鍵對齊、0-mul `CLZ S7/S8` 次像素、5 組等向微塵濾波器、`mini_anchor_cold` / `lifecycle_0a` | `reports/v1..v4_*_latest/` |
| **v5 Release** | `e845db1` | `Run0..3`＋`CSBC 1-pt` 破玻璃睡死、全場景 Desk/Glass Skating、`run_regression_suite.py` | [`v5_power_skating_ic_report.md`](reports/v5_power_skating_ic_latest/v5_power_skating_ic_report.md) |
| **Live-1 (Leo 20MHz)** | `b688449` | 10-bit FX3 破圖壞幀守門員 ＋ `CsbcColdRobust=1` 防早熟毒表與強微塵死鎖 | `tog_opm_exports.c`, `tog_tracker.c` |
| **Live-2 (無特徵防飄)** | `4e173c5` | `CoastSimThdQ8` 白雜訊防亂跳閘門 ＋ 煞停即時刷新 `ref_feat` ＋ 負分毒表消腫 | `tog_tracker.c` (`10MHz-亂跳*.raw`) |
| **Live-3 (P3950 防暴衝)** | `d7b9843` / `7955843` | 表外 `B_S` 邊界夾限 ＋ 柯西許瓦茲 `2×` 護欄 ＋ `ZCC` 原點比對防中途邊緣副峰溜滑梯 | `tog_tracker.c` (`p3950-runaway*.raw`) |
| **Live-4 (平行線防跳開)** | `0556edb` | 旋轉不變 3×3 Hessian 脊比閘門 `CoastRidgeThdQ8` ＋ P3950 切換 `box2_lap8` 等向濾波 | `tog_tracker.c` (`p3950-跳開_*_直線.raw`) |
| **Live-5 (抬鼠防抹表)** | `c4fccc7` | 懸空 `<65% / >145%` 亮度包絡凍結保護（根治抬鼠抹除 `B_S` 落地鎖死）＋ 診斷用 `pixel_med3` | `tog_tracker.c` (`畫圈-抬起-落地*.raw`) |
| **Live-6 (零 2D FPN Map)** | `acdbdb2` | **`ColRowDemean`（`0 Bytes` 常駐 SRAM 即時 1D 行+列去條紋 FPN，含 4-bit 預量化去均值）＋ `123 B CSBC` 快速冷啟** | `tog_config.h/.c`, `tog_tracker.c` |
| **Live-7 (靜止無特徵零亂飄)** | `7182529` | **`ColRowDemean` 雜訊地板門檻校準 (`sc=16/256, var=26/256`) ＋ 冷啟 `decorr<=220/256` ＋ `CoastExitCount=2`** | `tog_tracker.c` (`p3950-原地不動亂飄*.raw`) |
| **Live-8 (全向抗條紋雙模核)** | **Latest (`HEAD`)** | **Python 端 7 組 0-mul 抗重複條紋核 (`hessian_shrink`, `box2_hessian[_over/_auto]`, `same_sign_corner3x3`, `star8_corner5x5`, `box2_extrema8`) ＋ `--fixed-ref-core`** | `fixed_point_core.py`, `run_normal_mode.py` (`Stripes-1/2/5`) |

- **一鍵建置、CI 回歸驗證與資料集路徑**：
  1. **全專案 5 大回歸測試一鍵閘門（每次改 code 後必跑，約 `25s`）**：
     ```powershell
     python run_regression_suite.py
     ```
  2. **一鍵編譯 Zero-OpenCV 獨立 x64 `libnavi.dll` (`~108 KB`) ＋ C99 Bit-True / Host Sim / Skating 驗證**：
     ```powershell
     cmd /c build_tog_dll.bat
     ```
  3. **本機實機資料集與對照軌跡路徑（依規不入 Git 版控）**：
     - 實機錄影集（Leo `5/10/20MHz`、`10MHz-亂跳*`、P3950 全系列 23 檔）：`C:\PROJECT\ToG_Tracker\data\`
     - P3950 原生硬體游標對照軌跡：`C:\testpattern\MouseTester_v1.0.3.1_261208\p3950-手動原地畫圓-不順不圓*-對照Track.txt`
     - Leo 真實飛燕測試集（21 檔 / 202 段落地）：`C:\Data\Skating_Test`
- **實機線上滑測部署目錄（每次更新僅需覆蓋 `libnavi.dll` + `optmouse.cfg` + `tog_tracker.cfg` 三檔）**：
  - **P3950 (`36×36 8-bit ~600fps`)**：`C:\testpattern\P3950_ImageFX3_20260116\`（已部署最新 `libnavi.dll` 與 `FpnMode: csbc` + `ColRowDemean: 1` 設定）
  - **Leo FrogEye (`64×64 -> 40×40 10-bit 10MHz/2012fps`)**：`C:\testpattern\LeoDrvProc_20260507 FrogEye\`（已部署同一顆最新 `libnavi.dll`）

---

## 2. 已定案架構、關鍵參數與禁改紅線
1. **IC 面積與成本競爭力紅線（嚴禁於量產架構依賴整張 2D FPN Map）**：
   - 儲存整張 2D `fpn_map`（如 `pixel_med3` 需 `36×36×12b = 1,944 B` ＋ 開機雙快照 `2,592 B`）會大幅墊高 SRAM 面積，喪失對競品 P3950 的價格優勢。
   - **量產唯一主線 FPN 架構**：**`ColRowDemean : 1`（`0 Bytes` 常駐 SRAM、`0` 除法器，利用 `INV_Q16[h]`/`INV_Q16[w]` 當幀即時減除 1D Column/Row 均值，Frame 0 直接剝除 P3950 `88.7%` CMOS 讀出條紋 FPN 並對 AE 暫態與抬鼠完全免疫）＋ `FpnMode : csbc`（僅 `41 × S24 = 123 B` 相關域背景表消除殘餘 2D FPN）**。
   - 當 `FeatureBits = 4` 時，`preprocess_frame` 會**先在 8-bit 中間精度剝除 1D 行列條紋 FPN，再右移夾限至 4-bit `[-7, +7]`**，防止 `50 DN` 條紋撐爆 4-bit 動態範圍：全晶片總記憶元件於 **`4-bit + mini_anchor_cold` 下僅約 `2.3 KB`**（Demo 版 `8-bit + full anchor` 約 `4.1 KB`）。
2. **Sensor 自動識別與 ROI 紅線**：
   - **凡 `64×64` `.raw` 即視為 Leo Sensor**（無須檢查檔名），未明確指定非零 ROI 時自動套用 **`ValidRegion = (12, 12, 40, 40)`**；P3950 為 `36×36`。
3. **純整數、0 浮點、0 執行期硬體除法器、37 個 C ABI 匯出不可變動（紅線）**：
   - 面積與次像素歸一化採用 `72 B INV_Q16` 查表乘移與 `CLZ` 動態移位；`OpmIntStat` / `OpmUsrStat` (`c_core/include/tog_opm_abi.h`) 與 37 個 DLL 匯出函式簽章嚴禁更動。
   - 所有新增實機強化開關（`CsbcColdRobust`、`CoastSimThdQ8`、`CoastRidgeThdQ8`、`ColRowDemean`）在結構體預設皆為 `0/false`，確保既有 26 組離線 Python vs C99 Bit-True 案例維持 **`0` 位元差異**。
4. **三大平台已驗證黃金組態**：
   - **P3950 實機超乾淨玻璃 (`36×36`, `P3950_ImageFX3_20260116\tog_tracker.cfg`)**：
     - Demo 預設：`FpnMode=csbc`, `ColRowDemean=1`, `FilterType=box2_lap8`, `FeatureBits=8`, `FeatureShift=1`, `CoastSimThdQ8=52`, `CoastRidgeThdQ8=52`, `CoastExitCount=2`, `CsbcColdRobust=1`, `MaxCoastFrames=12`, `MaxPhysV=4.0`。
     - `2.3 KB` 極小面積 IC 驗證檔：僅需將上列 4 個參數改為 `FeatureBits=4`, `FeatureShift=4`, `CoastSimThdQ8=48`, `CoastRidgeThdQ8=48`（保留 `CoastExitCount=2`）。
   - **Leo FrogEye 實機玻璃 (`64×64 -> 40×40`, 建議 `10MHz / 2012fps`)**：
     - `FpnMode=csbc`, `FilterType=bandpass3x7`（或 `box2_lap8` + `ColRowDemean=1`）, `FeatureBits=8`, `FeatureShift=5`, `CoastSimThdQ8=64`, `CsbcColdRobust=1`, `MaxCoastFrames=6`。
   - **2602 高速抗鋸齒鼠墊**：`FilterType=box2_saddle3 (4b>>5)`, `FpnMode=none`, `SubpixelMode=parabolic_2d_clz_s7` (或 `clz_s9`), `LandingPredMode=proj1d`。

---

## 3. 最新基準測試關鍵數據（全數 `Overflow = 0`）
- **一鍵回歸閘門 (`python run_regression_suite.py`, `25.57s`)**：
  1. `CLI<->cfg 47+9 Alignment`：PASS (`rc=0`)
  2. `C99 2602 Subpixel Golden Vectors (/W4 /WX)`：**`2,500 / 2,500` 筆 `0` 差異**
  3. `Python vs C99 Bit-True (26 案例)`：**`0` 差異、`Overflow = 0`**
  4. `Standalone libnavi.dll Host Sim (37-ABI, AE, LoD, Run0..3+CSBC Wakeup)`：**PASS (`skips=129, Ovf=0`)**
  5. `Landing Acquisition Skating A/B (5 速度 × 4 模式)`：**ALL PASS (`Ovf=0`)**
- **P3950 超乾淨玻璃新錄 6 檔 ＋ 擦拭玻璃 ＋ 平行線直線：`0B-ColRow + 123B-CSBC` 實測對照（全數 `Overflow = 0`）**：
  - **`p3950-原地不動亂飄.raw` ＋ `1..8.raw`（9 檔共 `34,000` 幀靜止無特徵玻璃防亂飄驗證，全數 `Overflow = 0`）**：
    - 物理成因：`ColRowDemean` 剝除 89% 條紋後，殘餘 2D FPN (`B_S00 ≈ 140`) 與靜止時域雜訊 (`Var(n) ≈ 14.1 = 10.1% B_S00`) 會透過凍結在 `ref_feat` 內的交叉項 $\langle n_{\text{ref}}, S(u)\rangle \approx +5.4\% B_{S00}$ 形成恆定假方向推力；先前 `th_coast_sc=6/256`、`th_coast_var=4/256` 與 `decorr=250/256` 落於雜訊地板以下，導致冷啟誤建表並持續亂飄 `NetR = 526 ~ 4,334 px`。
    - 修正後（`th_coast_sc=16/256`, `th_coast_var=26/256`, `decorr<=220/256`, `CoastExitCount=2`）：**冷啟動 `9/9` 檔全數 `NZ = 0, NetR = 0 px`**；**先畫圓暖機再停於無特徵區之熱啟動 `9/9` 檔 `NetR = 0 ~ 4 px`**（`4b>>4` 熱啟動亦僅 **`0 ~ 2 px`**），亂飄降幅 **`99.8% ~ 100%`**；同時 `p3950-手動原地畫圓-不會動.raw` 進步至 `BBox=226×227, Path=(1490, 2006), Coast=5.2%`，`不順不圓.raw` 包絡由過度飄移的 `530×670` 收斂至貼近原生的 `244×332`。
  - **`p3950-手動原地畫圓-不順不圓.raw`**（P3950 原生 `對照Track.txt`: `BBox=220×216, Path=(2068, 1811)`）：
    - 舊版 `CSBC (8b>>2)`：`0×0, Path=(0, 0), Upd=0`（完全鎖死）
    - **`0B-ColRow + 123B-CSBC (8b>>1)`**：**`Path=(1977, 1760), 1stUpd=f39 (65ms), Upd=21`**（達原生 P3950 總行程 **`96%`**！）
    - **`0B-ColRow + 123B-CSBC (4b>>4, 2.3KB 量產模式)`**：**`Path=(1858, 2010), 1stUpd=f36, Upd=19`**
  - **`p3950-手動原地畫圓-不順不圓1.raw`**（P3950 原生 `對照Track.txt`: `BBox=333×194, Path=(1488, 959)`）：
    - 舊版 `CSBC (8b>>2)`：`Path=(203, 346), Coast=79.1%`
    - **`0B-ColRow + 123B-CSBC`**：`8b>>1` **`Path=(1446, 1365), 1stUpd=f36`**；`8b>>2` **`BBox=315×186, Path=(1021, 761), NetR=137, Coast=20.7%`**；`4b>>4` **`BBox=450×288, Path=(1361, 1542), NetR=284`**。
  - **`p3950-手動原地畫圓-不會動.raw`**（`pixel_med3` 因開機 AE 亮度暫態 `205->187` 鎖死 `0×0` 之案例）：
    - **`0B-ColRow + 123B-CSBC`**：`8b>>1` **`BBox=186×178, Path=(1069, 1352), NetR=138, 1stUpd=f65`**；`8b>>2` **`BBox=200×159, Path=(1355, 1784), Coast=16.0%`**；`4b>>4` **`BBox=197×213, Path=(1017, 1272)`**。
  - **`p3950-手動原地畫圓.raw`**（解決「第一圈畫比較小」冷啟動延遲）：
    - 舊版 `CSBC` `1stUpd=f704 (1.17s), BBox=85×105` → **`0B-ColRow + 123B-CSBC`** `8b>>1` **`1stUpd=f41 (68ms), BBox=318×310, Path=(2315, 2312), Coast=2.6%`**；`4b>>4` **`1stUpd=f35, BBox=343×300, Path=(2358, 2265)`**。
  - **`p3950-畫圈-抬起-落地-畫圈.raw` / `畫圈1.raw`**：
    - `Coast` 由 `67.0% / 64.8%` 驟降至 **`8.8% / 13.5%~18.6%`**，有效行程 `Path` 由 `(742, 1190)` / `(589, 1176)` 提升至 **`(2729, 3300)` / `(1874, 2933)`**。
  - **`p3950-水平來回，滑不動.raw` / `滑不動1.raw`**：
    - `PathY` 由 `55 / 26` 躍升至 **`1,564~1,851` (`30×`) / `3,034` (`116×`)**。
  - **`p3950-跳開_1..3_直線.raw`（平行線抗側跳）**：
    - 舊版 `bandpass3x7` `PerpMax = 149.3 / 129.4 / 64.8 px` → **`0B-ColRow + 123B-CSBC`** `8b>>1` **`9.5 / 31.6 / 12.5 px`**；`4b>>4` 更達 **`6.0 / 21.2 / 11.9 px`**。
- **既有 Leo FrogEye 與 Skating 指標維持 100% 不退化**：
  - 真實 Leo `Skating_Test`（202 段落地）：`proj1d / pyramid` **`Hit@+25 = 95.5%` (`AEOFF = 100%`), `DirOK = 100%`, `Ovf = 0`**。
  - Leo `20MHz-1..6` 與 `10MHz-亂跳0..4`：`20MHz` 壞幀 `Ovf = 0`、`10MHz-亂跳` `NetR 8,891 -> 159` (**-98.2%**)。
- **0-mul 抗重複條紋濾波核與全局相干自動雙模大對決（Python 端 6 資料集 × 12 方法共 73 案例全數 `Overflow = 0`）**：
  - `Stripes-1 / 2 / 5`（強斜向週期條紋，各 80k 幀）：線性 `box2_saddle3` 因高週期副峰（`0.94~0.95`）嚴重滑移（`E_close = 154.90 / 86.93 / 141.47 px`）；3LB `box2_hessian`（`1.25v` 補償）壓回 **`15.31 / 18.90 / 9.29 px`、`FB1D = 0`**，且 `rev_glitch`（`21.7k / 19.5k / 30.9k`）較 5LB `optnavi_ctrl`（`48.7k / 49.8k / 49.9k`）大降 **38%~61%**；極簡 2LB 0-`abs` `same_sign_corner3x3` 亦達 `15.11 / 18.55 / 9.04 px`。
  - `box2_hessian_auto`（3LB 0-mul 去極性全局方向相干度自動雙模核）＋ `parabolic_2d_tikhonov` ＋ `--fixed-ref-core` ＋ `HysterMode=2`：於四組條紋檔 Frame 0 即 100% 切入消條紋模式（`Stripes-1/2/5` `E_close = 15.05 / 18.88 / 9.25 px, rev_glitch = 94 / 36 / 99`；`C_L_Stripes` Leg2 `perp_RMSE = 0.0242 px, rev_glitch = 18`）；於 `15_NG` 鼠墊與 `Glass_0.8` 乾淨玻璃 100% 自動維持線性模式（`15_NG` `E_close = 1.76 px, rev = 98`；`Glass_0.8` `R = 666.7 px, RadRMSE = 11.68 px, E_close = 16.79 px`，優於 `bandpass3x7` 基準 `RadRMSE = 13.80 px, E_close = 27.35 px`）。

---

## 4. 未解決問題與誠實邊界／踩坑紀錄
1. **P3950 USB FX3 Dump Mode 與 P3950 晶片內部 Navigation 的 4 大物理落差（重要背景認知）**：
   - **位寬截斷 (`8-bit` Dump vs 內部 `10~12 bit` ADC)**：在擦到極乾淨的 `不順不圓1.raw`（微塵 `Resid_std = 0.92 DN`），`<1 DN` 的微塵波紋在 8-bit 匯出時被整片量化抹平為 `0`（即使離線用 float64 扣掉完美真值 FPN，全片也僅 `38.7%` 幀的真實互相關 `NCC >= 0.28`）；而 P3950 內部 DSP 直接吃未截斷的 `10~12 bit` 訊號，仍保有 `2~10 LSB` 微塵梯度。未來自家 ToG ASIC 直接接 Sensor `10/12-bit` ADC 時，無須承受此 8-bit 量化死區。
   - **幀率差距 (`~600 fps` Dump vs 內部 `10,000~20,000 fps` Navigation)**：`600 fps` 下手畫圓瞬時步距高達 `6.0~8.06 px/f`（已超出 `3×3` 視窗且幀重疊率驟降），而內部 `12,000 fps` 下同一手速僅 `0.3~0.4 px/f`（恆在 `3×3` 內且具 $\sqrt{20} \approx 4.5\times$ 時間累積訊噪比優勢）。
   - **未經內部類比 Column-CDS 修整**：Dump 原始圖帶有 `~53 DN` 強烈垂直條紋 FPN（其中 `88.7%` 為 1D 行列分量，現已由 `0-Byte ColRowDemean` 完美剝除）。
   - **Dump 開機 AE 曝光暫態**：前 20 幀平均亮度會從 `205` 滑落至 `187`。
2. **為何淘汰 `pixel_med3` 作為量產預設（踩坑紀錄）**：
   - 除需 `1,944~4,536 B` 2D FPN SRAM 無成本競爭力外，上述開機 AE 暫態（`205 -> 187`）會讓 `pixel_med3` 的第一張快照 `snap0` 烙印非線性殘影（殘留 `medSQ = 3,875`），導致 `p3950-手動原地畫圓-不會動.raw` 完全鎖死在 `0×0`；改用當幀即時運算的 `ColRowDemean=1 + CSBC` 後對此完全免疫。`pixel_med3` 僅保留於 C99 供離線實驗對照。
3. **`CSBC` 模式下不可單獨將 `SearchRadius` 改為 `2` (`5×5 = 25` 點)（踩坑紀錄）**：
   - 目前 C99 為保每幀硬體峰值算力恆定，設定 `max_total_evals = 14`（`3×3 = 9` 點追蹤 ＋ 剩餘 `5` 點分時掃描 `CSBC 41` 格）。若單獨改 `SearchRadius = 2`（每幀追蹤耗掉 `25` 點），`rem_scan_budget = max(0, 14 - 25) = 0` 會餓死 `ADAPT` 背景更新（`Upd` 停在 `1`）並引發長程漂移。若未來低幀率測試機需開 `r=2`，必須同步調高 `tog_tracker.c` 內的 `max_total_evals >= 29`。
4. **既有邊界提醒**：
   - Glass CSBC 高速飛燕受限於 `9×9` 表半徑 `L=4`（玻璃落地速度 `<= 4 px/f`）；睡眠深省電建議保持 `DeepSleepClearBs : 0` 保留 `123 B` Retention `B_S`；Leo 實機建議優先選 `10MHz (2012 fps)` 避開 `20MHz` FX3 錯位壞幀。
   - 純非線性抗條紋核（`corner3x3`、`box2_hessian`、`same_sign_corner3x3`、`star8_corner5x5`）單獨套用於乾淨玻璃會破壞 CSBC 靜態偏置線性可加性（`Glass_0.8` `RadRMSE` 退化至 `17.7~40.5 px`），須透過 `box2_hessian_auto` 自動切回線性 `box2_lap8`；`box2_extrema8` 單點極值過於稀疏會在鼠墊造成約 `-6%` 行程縮水；`--fixed-ref-core` 與全視窗 CSBC 表空間範圍不同，故於 `apply_csbc=True` 時已內建自動停用保護。

---

## 5. 下一步行動清單（Next Steps — 新對話開工檢核表）
1. **P3950 與 FrogEye 實機線上滑測驗收（含 `8-bit` vs `4-bit 2.3KB` 量產面積模式 A/B 對測）**：
   - 直接開啟 `C:\testpattern\P3950_ImageFX3_20260116` 實測新部署的 `FpnMode: csbc + ColRowDemean: 1` 在擦乾淨玻璃上的畫圈、直線與抬鼠落地手感。
   - 修改 `P3950\tog_tracker.cfg` 測試 **`FeatureBits : 4` + `FeatureShift : 4` + `CoastSimThdQ8 : 48` + `CoastRidgeThdQ8 : 48`**，驗證全晶片僅 `~2.3 KB` SRAM 的量產組態實機手感。
2. **開啟並標定實機硬體 LoD (`LiftMode : 3`) ＋ 飛燕落地 (`LandingPredMode : proj1d`) 聯動**：
   - 目前兩套實機 `optmouse.cfg` 的 `LiftMode` 仍設為 `0`（雖已靠亮度包絡凍結保護 `B_S` 不被抹除，但懸空過程游標仍可能有微小殘餘位移）。
   - 下一步可依實測亮度（P3950 桌面/玻璃 `yMean ≈ 165~190` vs 懸空 `12~35`；Leo 玻璃 `62~110` vs 懸空 `~26`）標定 `optmouse.cfg` 的 `LiftMode : 3` 門檻與 `LandingPredMode : proj1d`（檔案：`c_core/standalone_dll/tog_opm_exports.c` 與兩套 `optmouse.cfg`），達成「抬起瞬間游標 100% 靜止、高速飛燕落地 2 幀無縫重鎖」。
3. **Python 模型同步與 IC Designer RTL 規格書 / `.hex` 測試向量簽核包產出**：
   - 將近期於 C99 實機驗證定案的 `ColRowDemean`、`CoastSimThdQ8`、`CoastRidgeThdQ8`、`ZCC` 與懸空亮度包絡凍結同步回 [`fixed_point_core.py`](fixed_point_core.py)、[`cfg/tog_tracker.cfg`](cfg/tog_tracker.cfg) 與 [`export_rtl_vectors.py`](export_rtl_vectors.py)，並輸出給 IC Designer 的正式 RTL 面積／位寬規格書與 `.hex` 簽核向量（可搭配本輪已產出之投資人與架構詳解報告繼續擴充）。
