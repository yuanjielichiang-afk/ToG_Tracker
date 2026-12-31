"""
========================================================================================
ToG Tracker Core (Stage B): Bit-True Pure-Integer Fixed-Point Golden Model
========================================================================================
本模組為 100% 純整數定點數 (Bit-True Fixed-Point) 追蹤核心，對應實際 ASIC/RTL 管線：
  1. 0 乘法前處理濾波：
       - CSD 移位加減 bandpass3x7_int (四象限對稱摺疊 + 純移位加減, 0 乘法器, 0 除法器)
       - 4 方向抗重複條紋 corner3x3_int (0/45/90/135 度二階差分 + 比較器, 0 乘法器)
       - 2602 對照組 box2_saddle3_int (3 LineBuf, 0 乘法器) 與 optnavi_ctrl_int 對照組
  2. 無除法器面積補償協方差 + CSBC 扣除：
       - 1D 面積倒數查表 INV_Q16 (Rounded Q.16, 72B ROM)
       - 使用雙移位乘法取代 /(w*h) 硬體除法器，輸出 Q.8 定點協方差
  3. 無通用除法器次像素峰值內插：
       - 純小數 2-bit/cycle 移位減法器 frac_div_sat1_round (|numer| >= |denom| 飽和於 ±1.0)
       - 支援 CLZ S13 完整 2D 拋物面、先除後乘三階梯 (decomp / approx / 1d_proj) 與 optnavi_3x3 對照組
  4. 0 乘法移位速度預測器 shift_iir (Q.8 = 1/256 px) 與 0 開根號平方距離 Keyframe 更新
  5. 全程禁止任何 float32/float64 參與推論計算，並即時記錄溢位 (overflow) 與飽和 (saturation) 計數

Hardware Q-Format & Bit-Width Specification (Single Source of Truth, Stage 0 ~ Stage 6):
  Base Parameters:
    - P_in   : RAW pixel input bit-depth (P3950: 8-bit U8, Leo: 10-bit U10)
    - W x H  : ROI dimensions (column x row; P3950: 36x36, Leo: 40x40)
    - W_f x H_f : Valid feature map size after filter (bp3x7: (W-6)x(H-2), b2s3: (W-3)x(H-3), corner3x3: (W-2)x(H-2))
                  A_max = W_f * H_f, B_A = ceil(log2(A_max)) (10 or 11), B_H = ceil(log2(H_f)) (6)
    - N      : FeatureBits (defined in cfg; signed symmetric clip [-(2^(N-1)-1), +(2^(N-1)-1)])
    - P      : 3x3 correlation patch_int bit-width (Q.8, determined by Stage 2, passed to Stage 4)
  Notation:
    - S<W> (1s+Ii+Ff) = signed W-bit fixed-point; U<W> (0s+Ii+Ff) = unsigned W-bit fixed-point
    - TRUNC = bit truncation, SYM_ROUND = symmetric round-half-up (sym_round_rshift), SAT = saturate clip

  [Table A] Storage / Memory Buffers (SRAM / ROM / Line Buffers):
  Stage | Buffer / Register           | Depth (column x row)            | Width Formula                | N=4 (40x40 U10, b2s3)        | N=8 (36x36 U8, bp3x7)       | Notes
  ------+-----------------------------+---------------------------------+------------------------------+------------------------------+-----------------------------+----------------------------------------
  S1    | Filter Line Buffer          | bp3x7/corner: 2 x W             | U(P_in)                      | 1x40xU10 + 2x39xU12          | 2x36xU8                     | Streaming shift-reg, no full RAW SRAM
        |                             | b2s3: 1xW + 2x(W-1)             | b2s3 stage2: U(P_in+2)       | (~167 B, 3 LB)               | (72 B, 2 LB)                |
  S1    | ref_frame SRAM              | W_f x H_f                       | S(N) (1s+(N-1)i+0f)          | 37x37 x 4b = 685 B           | 30x34 x 8b = 1,020 B        | Halves SRAM at N=4 (Leo bp3x7: 1,292 B)
  S1    | anchor_feat SRAM (opt.)     | W_f x H_f                       | S(N) (1s+(N-1)i+0f)          | 685 B (Plan A) / 0 B (B)     | 1,020 B (Plan A) / 0 B (B)  | Only for online_csbc='adapt'/'cold'
  S2    | INV_Q16 Reciprocal ROM      | W_f entries (valid i=8..W_f)    | U14 (0s+0i+14f)              | 37 x 14b (~65 B)             | 36 x 14b (72 B @16b)        | 1D area reciprocal LUT (max 8192)
  S2    | surface / patch reg         | 3 x 3 (9 entries)               | S(P) (1s+(P-9)i+8f)          | no-CSBC: 9xS15; CSBC: 9xS17  | CSBC 1x: 9xS24; 4x: 9xS26   | Shared by search & subpixel input
  S3    | static_bias_table_q8 (B_S)  | 41 entries (center-sym half)    | S(2N+8) (1s+(2N-1)i+8f)      | 41 x S16 = 82 B              | 41 x S24 = 123 B            | max_lag=4 folded to 41 scalars
  S3    | csbc_obs_buf (time-slice)   | 41 entries + 3 scalar regs      | S(2N+8)                      | 82 B                         | 123 B                       | Only when csbc_scan_lags > 0
  S5    | State regs (last_d, v, bg)  | ~8 scalars                      | S16 (1s+7i+8f) / U17         | ~16 B                        | ~16 B                       | Cross-frame displacement & velocity
  S6    | OutputPostProcessor regs    | rem_x/y + sign/cnt              | S16 (1s+7i+8f)               | < 8 B                        | < 8 B                       | Preserves Q.8 remainder, 0 drift

  [Table B] Datapath Wires / Accumulators (Stage 0 ~ Stage 6):
  Stage | Signal / Variable           | Width Formula (P_in, N, P)      | N=4 (40x40 U10, b2s3)        | N=8 (36x36 U8, bp3x7)       | Rounding / Saturation & Rate
  ------+-----------------------------+---------------------------------+------------------------------+-----------------------------+----------------------------------------
  S0    | ae_sum (sum of RAW)         | U(P_in + ceil(log2(W*H)))       | U21 (0s+21i+0f)              | U19 (0s+19i+0f)             | 1x/frame (reuse existing AE_SUM)
  S0    | bg_sum_shr4 (cur_bg_level)  | U(P_in + ceil(log2(W*H)) - 4)   | U17 (0s+17i+0f)              | U15 (0s+15i+0f)             | TRUNC >>4; 1x/frame
  S1    | filter_acc (bp3x7/b2s3/cor) | bp3x7: S(P_in+9), b2s3:S(P_in+4)| b2s3: S14 (chk S16)          | bp3x7: S17 (chk S20)        | 0 mul; SYM_ROUND >>FeatureShift + SAT
        |                             | cor: S(P_in+2), ctrl: S(P_in+6) | cor: S12, bp3x7: S19         | b2s3: S12, cor: S10         | -> feature_map S(N) (1s+(N-1)i+0f)
  S2    | Pixel prod (subR * subC)    | S(2N - 1) (1s+(2N-2)i+0f)       | S7 ([-49, +49])              | S15 ([-16129, +16129])      | 4x4 vs 8x8 MAC
  S2    | corr_sum_rc = sum(R * C)    | S(2N - 1 + B_A)                 | S18 (37x37: <=67,081)        | S26 (38x34: <=20.84M)       | Exact acc (chk S26), 9..14x/frame
  S2    | Zero-mean sum_r, sum_c      | S(N + B_A)                      | S15 (<=9,583)                | S19 (<=164,084)             | Only when zero_mean_cov=True
  S2    | corr_mul_w (sum_rc * iw)    | S(2N + 15 + B_H) [tight bound]  | S29 (<=118.8M, chk S40)      | S37 (<=40.17G, chk S40)     | SYM_ROUND >>12 twice; 9..14x/frame
  S2    | patch_cov_q8 (patch_int, P) | no-CSBC: S(2N+7)                | no-CSBC: S15 (<=12,544)      | no-CSBC: S23 (<=4.13M)      | Q.8 (1s+(P-9)i+8f); 9..14x/frame
        |                             | CSBC 1x: S(2N+8), 4x: S(2N+9/10)| CSBC 1x: S16, 4x: S17        | CSBC 1x: S24, 4x: S26       |
  S3    | AE ratio rc,rr / ae_scale   | U10 (0s+2i+8f) / U11 (0s+3i+8f) | U10 [128..512] / U11 [64..1k]| U10 [128..512] / U11        | SAT; reuse frac_div (5 cyc), 1x/frame
  S3    | sharp_margin / sharp_req    | S(P + 4) / S(P + 3)             | S21 / S20 (chk S32)          | S28 / S27 (chk S32)         | 0 mul / 0 div; 1x/frame
  S4    | subpel a1,a2,a5 / d_x,d_y   | S(P + 4) / S(P + 6)             | no-CSBC: S19/S21; 4x:S21/S23 | CSBC 1x: S28/S30; 4x:S30/S32| Pure shift-add (0 mul); 1x/frame
  S4    | parabolic_2d (CLZ S13)      | a1..a5: S13 / det,num: S28      | S13 / S28 (indep. of N)      | S13 / S28 (indep. of N)     | 13x13 mul reused 6 cyc; 1x/frame
  S4    | decomp / approx intermed.   | x0,y0,kx,ky: S8 (1s+1i+6f)      | S8 (SAT +-63 -> S7 7x7 mul)  | S8 (SAT +-63 -> S7 7x7 mul) | decomp den/num: S16 (U13/S15); 1x/f
        |                             | approx 2-step x,y: S10(1s+3i+6f)| S10 (no +-63 clamp)          | S10 (no +-63 clamp)         | 1x/frame
  S4    | frac_div_sat1_round rem     | U(W_denom + fb) (fb=6/8/10)     | U29 (Q.6, no-CSBC)           | U38 (Q.6) / U34 (CLZ)       | 2-bit/cycle shift-subtractor
  S4    | subpel_out_q5 (sx, sy)      | S6 (1s+0i+5f)                   | S6 ([-16, +16] = +-0.5 px)   | S6 ([-16, +16] = +-0.5 px)  | SAT [-16, +16]; 1x/frame
  S5    | vel_q8 (vx, vy, last_d)     | S16 (1s+7i+8f)                  | S16                          | S16                         | SYM_ROUND >>2/>>4 + SAT; 1x/frame
  S5    | dist2_q16 (keyframe dist^2) | U24 (0s+8i+16f) (<8 px)         | U24                          | U24                         | 0 sqrt, compare squared; 1x/frame
  S5    | global_x_q8, global_y_q8    | S32 (1s+23i+8f)                 | S32                          | S32                         | Cumulative Q.8 position; 1x/frame
  S6    | postproc rem_q8, out_d_q8   | S16 (1s+7i+8f)                  | S16                          | S16                         | Exact remainder; 1x/frame
========================================================================================
"""

import os
import difflib
import numpy as np

# 單一權威設定鍵定義 (對應 cfg/tog_tracker.cfg 與 run_normal_mode.py --kebab-case CLI)
CANONICAL_CFG_KEYS = {
    "NumericMode", "FpnMode", "PredictorMode",
    "ValidRegion", "RawShrinkBit",
    "FilterType", "FeatureBits", "FeatureShift", "CornerFlatBias",
    "SearchRadius", "SubpixelMode", "SubpelClamp63", "SubpelDenDampQ12", "RecenterHillClimb",
    "MaxPhysV", "MaxAccel", "CoastDecayInterval", "MaxCoastFrames",
    "CoastSharpThdQ8", "CoastExitCount", "KeyframeDist",
    "AeScalarMode", "OnlineCsbcMode", "CsbcDecorrPx", "CsbcAdaptShift",
    "CsbcWarmupMin", "CsbcScanLagsPerFrame", "ZeroAnchorInitSamples",
    "SurfaceMode", "InitialSurface", "DeskEnterVarQ8", "DeskEnterMinQuadAct",
    "GlassEnterCoreE", "SurfaceDebounce",
    "SupJtrMode", "SupJtrInThdQ8", "SupJtrOutThdQ8", "SupJtrInCount",
    "HysterMode", "HysterStepThdQ8", "HysterDiagMinLenQ8",
    "LandingPredMode", "LandingMaxRange", "LandingConfirmFrames", "LandingSimThdQ6", "LandingMaxFrames",
    "GthMode",
}

# 僅供 C99 DLL / 即時韌體使用的合法設定鍵 (於 Python 端安全忽略，不發警告)
DLL_ONLY_CFG_KEYS = {
    "ZeroMeanCov", "CpiScalingMode", "CpiOutIirShift", "CpiAutoIirThd0", "CpiAutoIirThd1",
    "SensorPitchUm", "InvertAxisX", "InvertAxisY", "SwapAxisXY",
}

_INT_CFG_KEYS = {
    "RawShrinkBit", "FeatureBits", "FeatureShift", "CornerFlatBias",
    "SearchRadius", "SubpelDenDampQ12",
    "CoastDecayInterval", "MaxCoastFrames", "CoastSharpThdQ8", "CoastExitCount",
    "CsbcAdaptShift", "CsbcWarmupMin", "CsbcScanLagsPerFrame", "ZeroAnchorInitSamples",
    "DeskEnterVarQ8", "DeskEnterMinQuadAct", "GlassEnterCoreE", "SurfaceDebounce",
    "SupJtrMode", "SupJtrInThdQ8", "SupJtrOutThdQ8", "SupJtrInCount",
    "HysterMode", "HysterStepThdQ8", "HysterDiagMinLenQ8",
    "LandingMaxRange", "LandingConfirmFrames", "LandingSimThdQ6", "LandingMaxFrames",
}
_BOOL_CFG_KEYS = {"SubpelClamp63", "RecenterHillClimb"}
_FLOAT_CFG_KEYS = {"MaxPhysV", "MaxAccel", "KeyframeDist", "CsbcDecorrPx"}


def load_tracker_cfg(cfg_path, warn_unknown=True):
    """
    解析集中式 Key : Value # Comment 設定檔，回傳參數字典。
    對未知鍵名進行白名單檢核與拼字建議提示，防止靜默忽略導致實驗偏差。
    """
    cfg = {}
    if not cfg_path or not os.path.exists(cfg_path):
        return cfg
    all_known = CANONICAL_CFG_KEYS | DLL_ONLY_CFG_KEYS
    with open(cfg_path, "r", encoding="utf-8") as f:
        for line_no, raw_line in enumerate(f, 1):
            line = raw_line.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            k, v = [p.strip() for p in line.split(":", 1)]
            if not v:
                continue
            if warn_unknown and (k not in all_known):
                close = difflib.get_close_matches(k, sorted(all_known), n=2, cutoff=0.6)
                hint = f" (你是否是指: {', '.join(close)}?)" if close else ""
                print(f"  [設定警告] {os.path.basename(cfg_path)}:{line_no} 未知設定鍵 {k!r}{hint}")
            if k == "ValidRegion":
                parts = [int(p) for p in v.replace(",", " ").split()]
                if len(parts) == 4:
                    cfg[k] = tuple(parts)
            elif k in _INT_CFG_KEYS:
                cfg[k] = int(v.split()[0])
            elif k in _BOOL_CFG_KEYS:
                tok = v.split()[0].lower()
                cfg[k] = tok in ("1", "true", "on", "yes")
            elif k in _FLOAT_CFG_KEYS:
                cfg[k] = float(v.split()[0])
            else:
                cfg[k] = v.split()[0]
    return cfg


class OutputPostProcessor:
    """
    純整數輸出後處理器 (Stationary Jitter Suppression + Output Hysteresis):
      - 全程 Q.8 定點整數 + 餘數保留 (零累積漂移、零乘法器)
      - 預設關閉 (sup_jtr_mode=0, hyster_mode=0)，可隨時獨立開關
    """

    def __init__(self, sup_jtr_mode=0, sup_jtr_in_thd_q8=48, sup_jtr_out_thd_q8=48,
                 sup_jtr_in_cnt=10, hyster_mode=0, hyster_step_thd_q8=32,
                 hyster_diag_min_len_q8=64):
        self.sup_jtr_mode = int(sup_jtr_mode)
        self.sup_jtr_in_thd_q8 = int(sup_jtr_in_thd_q8)
        self.sup_jtr_out_thd_q8 = int(sup_jtr_out_thd_q8)
        self.sup_jtr_in_cnt = int(sup_jtr_in_cnt)
        self.hyster_mode = int(hyster_mode)
        self.hyster_step_thd_q8 = int(hyster_step_thd_q8)
        self.hyster_diag_min_len_q8 = int(hyster_diag_min_len_q8)

        self.rem_x_q8 = 0
        self.rem_y_q8 = 0
        self.sup_jtr_state = 'OUT'
        self.sup_jtr_cnt = 0
        self.prev_sign_x = 0
        self.prev_sign_y = 0
        self.prev_raw_dx_q8 = 0
        self.prev_raw_dy_q8 = 0
        self.prev_out_dx_q8 = 0
        self.prev_out_dy_q8 = 0

        self.jtr_suppressed_frames = 0
        self.hyster_held_frames = 0
        self.reversal_glitches_before = 0
        self.reversal_glitches_after = 0

    def process(self, fdx_q8, fdy_q8, vx_q8=0, vy_q8=0):
        rx = int(fdx_q8)
        ry = int(fdy_q8)
        glitch_lim = max(64, self.hyster_step_thd_q8 * 2)
        if (self.prev_raw_dx_q8 * rx < 0 and abs(rx) <= glitch_lim) or (
            self.prev_raw_dy_q8 * ry < 0 and abs(ry) <= glitch_lim
        ):
            self.reversal_glitches_before += 1
        if rx != 0:
            self.prev_raw_dx_q8 = rx
        if ry != 0:
            self.prev_raw_dy_q8 = ry

        if self.sup_jtr_mode == 0 and self.hyster_mode == 0:
            if (self.prev_out_dx_q8 * rx < 0 and abs(rx) <= glitch_lim) or (
                self.prev_out_dy_q8 * ry < 0 and abs(ry) <= glitch_lim
            ):
                self.reversal_glitches_after += 1
            if rx != 0:
                self.prev_out_dx_q8 = rx
            if ry != 0:
                self.prev_out_dy_q8 = ry
            return rx, ry

        acc_x = self.rem_x_q8 + rx
        acc_y = self.rem_y_q8 + ry
        out_x, out_y = acc_x, acc_y
        suppressed = False

        # 1. Stationary Jitter Suppression (靜止防抖鎖定狀態機)
        if self.sup_jtr_mode == 1:
            dist = abs(acc_x) + abs(acc_y)
            if self.sup_jtr_state == 'IN':
                if dist > self.sup_jtr_out_thd_q8:
                    self.sup_jtr_state = 'OUT'
                    self.sup_jtr_cnt = 0
            else:
                if dist < self.sup_jtr_in_thd_q8:
                    self.sup_jtr_cnt += 1
                    if self.sup_jtr_cnt > self.sup_jtr_in_cnt:
                        self.sup_jtr_state = 'IN'
                        self.sup_jtr_cnt = 0
                else:
                    self.sup_jtr_cnt = 0
            if self.sup_jtr_state == 'IN':
                out_x, out_y = 0, 0
                self.jtr_suppressed_frames += 1
                suppressed = True

        # 2. Output Hysteresis (輸出換向遲滯濾波)
        if (not suppressed) and self.hyster_mode in (1, 2):
            csx = -1 if acc_x < 0 else (1 if acc_x > 0 else 0)
            csy = -1 if acc_y < 0 else (1 if acc_y > 0 else 0)
            thd = self.hyster_step_thd_q8
            if self.hyster_mode == 2:
                lx = abs(int(vx_q8))
                ly = abs(int(vy_q8))
                ml = self.hyster_diag_min_len_q8
                is_diag = (lx <= ml and ly <= ml) or ((lx <= (ly << 1)) if lx > ly else (ly <= (lx << 1)))
                thd2 = (thd >> 1) if is_diag else thd
                sync_out = (abs(acc_x) >= thd and abs(acc_y) >= thd2) or (
                    abs(acc_y) >= thd and abs(acc_x) >= thd2
                )
            else:
                sync_out = False

            if sync_out:
                out_x, out_y = acc_x, acc_y
            else:
                out_x = acc_x if (self.prev_sign_x * csx > 0 or abs(acc_x) >= thd) else 0
                out_y = acc_y if (self.prev_sign_y * csy > 0 or abs(acc_y) >= thd) else 0

            if (out_x == 0 and acc_x != 0) or (out_y == 0 and acc_y != 0):
                self.hyster_held_frames += 1

        self.rem_x_q8 = acc_x - out_x  # S16 (1s+7i+8f) | exact Q.8 remainder (0 drift)
        self.rem_y_q8 = acc_y - out_y  # S16 (1s+7i+8f) | exact Q.8 remainder (0 drift)
        if out_x != 0:
            self.prev_sign_x = -1 if out_x < 0 else 1
        if out_y != 0:
            self.prev_sign_y = -1 if out_y < 0 else 1

        if (self.prev_out_dx_q8 * out_x < 0 and abs(out_x) <= glitch_lim) or (
            self.prev_out_dy_q8 * out_y < 0 and abs(out_y) <= glitch_lim
        ):
            self.reversal_glitches_after += 1
        if out_x != 0:
            self.prev_out_dx_q8 = out_x
        if out_y != 0:
            self.prev_out_dy_q8 = out_y
        return out_x, out_y


# Rounded Q.16 1D 面積倒數查表 LUT (供雙移位乘法取代 /(w*h) 除法器)
# 對 36x36 影像，只需 i=1..36 共 36 個項目 (i>=8 最大值為 8192，14-bit unsigned 可存於 72B ROM)
INV_Q16 = [0] + [((1 << 16) + (i >> 1)) // i for i in range(1, 65)]


def parse_landing_mode(mode_val):
    s = str(mode_val or 'off').strip().lower()
    if s in ('1', 'proj1d', '1d', 'proj'):
        return 'proj1d'
    if s in ('2', 'pyramid', 'pyr2x2'):
        return 'pyramid'
    if s in ('3', 'sparse_probe', 'probe'):
        return 'sparse_probe'
    return 'off'


class FixedPointLandingAcq:
    """
    高機動飛燕落地速度捕獲器 Bit-True 純整數移植版 (1:1 對齊 c_core/src/tog_landing.c):
      - 方案 1 (proj1d)      : 雙軸 1D 投影 + 5-tap 零斜率高通 + Top-2x2 2D 驗證
      - 方案 2 (pyramid)     : 2x2 原始降採樣金字塔粗搜 + 全解析度 3x3 精修
      - 方案 3 (sparse_probe): 跨幀記憶預抬速度 + 確定性螺旋試探 (<=9 次相關/幀)
    """
    MAX_PROBES = 64

    def __init__(self, mode='off', max_range=16, confirm_frames=2, sim_thd_q6=22, max_acq_frames=24):
        self.mode = parse_landing_mode(mode)
        mr = int(max_range)
        self.max_range = max(2, min(20, mr)) if mr > 0 else 14
        cf = int(confirm_frames)
        self.confirm_frames = cf if cf > 0 else 2
        st = int(sim_thd_q6)
        self.sim_thd_q6 = st if st > 0 else 20
        mf = int(max_acq_frames)
        self.max_acq_frames = mf if mf > 0 else 24

        self.state = 'IDLE'  # 'IDLE', 'ARMED', 'ACQUIRING'
        self.pre_lift_vx = 0
        self.pre_lift_vy = 0
        self.acq_frames = 0
        self.confirm_cnt = 0
        self.cand_vx = 0
        self.cand_vy = 0

        self.has_prev_raw = False
        self.prev_raw = None
        self.prev_roi_w = 0
        self.prev_roi_h = 0

        self.probes = []
        self.probe_idx = 0

        self.total_triggers = 0
        self.total_locks = 0
        self.total_timeouts = 0
        self.last_lock_frames = 0
        self.last_lock_vx = 0
        self.last_lock_vy = 0

    def _add_probe(self, dx, dy, max_r):
        if len(self.probes) >= self.MAX_PROBES:
            return
        if abs(dx) > max_r or abs(dy) > max_r:
            return
        pt = (int(dx), int(dy))
        if pt not in self.probes:
            self.probes.append(pt)

    def _build_sparse_probe_schedule(self, max_r):
        self.probes = []
        self.probe_idx = 0
        self._add_probe(0, 0, max_r)
        if self.pre_lift_vx != 0 or self.pre_lift_vy != 0:
            self._add_probe(self.pre_lift_vx, self.pre_lift_vy, max_r)
            self._add_probe(-self.pre_lift_vx, -self.pre_lift_vy, max_r)
        step = 3
        for d in range(step, max_r + 1, step):
            self._add_probe(d, 0, max_r)
            self._add_probe(-d, 0, max_r)
            self._add_probe(0, d, max_r)
            self._add_probe(0, -d, max_r)
        for ring in range(step, max_r + 1, step):
            for o in range(step, ring + 1, step):
                self._add_probe(ring, o, max_r)
                self._add_probe(ring, -o, max_r)
                self._add_probe(-ring, o, max_r)
                self._add_probe(-ring, -o, max_r)
                if o < ring:
                    self._add_probe(o, ring, max_r)
                    self._add_probe(-o, ring, max_r)
                    self._add_probe(o, -ring, max_r)
                    self._add_probe(-o, -ring, max_r)

    def on_lift(self, cur_vx_q8, cur_vy_q8):
        if self.mode == 'off':
            return
        if self.state == 'IDLE':
            self.pre_lift_vx = sym_round_rshift(int(cur_vx_q8), 8)
            self.pre_lift_vy = sym_round_rshift(int(cur_vy_q8), 8)
        self.state = 'ARMED'
        self.acq_frames = 0
        self.confirm_cnt = 0
        self.cand_vx = 0
        self.cand_vy = 0
        self.has_prev_raw = False

    def save_raw(self, raw_frame):
        if raw_frame is None or raw_frame.size == 0:
            return
        rh, rw = raw_frame.shape
        if rw <= 0 or rh <= 0 or rw > 64 or rh > 64:
            return
        self.prev_raw = np.asarray(raw_frame, dtype=np.int32).copy()
        self.prev_roi_w = int(rw)
        self.prev_roi_h = int(rh)
        self.has_prev_raw = True

    @staticmethod
    def _find_top2_1d_lags(a, b, max_r):
        length = len(a)
        min_ovl = max(8, (length + 1) // 2)
        lags = []
        scores = []
        for d in range(-max_r, max_r + 1):
            i1 = max(0, -d)
            i2 = min(length, length - d)
            n = i2 - i1
            if n < min_ovl:
                continue
            sa = a[i1:i2].astype(np.int64)
            sb = b[i1 + d:i2 + d].astype(np.int64)
            sum_ab = int(np.sum(sa * sb))
            sum_a = int(np.sum(sa))
            sum_b = int(np.sum(sb))
            inv = INV_Q16[n]
            avg_ab = sym_round_rshift(sum_ab * inv, 12)
            avg_a = sym_round_rshift(sum_a * inv, 16)
            avg_b = sym_round_rshift(sum_b * inv, 16)
            sc = avg_ab - (avg_a * avg_b) * 16
            lags.append(d)
            scores.append(sc)
        best1_idx = -1
        best1 = -(1 << 60)
        for k, sc in enumerate(scores):
            if sc > best1:
                best1 = sc
                best1_idx = k
        lag1 = lags[best1_idx] if best1_idx >= 0 else 0
        lag2 = 0
        best2 = -(1 << 60)
        for k, d in enumerate(lags):
            if abs(d - lag1) < 2:
                continue
            if scores[k] > best2:
                best2 = scores[k]
                lag2 = d
        return lag1, lag2

    def _estimate_plan1_proj1d(self, raw_frame, ref_feat, cur_feat, eff_r, has_csbc, eval_cov_fn):
        rh, rw = raw_frame.shape
        fh, fw = cur_feat.shape
        if self.has_prev_raw and self.prev_roi_w == rw and self.prev_roi_h == rh and rw >= 12 and rh >= 12:
            pr = self.prev_raw.astype(np.int64)
            pc = np.asarray(raw_frame, dtype=np.int64)
            px_r = np.sum(pr, axis=0)
            px_c = np.sum(pc, axis=0)
            py_r = np.sum(pr, axis=1)
            py_c = np.sum(pc, axis=1)
            hp_xr = sym_round_rshift_arr(2 * px_r[2:-2] - px_r[:-4] - px_r[4:], 4)
            hp_xc = sym_round_rshift_arr(2 * px_c[2:-2] - px_c[:-4] - px_c[4:], 4)
            hp_yr = sym_round_rshift_arr(2 * py_r[2:-2] - py_r[:-4] - py_r[4:], 4)
            hp_yc = sym_round_rshift_arr(2 * py_c[2:-2] - py_c[:-4] - py_c[4:], 4)
            len_x, len_y = rw - 4, rh - 4
        else:
            ar = np.abs(ref_feat.astype(np.int64))
            ac = np.abs(cur_feat.astype(np.int64))
            hp_xr = np.sum(ar, axis=0)
            hp_xc = np.sum(ac, axis=0)
            hp_yr = np.sum(ar, axis=1)
            hp_yc = np.sum(ac, axis=1)
            len_x, len_y = fw, fh

        rx = max(1, min(eff_r, len_x // 2))
        ry = max(1, min(eff_r, len_y // 2))
        top_x = self._find_top2_1d_lags(hp_xr, hp_xc, rx)
        top_y = self._find_top2_1d_lags(hp_yr, hp_yc, ry)

        score_00 = int(eval_cov_fn(ref_feat, cur_feat, 0, 0, apply_csbc=has_csbc))
        best_sc = score_00
        best_x, best_y = 0, 0

        cands = [(top_x[0], 0), (0, top_y[0])]
        for iy in range(2):
            for ix in range(2):
                cands.append((top_x[ix], top_y[iy]))
        seen = set()
        for cx, cy in cands:
            if (cx == 0 and cy == 0) or (cx, cy) in seen:
                continue
            seen.add((cx, cy))
            sc = int(eval_cov_fn(ref_feat, cur_feat, cx, cy, apply_csbc=has_csbc))
            if sc > best_sc:
                best_sc = sc
                best_x, best_y = cx, cy

        px, py = best_x, best_y
        sum9 = best_sc
        cnt9 = 1
        for dy in range(-1, 2):
            for dx in range(-1, 2):
                if dx == 0 and dy == 0:
                    continue
                ux, uy = px + dx, py + dy
                if abs(ux) > eff_r or abs(uy) > eff_r:
                    continue
                sc = int(eval_cov_fn(ref_feat, cur_feat, ux, uy, apply_csbc=has_csbc))
                sum9 += sc
                cnt9 += 1
                if sc > best_sc:
                    best_sc = sc
                    best_x, best_y = ux, uy
        sharp_ok = (best_sc > 0) and (cnt9 * best_sc - sum9 >= best_sc)
        return best_x, best_y, best_sc, score_00, sharp_ok

    @staticmethod
    def _build_pyramid_2x2_feat(raw):
        raw_i = np.asarray(raw, dtype=np.int64)
        h, w = raw_i.shape
        dw, dh = w // 2, h // 2
        box = (
            raw_i[0:2 * dh:2, 0:2 * dw:2]
            + raw_i[0:2 * dh:2, 1:2 * dw:2]
            + raw_i[1:2 * dh:2, 0:2 * dw:2]
            + raw_i[1:2 * dh:2, 1:2 * dw:2]
        )
        lap = (box[1:-1, 1:-1] << 2) - box[:-2, 1:-1] - box[2:, 1:-1] - box[1:-1, :-2] - box[1:-1, 2:]
        return np.clip(sym_round_rshift_arr(lap, 4), -127, 127).astype(np.int64)

    def _estimate_plan2_pyramid(self, raw_frame, ref_feat, cur_feat, eff_r, has_csbc, eval_cov_fn):
        fh, fw = cur_feat.shape
        pr = self._build_pyramid_2x2_feat(self.prev_raw)
        pc = self._build_pyramid_2x2_feat(raw_frame)
        ph, pw = pr.shape
        coarse_r = max(1, min((eff_r + 1) // 2, min(pw, ph) // 2))

        c_best = -(1 << 60)
        c_x, c_y = 0, 0
        for dy in range(-coarse_r, coarse_r + 1):
            y1, y2 = max(0, -dy), min(ph, ph - dy)
            rh_ov = y2 - y1
            if rh_ov < 4:
                continue
            ih = INV_Q16[rh_ov]
            for dx in range(-coarse_r, coarse_r + 1):
                x1, x2 = max(0, -dx), min(pw, pw - dx)
                rw_ov = x2 - x1
                if rw_ov < 4:
                    continue
                sum_rc = int(np.sum(pr[y1:y2, x1:x2] * pc[y1 + dy:y2 + dy, x1 + dx:x2 + dx]))
                iw = INV_Q16[rw_ov]
                sc = sym_round_rshift(sym_round_rshift(sum_rc * iw, 12) * ih, 12)
                if sc > c_best:
                    c_best = sc
                    c_x, c_y = dx, dy

        rx = min(eff_r, fw // 2)
        ry = min(eff_r, fh // 2)
        base_x = max(-rx, min(rx, c_x * 2))
        base_y = max(-ry, min(ry, c_y * 2))

        score_00 = int(eval_cov_fn(ref_feat, cur_feat, 0, 0, apply_csbc=has_csbc))
        best_sc = score_00
        best_x, best_y = 0, 0
        sum9 = 0
        cnt9 = 0
        for dy in range(-1, 2):
            for dx in range(-1, 2):
                ux, uy = base_x + dx, base_y + dy
                if abs(ux) > rx or abs(uy) > ry:
                    continue
                sc = int(eval_cov_fn(ref_feat, cur_feat, ux, uy, apply_csbc=has_csbc))
                sum9 += sc
                cnt9 += 1
                if sc > best_sc:
                    best_sc = sc
                    best_x, best_y = ux, uy
        sharp_ok = (best_sc > 0) and ((cnt9 <= 1) or (cnt9 * best_sc - sum9 >= best_sc))
        return best_x, best_y, best_sc, score_00, sharp_ok

    def step(self, raw_frame, ref_feat, cur_feat, has_csbc, csbc_max_lag, eval_cov_fn):
        if self.state != 'ACQUIRING':
            return False, 0, 0, False

        fh, fw = cur_feat.shape
        eff_r = self.max_range
        if has_csbc and csbc_max_lag > 0 and eff_r > csbc_max_lag:
            eff_r = csbc_max_lag
        eff_r = max(1, min(eff_r, min(fw, fh) // 2))

        if self.acq_frames == 0 and self.mode == 'sparse_probe':
            self._build_sparse_probe_schedule(eff_r)
        self.acq_frames += 1

        auto_ref = int(eval_cov_fn(ref_feat, ref_feat, 0, 0, apply_csbc=has_csbc))
        auto_cur = int(eval_cov_fn(cur_feat, cur_feat, 0, 0, apply_csbc=has_csbc))

        meas_vx, meas_vy = 0, 0
        meas_sc = -(1 << 60)
        score_00 = 0
        has_score00 = False
        sharp_ok = True

        rh, rw = raw_frame.shape
        if self.confirm_cnt > 0:
            sum9, cnt9 = 0, 0
            for dy in range(-1, 2):
                for dx in range(-1, 2):
                    ux, uy = self.cand_vx + dx, self.cand_vy + dy
                    if abs(ux) > eff_r or abs(uy) > eff_r:
                        continue
                    sc = int(eval_cov_fn(ref_feat, cur_feat, ux, uy, apply_csbc=has_csbc))
                    sum9 += sc
                    cnt9 += 1
                    if ux == 0 and uy == 0:
                        score_00 = sc
                        has_score00 = True
                    if sc > meas_sc:
                        meas_sc, meas_vx, meas_vy = sc, ux, uy
            sharp_ok = (meas_sc > 0) and ((cnt9 <= 1) or (cnt9 * meas_sc - sum9 >= meas_sc))
        elif self.mode == 'proj1d':
            meas_vx, meas_vy, meas_sc, score_00, sharp_ok = self._estimate_plan1_proj1d(
                raw_frame, ref_feat, cur_feat, eff_r, has_csbc, eval_cov_fn
            )
            has_score00 = True
        elif self.mode == 'pyramid' and self.has_prev_raw and self.prev_roi_w == rw and self.prev_roi_h == rh:
            meas_vx, meas_vy, meas_sc, score_00, sharp_ok = self._estimate_plan2_pyramid(
                raw_frame, ref_feat, cur_feat, eff_r, has_csbc, eval_cov_fn
            )
            has_score00 = True
        else:
            if not self.probes:
                self._build_sparse_probe_schedule(eff_r)
            px_p, py_p = self.probes[self.probe_idx % len(self.probes)]
            self.probe_idx += 1
            sum9, cnt9 = 0, 0
            for dy in range(-1, 2):
                for dx in range(-1, 2):
                    ux, uy = px_p + dx, py_p + dy
                    if abs(ux) > eff_r or abs(uy) > eff_r:
                        continue
                    sc = int(eval_cov_fn(ref_feat, cur_feat, ux, uy, apply_csbc=has_csbc))
                    sum9 += sc
                    cnt9 += 1
                    if ux == 0 and uy == 0:
                        score_00 = sc
                        has_score00 = True
                    if sc > meas_sc:
                        meas_sc, meas_vx, meas_vy = sc, ux, uy
            sharp_ok = (meas_sc > 0) and ((cnt9 <= 1) or (cnt9 * meas_sc - sum9 >= meas_sc))

        beat_origin = True
        if abs(meas_vx) > 2 or abs(meas_vy) > 2:
            if not has_score00:
                score_00 = int(eval_cov_fn(ref_feat, cur_feat, 0, 0, apply_csbc=has_csbc))
            beat_origin = (meas_sc > score_00)

        min_auto = min(auto_ref, auto_cur)
        sim_ok = (meas_sc > 0) and (min_auto > 0) and ((meas_sc * 64) >= (min_auto * self.sim_thd_q6))
        if sim_ok and sharp_ok and beat_origin:
            if self.confirm_cnt == 0:
                self.cand_vx, self.cand_vy, self.confirm_cnt = meas_vx, meas_vy, 1
            elif abs(meas_vx - self.cand_vx) <= 2 and abs(meas_vy - self.cand_vy) <= 2:
                self.cand_vx, self.cand_vy = meas_vx, meas_vy
                self.confirm_cnt += 1
            else:
                self.cand_vx, self.cand_vy, self.confirm_cnt = meas_vx, meas_vy, 1

            if self.confirm_cnt >= self.confirm_frames:
                self.state = 'IDLE'
                self.total_locks += 1
                self.last_lock_frames = self.acq_frames
                self.last_lock_vx = self.cand_vx
                self.last_lock_vy = self.cand_vy
                return True, (self.cand_vx << 8), (self.cand_vy << 8), False
        elif self.confirm_cnt > 0:
            self.confirm_cnt = 0

        eff_timeout = self.max_acq_frames
        if self.mode == 'sparse_probe' and self.probes:
            min_full = len(self.probes) + self.confirm_frames
            if eff_timeout < min_full:
                eff_timeout = min_full
        if self.acq_frames >= eff_timeout:
            self.state = 'IDLE'
            self.total_timeouts += 1
            return False, 0, 0, True
        return False, 0, 0, False


def compute_bg_sum_shr4(raw_frame):
    """純整數全幀像素總和右移 4 位 (複用 IC 現有 AE_SUM 全幀累加器，非單像素平均；0 除法、0 乘法、0 額外 LineBuf)"""
    ae_sum = int(np.sum(raw_frame, dtype=np.int32))  # U(P_in+ceil(log2(W*H))) | exact AE_SUM (40x40 U10: U21, 36x36 U8: U19)
    return max(1, ae_sum >> 4)                       # U(P_in+ceil(log2(W*H))-4) | TRUNC >>4 (40x40 U10: U17, 36x36 U8: U15)


def ratio_q8_clamp_2x(num, den):
    """
    複用 frac_div_sat1_round 的純移位減法比例運算 (0 通用除法器, 0 39-bit 乘法器, 僅 5 cycles):
    計算 round((num / den) * 256)，硬性夾限於 [128, 512] (即 [0.5x, 2.0x] in Q.8)；非法輸入 (<=0) 回傳 256。
    """
    n = int(num)
    d = int(den)
    if n <= 0 or d <= 0:
        return 256
    if n >= (d << 1):
        return 512
    if (n << 1) <= d:
        return 128
    # 0.5 < n/d < 2.0 => n < 2*d => frac_div_sat1_round(n, 2*d, 9) == round((n/d)*256)
    return max(128, min(512, frac_div_sat1_round(n, d << 1, frac_bits=9)))


def build_sym_lag_pairs(max_lag):
    """
    建立中心對稱配對表 (對應 41 個 S24 緩衝項目 = 123 B，砍半 81 格 243 B 掃描緩衝):
      index 0..M-1 : ((dy, dx), (-dy, -dx))  (半平面對角配對先行掃描，M = ((2L+1)^2 - 1) // 2; L=4 時 M=40)
      index M      : ((0, 0), None)          (原點置於最後一幀計算，杜絕「早期未去相關髒原點壓過後期乾淨外圍」之時序漏洞！)
    """
    L = int(max_lag)
    pairs = []
    for dy in range(-L, L + 1):
        for dx in range(-L, L + 1):
            if dy < 0 or (dy == 0 and dx < 0):
                pairs.append(((dy, dx), (-dy, -dx)))
    pairs.append(((0, 0), None))
    return pairs


def sym_round_rshift(val, sh):
    """硬體對稱四捨五入算術右移 (Symmetric Round-Half-Up Arithmetic Shift, 無負數偏誤)"""
    if sh <= 0:
        return int(val)
    v = int(val)
    half = 1 << (sh - 1)
    if v >= 0:
        return (v + half) >> sh
    return -((-v + half) >> sh)


def sym_round_rshift_arr(arr, sh):
    """NumPy 整數陣列向量化對稱四捨五入右移 (位元精確等效 sym_round_rshift)"""
    if sh <= 0:
        return arr
    half = 1 << (sh - 1)
    return np.where(arr >= 0, (arr + half) >> sh, -((-arr + half) >> sh))


def frac_div_sat1_round(numer, denom, frac_bits=5):
    """
    純小數雙比較器位元逐次移位減法器 (2-bit/cycle, 無通用硬體除法器):
      - 適用範圍 |numer| < |denom|；若 |numer| >= |denom| 直接飽和回傳 ±(1 << frac_bits) (±1.0)
      - 執行 (frac_bits + 1) / 2 個週期 (frac_bits=5 僅 3 cycles)，並加上保護位做對稱四捨五入至 Q.frac_bits
    """
    if numer == 0 or denom == 0:
        return 0
    sign = -1 if ((numer > 0) ^ (denom > 0)) else 1
    n = abs(int(numer))
    d = abs(int(denom))
    if n >= d:
        return sign * (1 << frac_bits)

    extra = 2 if (frac_bits & 1) == 0 else 1
    fb = frac_bits + extra
    res = 0
    rem = n << fb
    for i in range(fb - 1, -1, -2):
        di = d << i
        dj = d << (i - 1)
        if rem >= di:
            rem -= di
            res += (1 << i)
        if rem >= dj:
            rem -= dj
            res += (1 << (i - 1))

    # 對稱四捨五入至 frac_bits
    if extra == 1:
        q = (res + 1) >> 1
    else:
        q = (res + 2) >> 2
    return sign * q


def csd_bandpass3x7_int(raw_frame, shift_bits=5, feat_bits=8):
    """
    0 硬體乘法器 CSD (Canonical Signed Digit) 3x7 扁長方形零均值帶通濾波器：
      - 原始核僅 6 種絕對權重 {1, 7, 11, 15, 17, 116}，利用四象限對稱先相加再移位加減
      - 輸出經對稱右移 sym_round_rshift_arr(..., shift_bits) 並飽和截斷至 signed feat_bits ([-lim, +lim])
    回傳: (feat_int32, sat_cnt, total_pix, max_acc, ovf_cnt)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape

    s1 = (
        x[0:h - 2, 0:w - 6] + x[0:h - 2, 6:w]
        + x[2:h, 0:w - 6] + x[2:h, 6:w]
        + x[1:h - 1, 0:w - 6] + x[1:h - 1, 6:w]
    )
    s11 = (
        x[0:h - 2, 1:w - 5] + x[0:h - 2, 5:w - 1]
        + x[2:h, 1:w - 5] + x[2:h, 5:w - 1]
    )
    s15 = (
        x[0:h - 2, 2:w - 4] + x[0:h - 2, 4:w - 2]
        + x[2:h, 2:w - 4] + x[2:h, 4:w - 2]
    )
    s7 = (
        x[0:h - 2, 3:w - 3] + x[2:h, 3:w - 3]
        + x[1:h - 1, 2:w - 4] + x[1:h - 1, 4:w - 2]
    )
    s17 = x[1:h - 1, 1:w - 5] + x[1:h - 1, 5:w - 1]
    s116 = x[1:h - 1, 3:w - 3]

    # 純移位加減 (0 Hardware Multipliers!)
    t7 = (s7 << 3) - s7
    t11 = (s11 << 3) + (s11 << 1) + s11
    t15 = (s15 << 4) - s15
    t17 = (s17 << 4) + s17
    t116 = (s116 << 7) - (s116 << 3) - (s116 << 2)
    acc = t116 + t7 - s1 - t11 - t15 - t17  # S(P_in+9) (1s+(P_in+8)i+0f) | exact CSD acc (U8: S17, U10: S19, chk S20)

    max_acc = int(np.max(np.abs(acc)))
    # S20 累加器範圍檢查 [-524288, +524287]
    ovf_cnt = int(np.sum((acc > ((1 << 19) - 1)) | (acc < -(1 << 19))))

    q = sym_round_rshift_arr(acc, shift_bits)        # S(P_in+9-shift) | SYM_ROUND >>FeatureShift
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)  # S(N) (1s+(N-1)i+0f) | SAT [-lim, +lim]
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def corner3x3_int(raw_frame, shift_bits=2, feat_bits=4, flat_bias=2, acc_bits=16):
    """
    純整數 4 方向抗重複條紋二階差分濾波器 (0 乘法器):
      - 利用 0/45/90/135 四方向二階差分 (2*c - a - b，僅左移 <<1 與加減) 抑制布質滑鼠墊週期條紋
      - 在有效區域 [1:h-1, 1:w-1] 計算，僅需 2 條 Line Buffer (與 3x7 100% 共用！)
    回傳: (feat_int32, sat_cnt, total_pix, max_acc, ovf_cnt)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape
    c = x[1:h - 1, 1:w - 1]
    c2 = c << 1

    c000 = c2 - x[0:h - 2, 1:w - 1] - x[2:h, 1:w - 1]
    c090 = c2 - x[1:h - 1, 0:w - 2] - x[1:h - 1, 2:w]
    c045 = c2 - x[0:h - 2, 0:w - 2] - x[2:h, 2:w]
    c135 = c2 - x[0:h - 2, 2:w] - x[2:h, 0:w - 2]

    no_align = sym_round_rshift_arr(c045 + c135, 1)
    abs_stack = np.stack([np.abs(c000), np.abs(c045), np.abs(c090), np.abs(c135)], axis=-1)
    max_abs = np.max(abs_stack, axis=-1)
    min_abs = np.min(abs_stack, axis=-1)

    cond = (max_abs - min_abs) > (np.abs(no_align) + int(flat_bias))
    out = np.where(cond, min_abs, no_align).astype(np.int32)  # S(P_in+2) (standalone) / S(P_in+6) (ctrl) | exact 2nd-diff

    max_acc = int(np.max(np.abs(out)))
    # S{acc_bits} 累加器範圍檢查 (預設 S16: [-32768, +32767]；串聯級聯可用 S20)
    acc_hi = (1 << (acc_bits - 1)) - 1
    acc_lo = -(1 << (acc_bits - 1))
    ovf_cnt = int(np.sum((out > acc_hi) | (out < acc_lo)))

    q = sym_round_rshift_arr(out, shift_bits)        # S(acc-shift) | SYM_ROUND >>FeatureShift
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)  # S(N) (1s+(N-1)i+0f) | SAT [-lim, +lim]
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def same_sign_corner3x3_int(raw_frame, shift_bits=1, feat_bits=4, acc_bits=16):
    """
    方案 C: 極簡零乘法、零 abs() 電路之 4 軸同號極值抗條紋核 (2 條 Line Buffer):
      - 計算 0/90/45/135 四方向二階差分 (對角 >>1 補償 sqrt(2) 距離增益)
      - 取有號 lo = min(4 axes), hi = max(4 axes):
          lo > 0 -> +lo (全方向凹向下亮點)
          hi < 0 -> +hi (全方向凹向上暗點，保留負號)
          否則   -> 0   (1D 條紋與一正一負鞍點散粒雜訊同步歸零)
      - valid -> (h-2, w-2), 理論累加器 S(P_in+2)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape
    c2 = x[1:h - 1, 1:w - 1] << 1
    d000 = c2 - x[0:h - 2, 1:w - 1] - x[2:h, 1:w - 1]
    d090 = c2 - x[1:h - 1, 0:w - 2] - x[1:h - 1, 2:w]
    d045 = sym_round_rshift_arr(c2 - x[0:h - 2, 0:w - 2] - x[2:h, 2:w], 1)
    d135 = sym_round_rshift_arr(c2 - x[0:h - 2, 2:w] - x[2:h, 0:w - 2], 1)

    lo = np.minimum(np.minimum(d000, d090), np.minimum(d045, d135))
    hi = np.maximum(np.maximum(d000, d090), np.maximum(d045, d135))
    out = np.where(lo > 0, lo, np.where(hi < 0, hi, 0)).astype(np.int32)

    max_acc = int(np.max(np.abs(out))) if out.size > 0 else 0
    acc_hi = (1 << (acc_bits - 1)) - 1
    acc_lo = -(1 << (acc_bits - 1))
    ovf_cnt = int(np.sum((out > acc_hi) | (out < acc_lo)))

    q = sym_round_rshift_arr(out, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def _hessian_components_3x3(x):
    """提取 3x3 視窗之 0-mul 2D Hessian 分量 (m2, u2, v2_125x, r2)"""
    h, w = x.shape
    c = x[1:h - 1, 1:w - 1]
    n_s = x[0:h - 2, 1:w - 1] + x[2:h, 1:w - 1]
    w_e = x[1:h - 1, 0:w - 2] + x[1:h - 1, 2:w]
    m2 = (c << 2) - (n_s + w_e)
    u2 = n_s - w_e
    v_raw = x[0:h - 2, 0:w - 2] + x[2:h, 2:w] - x[0:h - 2, 2:w] - x[2:h, 0:w - 2]
    v2 = sym_round_rshift_arr(v_raw, 1)
    v2 = v2 + sym_round_rshift_arr(v2, 2)  # 1.25x 高頻離散對角頻散補償 (0-mul)
    au = np.abs(u2)
    av = np.abs(v2)
    mx = np.maximum(au, av)
    mn = np.minimum(au, av)
    # 0-mul Alpha-Max-Beta-Min: max + (3/8)*min
    r2 = mx + sym_round_rshift_arr((mn << 1) + mn, 3)
    return m2, u2, v2, r2


def hessian_shrink3x3_int(raw_frame, shift_bits=2, feat_bits=4, over_sh=0, deadzone=0, acc_bits=16):
    """
    方案 B: 0 硬體乘法器 360° 旋轉不變 2D Hessian 特徵值收縮核 (2 條 Line Buffer):
      - 利用 |2m| - 2R 逼近 2*|lambda_min|，對任意角度 (含 22.5°/30°/45°) 1D 條紋全向歸零
      - 保留原始有號極性並同步抑制一正一負鞍點雜訊；valid -> (h-2, w-2), S(P_in+3)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    m2, _, _, r2 = _hessian_components_3x3(x)
    thr = r2 + (r2 >> int(over_sh)) + int(deadzone) if (over_sh > 0 or deadzone > 0) else r2
    diff = np.maximum(0, np.abs(m2) - thr)
    out = np.where(m2 >= 0, diff, -diff).astype(np.int32)

    max_acc = int(np.max(np.abs(out))) if out.size > 0 else 0
    acc_hi = (1 << (acc_bits - 1)) - 1
    acc_lo = -(1 << (acc_bits - 1))
    ovf_cnt = int(np.sum((out > acc_hi) | (out < acc_lo)))

    q = sym_round_rshift_arr(out, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def box2_hessian_shrink_int(raw_frame, shift_bits=4, feat_bits=4, over_sh=0, deadzone=0):
    """
    方案 B + box2: 3 條 Line Buffer (1+2) 雙級 0-mul 全向抗條紋核:
      - Stage 1: box2 平滑高頻單像素散粒雜訊
      - Stage 2: hessian_shrink3x3_int (1.25v 補償)，valid -> (h-3, w-3), S(P_in+5)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
    return hessian_shrink3x3_int(
        b, shift_bits=shift_bits, feat_bits=feat_bits,
        over_sh=over_sh, deadzone=deadzone, acc_bits=18
    )


def star8_samesign5x5_int(raw_frame, shift_bits=3, feat_bits=4):
    """
    路線二: 5x5 八軸馬步星形同號極值抗條紋核 (4 條 Line Buffer, 0 乘法, 0 abs):
      - 於半徑 r~2 圓環取 0°/26.6°/45°/63.4°/90°/116.6°/135°/153.4° 八方向二階差分
      - 最大角度間隙由 22.5° 砍半至 11.25°，理論條紋漏網上限降至 3.8%
      - valid -> (h-4, w-4), S(P_in+3)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape
    c2 = x[2:h - 2, 2:w - 2] << 1
    axes = [
        (c2 - x[0:h - 4, 2:w - 2] - x[4:h,     2:w - 2]),
        (c2 - x[2:h - 2, 0:w - 4] - x[2:h - 2, 4:w    ]),
        (c2 - x[1:h - 3, 1:w - 3] - x[3:h - 1, 3:w - 1]) << 1,
        (c2 - x[1:h - 3, 3:w - 1] - x[3:h - 1, 1:w - 3]) << 1,
        (c2 - x[0:h - 4, 1:w - 3] - x[4:h,     3:w - 1]),
        (c2 - x[0:h - 4, 3:w - 1] - x[4:h,     1:w - 3]),
        (c2 - x[1:h - 3, 0:w - 4] - x[3:h - 1, 4:w    ]),
        (c2 - x[3:h - 1, 0:w - 4] - x[1:h - 3, 4:w    ]),
    ]
    lo = axes[0]
    hi = axes[0]
    for a in axes[1:]:
        lo = np.minimum(lo, a)
        hi = np.maximum(hi, a)
    out = np.where(lo > 0, lo, np.where(hi < 0, hi, 0)).astype(np.int32)

    max_acc = int(np.max(np.abs(out))) if out.size > 0 else 0
    ovf_cnt = int(np.sum((out > 32767) | (out < -32768)))

    q = sym_round_rshift_arr(out, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def box2_extrema8_int(raw_frame, shift_bits=3, feat_bits=4):
    """
    路線三: box2 + 8 鄰域孤立峰谷形態學殘差核 (3 條 Line Buffer, 0 乘法, 0 abs):
      - 僅放行嚴格高於周圍 8 鄰居之 2D 孤立亮峰 +(c - max8) 或嚴格低於 8 鄰居之孤立暗谷 -(min8 - c)
      - valid -> (h-3, w-3), S(P_in+2)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
    h, w = b.shape
    c = b[1:h - 1, 1:w - 1]
    nb = [
        b[0:h - 2, 0:w - 2], b[0:h - 2, 1:w - 1], b[0:h - 2, 2:w],
        b[1:h - 1, 0:w - 2],                      b[1:h - 1, 2:w],
        b[2:h,     0:w - 2], b[2:h,     1:w - 1], b[2:h,     2:w],
    ]
    mx8 = nb[0]
    mn8 = nb[0]
    for arr in nb[1:]:
        mx8 = np.maximum(mx8, arr)
        mn8 = np.minimum(mn8, arr)
    hi_res = c - mx8
    lo_res = c - mn8
    out = np.where(hi_res > 0, hi_res, np.where(lo_res < 0, lo_res, 0)).astype(np.int32)

    max_acc = int(np.max(np.abs(out))) if out.size > 0 else 0
    ovf_cnt = int(np.sum((out > 32767) | (out < -32768)))

    q = sym_round_rshift_arr(out, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def box2_saddle3_int(raw_frame, shift_bits=5, feat_bits=4):
    """
    2602 對照組濾波器: 純整數 box2 + saddle3 (無 4-Corner, 0 乘法器):
      - Stage 1: box2 (2x2 純加法總和, valid -> (h-1, w-1))
      - Stage 2: saddle3 ([[-1,0,1],[0,0,0],[1,0,-1]] 純加減, valid -> (h-3, w-3), S16 累加器檢查)
    硬體代價: 僅需 3 條 Line Buffer (1+2)，省去 4 組 Corner 濾波器，0 乘法器。
    回傳: (feat_int32, sat_cnt, total_pix, max_acc, ovf_cnt)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]    # U(P_in+2) (0s+(P_in+2)i+0f) | exact 2x2 box sum (1 LB)
    s = (b[:-2, 2:] + b[2:, :-2]) - (b[:-2, :-2] + b[2:, 2:])  # S(P_in+4) (1s+(P_in+3)i+0f) | exact saddle3 (2 LB, chk S16)

    max_acc = int(np.max(np.abs(s)))
    # S16 檢查 [-32768, +32767] (10-bit 像素理論上限 8184)
    ovf_cnt = int(np.sum((s > 32767) | (s < -32768)))

    q = sym_round_rshift_arr(s, shift_bits)          # S(P_in+4-shift) | SYM_ROUND >>FeatureShift
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)  # S(N) (1s+(N-1)i+0f) | SAT [-lim, +lim]
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def csd_bandpass3x7_r0_int(raw_frame, shift_bits=5, feat_bits=8):
    """
    0 硬體乘法器 CSD 逐列零和 3x7 雙消失矩帶通濾波器:
      - Row0/2 = [4, -4, -8, 16, -8, -4, 4] (row_sum=0, 消滅水平 Row-FPN 與二次光暈)
      - Row1   = [6, -20, 0, 28, 0, -20, 6] (row_sum=0, L1=176)
      - 僅需 2 條 Line Buffer，累加器 S20 檢查，valid -> (h-2, w-6)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape

    s0_p4 = (
        x[0:h - 2, 0:w - 6] + x[0:h - 2, 6:w]
        + x[2:h, 0:w - 6] + x[2:h, 6:w]
    )
    s0_m4 = (
        x[0:h - 2, 1:w - 5] + x[0:h - 2, 5:w - 1]
        + x[2:h, 1:w - 5] + x[2:h, 5:w - 1]
    )
    s0_m8 = (
        x[0:h - 2, 2:w - 4] + x[0:h - 2, 4:w - 2]
        + x[2:h, 2:w - 4] + x[2:h, 4:w - 2]
    )
    s0_p16 = x[0:h - 2, 3:w - 3] + x[2:h, 3:w - 3]

    s1_p6 = x[1:h - 1, 0:w - 6] + x[1:h - 1, 6:w]
    s1_m20 = x[1:h - 1, 1:w - 5] + x[1:h - 1, 5:w - 1]
    s1_p28 = x[1:h - 1, 3:w - 3]

    acc = (
        (s0_p16 << 4) + (s0_p4 << 2) - (s0_m4 << 2) - (s0_m8 << 3)
        + (s1_p28 << 5) - (s1_p28 << 2)
        + (s1_p6 << 2) + (s1_p6 << 1)
        - (s1_m20 << 4) - (s1_m20 << 2)
    )

    max_acc = int(np.max(np.abs(acc)))
    ovf_cnt = int(np.sum((acc > ((1 << 19) - 1)) | (acc < -(1 << 19))))

    q = sym_round_rshift_arr(acc, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def box2_lap4_int(raw_frame, shift_bits=5, feat_bits=4):
    """
    0 硬體乘法器 等向微塵強化濾波器: box2 + 4-neighbor Laplacian
      - Stage 1: box2 (2x2 純加法總和, valid -> (h-1, w-1), 1 LB)
      - Stage 2: 4*center - N - S - W - E (valid -> (h-3, w-3), 2 LB, L1=16, chk S16)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
    acc = (
        (b[1:-1, 1:-1] << 2)
        - b[:-2, 1:-1] - b[2:, 1:-1]
        - b[1:-1, :-2] - b[1:-1, 2:]
    )
    max_acc = int(np.max(np.abs(acc)))
    ovf_cnt = int(np.sum((acc > 32767) | (acc < -32768)))

    q = sym_round_rshift_arr(acc, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def box2_lap8_int(raw_frame, shift_bits=5, feat_bits=4):
    """
    0 硬體乘法器 等向微塵強化濾波器: box2 + 8-neighbor Laplacian
      - Stage 1: box2 (2x2 純加法總和, valid -> (h-1, w-1), 1 LB)
      - Stage 2: 8*center - ring8 (valid -> (h-3, w-3), 2 LB, L1=40, chk S18)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
    ring8 = (
        b[:-2, :-2] + b[:-2, 1:-1] + b[:-2, 2:]
        + b[1:-1, :-2] + b[1:-1, 2:]
        + b[2:, :-2] + b[2:, 1:-1] + b[2:, 2:]
    )
    acc = (b[1:-1, 1:-1] << 3) - ring8
    max_acc = int(np.max(np.abs(acc)))
    ovf_cnt = int(np.sum((acc > ((1 << 17) - 1)) | (acc < -(1 << 17))))

    q = sym_round_rshift_arr(acc, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def dog5x5_zn_int(raw_frame, shift_bits=5, feat_bits=4):
    """
    0 硬體乘法器 5x5 零均值等向高斯差分 (DoG) 濾波器:
      [[ 0,-1,-2,-1, 0],
       [-1, 0, 2, 0,-1],
       [-2, 2, 8, 2,-2],
       [-1, 0, 2, 0,-1],
       [ 0,-1,-2,-1, 0]]
      - 權重均為 {±1, ±2, +8} (純移位加減, 0 mul, 4 LB, valid -> (h-4, w-4), L1=32, chk S18)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape
    s_p8 = x[2:h - 2, 2:w - 2]
    s_p2 = (
        x[1:h - 3, 2:w - 2] + x[3:h - 1, 2:w - 2]
        + x[2:h - 2, 1:w - 3] + x[2:h - 2, 3:w - 1]
    )
    s_m1 = (
        x[0:h - 4, 1:w - 3] + x[0:h - 4, 3:w - 1]
        + x[1:h - 3, 0:w - 4] + x[1:h - 3, 4:w]
        + x[3:h - 1, 0:w - 4] + x[3:h - 1, 4:w]
        + x[4:h, 1:w - 3] + x[4:h, 3:w - 1]
    )
    s_m2 = (
        x[0:h - 4, 2:w - 2] + x[4:h, 2:w - 2]
        + x[2:h - 2, 0:w - 4] + x[2:h - 2, 4:w]
    )
    acc = (s_p8 << 3) + (s_p2 << 1) - (s_m2 << 1) - s_m1
    max_acc = int(np.max(np.abs(acc)))
    ovf_cnt = int(np.sum((acc > ((1 << 17) - 1)) | (acc < -(1 << 17))))

    q = sym_round_rshift_arr(acc, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def wide_dog5x5_int(raw_frame, shift_bits=5, feat_bits=4):
    """
    0 硬體乘法器 5x5 寬頻等向高斯差分 (Wide DoG) 濾波器:
      [[-1,-2,-3,-2,-1],
       [-2, 2, 4, 2,-2],
       [-3, 4, 8, 4,-3],
       [-2, 2, 4, 2,-2],
       [-1,-2,-3,-2,-1]]
      - 權重為 {-1,-2,-3,+2,+4,+8} (純移位加減, 0 mul, 4 LB, valid -> (h-4, w-4), L1=64, chk S18)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    h, w = x.shape
    s_p8 = x[2:h - 2, 2:w - 2]
    s_p4 = (
        x[1:h - 3, 2:w - 2] + x[3:h - 1, 2:w - 2]
        + x[2:h - 2, 1:w - 3] + x[2:h - 2, 3:w - 1]
    )
    s_p2 = (
        x[1:h - 3, 1:w - 3] + x[1:h - 3, 3:w - 1]
        + x[3:h - 1, 1:w - 3] + x[3:h - 1, 3:w - 1]
    )
    s_m1 = (
        x[0:h - 4, 0:w - 4] + x[0:h - 4, 4:w]
        + x[4:h, 0:w - 4] + x[4:h, 4:w]
    )
    s_m2 = (
        x[0:h - 4, 1:w - 3] + x[0:h - 4, 3:w - 1]
        + x[1:h - 3, 0:w - 4] + x[1:h - 3, 4:w]
        + x[3:h - 1, 0:w - 4] + x[3:h - 1, 4:w]
        + x[4:h, 1:w - 3] + x[4:h, 3:w - 1]
    )
    s_m3 = (
        x[0:h - 4, 2:w - 2] + x[4:h, 2:w - 2]
        + x[2:h - 2, 0:w - 4] + x[2:h - 2, 4:w]
    )
    acc = (
        (s_p8 << 3) + (s_p4 << 2) + (s_p2 << 1)
        - s_m1 - (s_m2 << 1) - ((s_m3 << 1) + s_m3)
    )
    max_acc = int(np.max(np.abs(acc)))
    ovf_cnt = int(np.sum((acc > ((1 << 17) - 1)) | (acc < -(1 << 17))))

    q = sym_round_rshift_arr(acc, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def optnavi_ctrl_int(raw_frame, shift_bits=5, feat_bits=8, flat_bias=0):
    """
    純整數 OptNavi 原廠對照組濾波器 (0 乘法器):
      - Stage 1: box2 (2x2 純加法總和, valid -> (h-1, w-1))
      - Stage 2: saddle3 ([[-1,0,1],[0,0,0],[1,0,-1]] 純加減, valid -> (h-3, w-3))
      - Stage 3: corner3x3_int (4-Corner 抗鋸齒, flat_bias=0, valid -> (h-5, w-5), S20 累加器檢查)
    硬體代價: 雙級串聯共需 5 條 Line Buffer (1+2+2)，0 乘法器。
    回傳: (feat_int32, sat_cnt, total_pix, max_acc, ovf_cnt)
    """
    x = np.asarray(raw_frame, dtype=np.int32)
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
    s = (b[:-2, 2:] + b[2:, :-2]) - (b[:-2, :-2] + b[2:, 2:])
    return corner3x3_int(
        s, shift_bits=shift_bits, feat_bits=feat_bits, flat_bias=flat_bias, acc_bits=20
    )


def compute_squal_lap_var_q8(feat_int, return_ovf=False):
    """
    純整數 3x3 Laplacian 變異數計算 (用於非 CSBC 模式 SQUAL，不依賴浮點數):
    平方前對 lap 右移 >>2 避免 8-bit 特徵下 sum_l2 * iw 突破 32/40-bit，並附顯式 S32/S40 溢位檢查。
    """
    x = np.asarray(feat_int, dtype=np.int32)
    h, w = x.shape
    if h < 4 or w < 4:
        return (0, 0) if return_ovf else 0
    lap = (x[1:h - 1, 1:w - 1] << 2) - x[0:h - 2, 1:w - 1] - x[2:h, 1:w - 1] - x[1:h - 1, 0:w - 2] - x[1:h - 1, 2:w]
    # 右移 >>2 確保平方累加嚴格落在 S32 內、乘 iw 嚴格落在 S40 內
    lap_s = sym_round_rshift_arr(lap, 2)
    lh, lw = lap_s.shape
    iw, ih = INV_Q16[lw], INV_Q16[lh]
    sum_l = int(np.sum(lap_s))
    sum_l2 = int(np.sum(lap_s * lap_s))
    ovf = 0
    if abs(sum_l2) > ((1 << 31) - 1):
        ovf += 1
    mul_l2 = sum_l2 * iw
    if abs(mul_l2) > ((1 << 39) - 1):
        ovf += 1
    avg_l2 = sym_round_rshift(sym_round_rshift(mul_l2, 12) * ih, 12)
    avg_l = sym_round_rshift(sym_round_rshift(sum_l * iw, 12) * ih, 12)
    val = max(0, avg_l2 - sym_round_rshift(avg_l * avg_l, 8))  # Q.8 format (scaled by 1/16)
    return (val, ovf) if return_ovf else val


def mul_shift_add_signed(a, b, mag_bits=6):
    """
    0 硬體乘法器逐位元移位加法乘法器 (供 CLZ S7/S8 硬體驗證，mag_bits 週期):
      - 對任意有號數 a, b (|b| < 2^mag_bits)，數學與位元結果 100% 等價於 a * b。
    """
    va = int(a)
    vb = int(b)
    if va == 0 or vb == 0:
        return 0
    neg = (vb < 0)
    ub = -vb if neg else vb
    acc = 0
    for bit in range(int(mag_bits)):
        if (ub >> bit) & 1:
            acc += (va << bit)
    return -acc if neg else acc


def subpel_parabolic_2d_fixed(patch_int, subpel_bit=5, return_meta=False, bw_out=None, clz_mag_bits=12):
    """
    全整數 2D 橢圓拋物面最小平方法次像素峰值求解 (0 通用除法器, CLZ 動態正規化 -> Cramer's Rule -> frac_div_sat1_round):
      數學公式對應 (浮點最小平方法係數全部同乘 12 免除 /6 與 /4)：
        - a1..a4 原為 /6 -> *2；a5 原為 /4 -> *3；駐點方程 2*a3*x + a5*y = -a1, a5*x + 2*a4*y = -a2
        - 對應線性係數 d_x = -2*a3_fixed, d_y = -2*a4_fixed，故 det = 4*a3*a4 - a5^2
      位寬規格 (輸入 patch_int 為 P-bit 有號數，支援 clz_mag_bits ∈ {6, 7, 8, 9, 10, 12})：
        - 原始係數最壞位寬: a1/a2/a5 為 S(P+4), a3/a4 為 S(P+5) (d_x/d_y 為 S(P+6))
        - 經 CLZ 動態右移 sh = max(0, bit_length(m) - clz_mag_bits) 壓進 S(clz_mag_bits+1):
            clz_mag_bits=6  -> CLZ S7  ([-63,  +63],  6-cycle shift-add 0-mul / 7x7, det S16, num S15)
            clz_mag_bits=7  -> CLZ S8  ([-127, +127], 8x8 乘 / 7-cyc shift-add,     det S18, num S17)
            clz_mag_bits=8  -> CLZ S9  ([-255, +255],  9x9 乘, det S20, num S19)
            clz_mag_bits=9  -> CLZ S10 ([-511, +511], 10x10 乘, det S22, num S21)
            clz_mag_bits=10 -> CLZ S11 ([-1023,+1023],11x11 乘, det S24, num S23)
            clz_mag_bits=12 -> CLZ S13 ([-4095,+4095],13x13 乘, det S28, num S27) [預設]
        - 最終輸出: Q.5 ([-16, +16] = S6: 1s+0i+5f，單位 1/32 px)
    回傳:
      return_meta=False: (dx_q, dy_q, used_fallback_1d)
      return_meta=True : (dx_q, dy_q, used_fallback_1d, abs_det, ovf_cnt)
    """
    z = patch_int
    a1 = 2 * int(z[0, 2] - z[0, 0] + z[1, 2] - z[1, 0] + z[2, 2] - z[2, 0])  # S(P+4) (1s+(P-5)i+8f) | exact 0-mul
    a2 = 2 * int(z[2, 0] - z[0, 0] + z[2, 1] - z[0, 1] + z[2, 2] - z[0, 2])  # S(P+4) (1s+(P-5)i+8f) | exact 0-mul
    a3 = 2 * int(
        (int(z[0, 2]) + int(z[0, 0]) - 2 * int(z[0, 1]))
        + (int(z[1, 2]) + int(z[1, 0]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[2, 0]) - 2 * int(z[2, 1]))
    )  # S(P+5) (1s+(P-4)i+8f) | exact 0-mul (d_x = -2*a3: S(P+6))
    a4 = 2 * int(
        (int(z[2, 0]) + int(z[0, 0]) - 2 * int(z[1, 0]))
        + (int(z[2, 1]) + int(z[0, 1]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[0, 2]) - 2 * int(z[1, 2]))
    )  # S(P+5) (1s+(P-4)i+8f) | exact 0-mul (d_y = -2*a4: S(P+6))
    a5 = 3 * int(int(z[2, 2]) - int(z[2, 0]) - int(z[0, 2]) + int(z[0, 0]))  # S(P+4) (1s+(P-5)i+8f) | exact 0-mul
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(a3) << 1, abs(a4) << 1)

    # CLZ 動態正規化：將 a1..a5 壓進 S(clz_mag_bits+1) ([-max_mag, +max_mag])
    mag_bits = int(clz_mag_bits)
    max_mag = (1 << mag_bits) - 1
    m = max(abs(a1), abs(a2), abs(a3), abs(a4), abs(a5))
    sh = max(0, m.bit_length() - mag_bits)
    if sh > 0:
        a1 = max(-max_mag, min(max_mag, sym_round_rshift(a1, sh)))  # S(mag_bits+1) | SYM_ROUND >>sh + SAT
        a2 = max(-max_mag, min(max_mag, sym_round_rshift(a2, sh)))  # S(mag_bits+1) | SYM_ROUND >>sh + SAT
        a3 = max(-max_mag, min(max_mag, sym_round_rshift(a3, sh)))  # S(mag_bits+1) | SYM_ROUND >>sh + SAT
        a4 = max(-max_mag, min(max_mag, sym_round_rshift(a4, sh)))  # S(mag_bits+1) | SYM_ROUND >>sh + SAT
        a5 = max(-max_mag, min(max_mag, sym_round_rshift(a5, sh)))  # S(mag_bits+1) | SYM_ROUND >>sh + SAT

    det = 4 * a3 * a4 - a5 * a5  # S(2*mag_bits+4) | (mag_bits+1)x(mag_bits+1) mul (reused 6 cyc)
    if bw_out is not None:
        bw_out['det_or_den'] = abs(det)
    lim = 1 << (subpel_bit - 1)  # ±0.5 px in Q.subpel_bit
    det_bits = 2 * mag_bits + 4
    num_bits = 2 * mag_bits + 3
    det_hi = (1 << (det_bits - 1)) - 1
    det_lo = -(1 << (det_bits - 1))
    num_hi = (1 << (num_bits - 1)) - 1
    num_lo = -(1 << (num_bits - 1))
    ovf = 1 if (det > det_hi or det < det_lo) else 0

    if det <= 0 or a3 >= 0 or a4 >= 0:
        # 單軸平坦或鞍點時，安全退回具凹向保護的 1D 拋物線 (使用 frac_div_sat1_round)
        def _p1d(s1, s2, s3):
            den = 2 * (2 * int(s2) - int(s1) - int(s3))
            if den <= 0:
                return 0
            num = int(s3) - int(s1)
            v = frac_div_sat1_round(num, den, frac_bits=subpel_bit)
            return max(-lim, min(lim, v))

        dx_fb = _p1d(z[1, 0], z[1, 1], z[1, 2])
        dy_fb = _p1d(z[0, 1], z[1, 1], z[2, 1])
        if return_meta:
            return dx_fb, dy_fb, True, abs(det), ovf
        return dx_fb, dy_fb, True

    num_x = -2 * a4 * a1 + a5 * a2  # S(2*mag_bits+3) | (mag_bits+1)x(mag_bits+1) mul
    num_y = -2 * a3 * a2 + a5 * a1  # S(2*mag_bits+3) | (mag_bits+1)x(mag_bits+1) mul
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(det), abs(num_x), abs(num_y))
    if num_x > num_hi or num_x < num_lo:
        ovf += 1
    if num_y > num_hi or num_y < num_lo:
        ovf += 1
    dx_q = frac_div_sat1_round(num_x, det, frac_bits=subpel_bit)  # S7 (1s+1i+5f) | 2b/cyc shift-sub
    dy_q = frac_div_sat1_round(num_y, det, frac_bits=subpel_bit)  # S7 (1s+1i+5f) | 2b/cyc shift-sub
    dx_out = max(-lim, min(lim, dx_q))  # S6 (1s+0i+5f) | SAT [-16, +16] (+-0.5 px)
    dy_out = max(-lim, min(lim, dy_q))  # S6 (1s+0i+5f) | SAT [-16, +16] (+-0.5 px)
    if return_meta:
        return dx_out, dy_out, False, abs(det), ovf
    return dx_out, dy_out, False


def _extract_parabolic_linear_sys(z):
    """
    提取 3x3 曲面之 2D 拋物面線性聯立方程係數 (0 乘法器，純加減移位):
      聯立方程: d_x * x - a5 * y = a1,  -a5 * x + d_y * y = a2
      數學公式對應 (所有係數皆由浮點最小平方法同乘 12，原 a1..a4 的 /6 -> *2，a5 的 /4 -> *3)：
        - a1 = 2 * sum(z[:,2] - z[:,0]),  a2 = 2 * sum(z[2,:] - z[0,:])
        - d_x = -2 * a3_fixed = 4 * sum(2*z[:,1] - z[:,2] - z[:,0])  (>0 表 X 軸凹向下)
        - d_y = -2 * a4_fixed = 4 * sum(2*z[1,:] - z[2,:] - z[0,:])  (>0 表 Y 軸凹向下)
        - a5 = 3 * (z[2,2] - z[2,0] - z[0,2] + z[0,0])
      位寬規格 (當輸入 patch_int 為 P-bit 有號數):
        - a1 / a2 / a5 最壞位寬: S(P+4)
        - d_x / d_y 最壞位寬   : S(P+6)
    """
    a1 = (int(z[0, 2]) - int(z[0, 0]) + int(z[1, 2]) - int(z[1, 0]) + int(z[2, 2]) - int(z[2, 0])) << 1  # S(P+4) | exact 0-mul
    a2 = (int(z[2, 0]) - int(z[0, 0]) + int(z[2, 1]) - int(z[0, 1]) + int(z[2, 2]) - int(z[0, 2])) << 1  # S(P+4) | exact 0-mul
    dx_sum = (
        (2 * int(z[0, 1]) - int(z[0, 2]) - int(z[0, 0]))
        + (2 * int(z[1, 1]) - int(z[1, 2]) - int(z[1, 0]))
        + (2 * int(z[2, 1]) - int(z[2, 2]) - int(z[2, 0]))
    )
    dy_sum = (
        (2 * int(z[1, 0]) - int(z[2, 0]) - int(z[0, 0]))
        + (2 * int(z[1, 1]) - int(z[2, 1]) - int(z[0, 1]))
        + (2 * int(z[1, 2]) - int(z[2, 2]) - int(z[0, 2]))
    )
    d_x = dx_sum << 2                                                     # S(P+6) | exact 0-mul (-2*a3)
    d_y = dy_sum << 2                                                     # S(P+6) | exact 0-mul (-2*a4)
    d_diag = int(z[2, 2]) - int(z[2, 0]) - int(z[0, 2]) + int(z[0, 0])
    a5 = (d_diag << 1) + d_diag                                           # S(P+4) | exact 0-mul (3*d_diag)
    return a1, a2, d_x, d_y, a5


def subpel_parabolic_1d_proj_fixed(patch_int, subpel_bit=5, bw_out=None):
    """
    2602 化簡階梯 1: 3x3 投影 1D 拋物線 (略去交叉項 a5，0 乘法器，僅 2 次 frac_div_sat1_round，~500 gates)
      - 係數來源: _extract_parabolic_linear_sys (浮點最小平方法同乘 12，d_x=-2*a3_fixed, d_y=-2*a4_fixed)
      - 計算式: x = a1 / d_x,  y = a2 / d_y
      - 位寬: 輸入 P-bit -> a1/a2: S(P+4), d_x/d_y: S(P+6) -> 輸出 Q.5 ([-16, +16] = S6: 1s+0i+5f)
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))
        bw_out['det_or_den'] = max(abs(d_x), abs(d_y))
    lim = 1 << (subpel_bit - 1)
    dx_q = max(-lim, min(lim, frac_div_sat1_round(a1, d_x, frac_bits=subpel_bit))) if d_x > 0 else 0  # S6 (1s+0i+5f) | SAT
    dy_q = max(-lim, min(lim, frac_div_sat1_round(a2, d_y, frac_bits=subpel_bit))) if d_y > 0 else 0  # S6 (1s+0i+5f) | SAT
    return dx_q, dy_q, False


def subpel_parabolic_2d_approx_fixed(patch_int, subpel_bit=5, bw_out=None):
    """
    2602 化簡階梯 2: 「先除後乘」2 步 Gauss-Seidel 近似 2D 修正 (0 大乘法器，4 次小乘法或移位加減，4 次 frac_div_sat1_round)
      - 係數來源: _extract_parabolic_linear_sys (同乘 12，d_x=-2*a3_fixed, d_y=-2*a4_fixed; a1/a2/a5: S(P+4), d_x/d_y: S(P+6))
      - 計算式: x0 = a1/d_x, y0 = a2/d_y, kx = a5/d_x, ky = a5/d_y (Q.6);
        執行 2 步 Gauss-Seidel 迭代 (x = x0 + kx*y, y = y0 + ky*x 連續兩輪，略去顯式分母 1 - kx*ky)
      - 位寬: x0/y0/kx/ky 為 Q.6 ([-64, +64] = S8: 1s+1i+6f)；無 ±63 夾限下 2 步中間值 x_q6/y_q6 最壞位寬為 S10 (1s+3i+6f)；
        最終輸出為 Q.5 ([-16, +16] = S6: 1s+0i+5f)
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0  # S8 (1s+1i+6f) | [-64,+64]
    y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0  # S8 (1s+1i+6f) | [-64,+64]
    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        if bw_out is not None:
            bw_out['det_or_den'] = max(abs(x0_q6), abs(y0_q6))
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        return dx_fb, dy_fb, True

    kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6)                    # S8 (1s+1i+6f) | [-64,+64]
    ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6)                    # S8 (1s+1i+6f) | [-64,+64]
    x_q6 = x0_q6 + sym_round_rshift(kx_q6 * y0_q6, 6)                    # S9 (1s+2i+6f) | SYM_ROUND >>6
    y_q6 = y0_q6 + sym_round_rshift(ky_q6 * x_q6, 6)                     # S10 (1s+3i+6f)| SYM_ROUND >>6
    x_q6 = x0_q6 + sym_round_rshift(kx_q6 * y_q6, 6)                     # S10 (1s+3i+6f)| SYM_ROUND >>6
    y_q6 = y0_q6 + sym_round_rshift(ky_q6 * x_q6, 6)                     # S10 (1s+3i+6f)| SYM_ROUND >>6
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(x_q6), abs(y_q6))
    dx_q = max(-lim, min(lim, sym_round_rshift(x_q6, q_shift)))          # S6 (1s+0i+5f) | SYM_ROUND + SAT
    dy_q = max(-lim, min(lim, sym_round_rshift(y_q6, q_shift)))          # S6 (1s+0i+5f) | SYM_ROUND + SAT
    return dx_q, dy_q, False


def subpel_parabolic_2d_approx_s7_fixed(patch_int, subpel_bit=5, bw_out=None):
    """
    2602 改良版 2 步 Gauss-Seidel 近似 2D 修正 (每步強制 S7 [-63,+63] 夾限，全部乘法嚴格 7x7 -> S13):
      - x0_q6, y0_q6, kx_q6, ky_q6 與每步 x_q6, y_q6 皆立即夾限於 [-63, +63] (S7: 1s+0i+6f)
      - 4 步乘積最大 63*63 = 3969 (S13)，加法最大 63 + 62 = 125 (S8)，徹底省去 8x10 大乘法器
      - 最終輸出: Q.5 ([-16, +16] = S6: 1s+0i+5f)
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = max(-63, min(63, frac_div_sat1_round(a1, d_x, frac_bits=6))) if d_x > 0 else 0  # S7 (1s+0i+6f) | SAT [-63,+63]
    y0_q6 = max(-63, min(63, frac_div_sat1_round(a2, d_y, frac_bits=6))) if d_y > 0 else 0  # S7 (1s+0i+6f) | SAT [-63,+63]
    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        if bw_out is not None:
            bw_out['det_or_den'] = max(abs(x0_q6), abs(y0_q6))
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        return dx_fb, dy_fb, True

    kx_q6 = max(-63, min(63, frac_div_sat1_round(a5, d_x, frac_bits=6)))  # S7 (1s+0i+6f) | SAT [-63,+63]
    ky_q6 = max(-63, min(63, frac_div_sat1_round(a5, d_y, frac_bits=6)))  # S7 (1s+0i+6f) | SAT [-63,+63]
    # 4 步皆為 7x7 mul (S13, max 3969) -> rshift>>6 ([-62,+62]) -> S8 add ([-125,+125]) -> S7 clamp
    p1 = kx_q6 * y0_q6
    x_q6 = max(-63, min(63, x0_q6 + sym_round_rshift(p1, 6)))            # S7 (1s+0i+6f) | SAT [-63,+63]
    p2 = ky_q6 * x_q6
    y_q6 = max(-63, min(63, y0_q6 + sym_round_rshift(p2, 6)))            # S7 (1s+0i+6f) | SAT [-63,+63]
    p3 = kx_q6 * y_q6
    x_q6 = max(-63, min(63, x0_q6 + sym_round_rshift(p3, 6)))            # S7 (1s+0i+6f) | SAT [-63,+63]
    p4 = ky_q6 * x_q6
    y_q6 = max(-63, min(63, y0_q6 + sym_round_rshift(p4, 6)))            # S7 (1s+0i+6f) | SAT [-63,+63]
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(p1), abs(p2), abs(p3), abs(p4))   # S13 (<=3969) | 7x7 mul product check
    dx_q = max(-lim, min(lim, sym_round_rshift(x_q6, q_shift)))          # S6 (1s+0i+5f) | SYM_ROUND + SAT
    dy_q = max(-lim, min(lim, sym_round_rshift(y_q6, q_shift)))          # S6 (1s+0i+5f) | SYM_ROUND + SAT
    return dx_q, dy_q, False


def subpel_parabolic_2d_decomp_fixed(patch_int, subpel_bit=5, return_meta=False, bw_out=None,
                                     clamp_q6_63=False, den_damp_q12=0):
    """
    2602 化簡階梯 3: 「先除後乘」精確分解 2D 拋物面 (與完整 parabolic_2d 數學 100% 等價！)
      - 係數來源: _extract_parabolic_linear_sys (同乘 12，d_x=-2*a3_fixed, d_y=-2*a4_fixed; a1/a2/a5: S(P+4), d_x/d_y: S(P+6))
      - 0 通用除法器、0 大乘法器：
        clamp_q6_63=False 時 x0/y0/kx/ky 範圍 [-64, +64] 為 S8 (1s+1i+6f)，需 3 次 8x8 小乘法 (最大 4096)；
        clamp_q6_63=True  時夾限於 ±63 縮為 S7 (1s+0i+6f) 與 7x7 小乘法 (最大 3969，且 den_q12 >= 127 > 0 永不除零)
      - 可選阻尼 den_damp_q12 (預設 0): den_q12 = 4096 - kx*ky + den_damp_q12，壓抑 45° 斜向刮痕雜訊放大
      - 位寬: x0/y0/kx/ky 為 S8 (或 S7)；nx_q12/ny_q12/den_q12 嚴格落於 S16；最終輸出為 Q.5 ([-16, +16] = S6: 1s+0i+5f)
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0  # S8 (1s+1i+6f) | [-64,+64]
    y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0  # S8 (1s+1i+6f) | [-64,+64]
    if clamp_q6_63:
        x0_q6 = max(-63, min(63, x0_q6))                                 # S7 (1s+0i+6f) | SAT [-63,+63]
        y0_q6 = max(-63, min(63, y0_q6))                                 # S7 (1s+0i+6f) | SAT [-63,+63]

    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        if bw_out is not None:
            bw_out['det_or_den'] = 0
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        if return_meta:
            return dx_fb, dy_fb, True, 0, 0
        return dx_fb, dy_fb, True

    kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6)                    # S8 (1s+1i+6f) | [-64,+64]
    ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6)                    # S8 (1s+1i+6f) | [-64,+64]
    if clamp_q6_63:
        kx_q6 = max(-63, min(63, kx_q6))                                 # S7 (1s+0i+6f) | SAT [-63,+63]
        ky_q6 = max(-63, min(63, ky_q6))                                 # S7 (1s+0i+6f) | SAT [-63,+63]
    # 8x8 (or S7 7x7 when clamp_q6_63=True) 小乘法
    nx_q12 = (x0_q6 << 6) + kx_q6 * y0_q6                                # S15 (1s+2i+12f)| 8x8/7x7 mul (chk S16)
    ny_q12 = (y0_q6 << 6) + ky_q6 * x0_q6                                # S15 (1s+2i+12f)| 8x8/7x7 mul (chk S16)
    den_q12 = (1 << 12) - kx_q6 * ky_q6 + int(den_damp_q12)              # U13/S15        | optional ridge damping (chk S16)
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(nx_q12), abs(ny_q12), abs(den_q12))
    # 顯式 S16 檢查 (理論上限 <= 8192)
    ovf = 1 if (abs(nx_q12) > 32767 or abs(ny_q12) > 32767 or den_q12 <= 0 or den_q12 > 32767) else 0
    if den_q12 <= 0:
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))    # S6 (1s+0i+5f) | SYM_ROUND + SAT
        if return_meta:
            return dx_fb, dy_fb, True, abs(den_q12), ovf
        return dx_fb, dy_fb, True

    dx_q = max(-lim, min(lim, frac_div_sat1_round(nx_q12, den_q12, frac_bits=subpel_bit)))  # S6 (1s+0i+5f) | SAT
    dy_q = max(-lim, min(lim, frac_div_sat1_round(ny_q12, den_q12, frac_bits=subpel_bit)))  # S6 (1s+0i+5f) | SAT
    if return_meta:
        return dx_q, dy_q, False, abs(den_q12), ovf
    return dx_q, dy_q, False


def subpel_parabolic_2d_decomp_max_fixed(patch_int, q_bits=8, subpel_bit=5, return_meta=False, bw_out=None):
    """
    改良版「先除後乘」精確分解 2D 拋物面 (統一以 M = max(d_x, d_y) 為分母，徹底消滅強各向異性特定角度假退避):
      - 聯立方程: d_x*x - a5*y = a1,  -a5*x + d_y*y = a2 (取自 _extract_parabolic_linear_sys)
      - 若 d_y > d_x 則交換主軸 (M=d_y, m_small=d_x, b_big=a2, b_small=a1)，否則 (M=d_x, m_small=d_y, b_big=a1, b_small=a2)
      - 只要 det = d_x*d_y - a5^2 > 0，數學必保證 |a5| < max(d_x, d_y) = M，不再誤殺合法橢圓峰
      - 4 個純小數比例 (Q.q_bits, 支援 q_bits ∈ {6, 7, 8})：
          r_q  = m_small / M (U(q+1)),  k_q = a5 / M (S(q+2)),
          u0_q = b_big / M   (S(q+2)),  v0_q = b_small / M (S(q+2))
      - 精確消去 (4 次小乘法 + 2 次 frac_div_sat1_round，總計 6 次純小數除法)：
          den_q2 = (r_q << q_bits) - k_q * k_q
          nu_q2  = r_q * u0_q + k_q * v0_q
          nv_q2  = (v0_q << q_bits) + k_q * u0_q
      - 位寬規格:
          Q.6: r_q U7, k/u0/v0 S8 (8x8 乘), nu/nv S15, den U13 (S14)
          Q.7: r_q U8, k/u0/v0 S9 (9x9 乘), nu/nv S17, den U15 (S16)
          Q.8: r_q U9, k/u0/v0 S10 (10x10 乘), nu/nv S19, den U17 (S18)
    """
    qb = int(q_bits)
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))

    lim = 1 << (subpel_bit - 1)
    if d_y > d_x:
        swapped = True
        M, m_small = d_y, d_x
        b_big, b_small = a2, a1
    else:
        swapped = False
        M, m_small = d_x, d_y
        b_big, b_small = a1, a2

    if d_x <= 0 or d_y <= 0 or abs(a5) >= M:
        if bw_out is not None:
            bw_out['det_or_den'] = 0
        dx_fb = max(-lim, min(lim, frac_div_sat1_round(a1, d_x, frac_bits=subpel_bit))) if d_x > 0 else 0
        dy_fb = max(-lim, min(lim, frac_div_sat1_round(a2, d_y, frac_bits=subpel_bit))) if d_y > 0 else 0
        if return_meta:
            return dx_fb, dy_fb, True, 0, 0
        return dx_fb, dy_fb, True

    r_q = frac_div_sat1_round(m_small, M, frac_bits=qb)  # U(qb+1) | [0, 2^qb]
    k_q = frac_div_sat1_round(a5, M, frac_bits=qb)       # S(qb+2) | [-2^qb, +2^qb]
    u0_q = frac_div_sat1_round(b_big, M, frac_bits=qb)   # S(qb+2) | [-2^qb, +2^qb]
    v0_q = frac_div_sat1_round(b_small, M, frac_bits=qb) # S(qb+2) | [-2^qb, +2^qb]

    den_q2 = (r_q << qb) - k_q * k_q                     # S(2*qb+2) (when >0: U(2*qb+1))
    den_hi = (1 << (2 * qb + 1)) - 1
    den_lo = -(1 << (2 * qb + 1))
    num_hi = (1 << (2 * qb + 2)) - 1                     # S(2*qb+3)
    ovf = 1 if (den_q2 > den_hi or den_q2 < den_lo) else 0

    if den_q2 <= 0:
        if bw_out is not None:
            bw_out['det_or_den'] = abs(den_q2)
        dx_fb = max(-lim, min(lim, frac_div_sat1_round(a1, d_x, frac_bits=subpel_bit)))
        dy_fb = max(-lim, min(lim, frac_div_sat1_round(a2, d_y, frac_bits=subpel_bit)))
        if return_meta:
            return dx_fb, dy_fb, True, abs(den_q2), ovf
        return dx_fb, dy_fb, True

    nu_q2 = r_q * u0_q + k_q * v0_q                      # S(2*qb+3)
    nv_q2 = (v0_q << qb) + k_q * u0_q                    # S(2*qb+3)
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(nu_q2), abs(nv_q2), abs(den_q2))
    if abs(nu_q2) > num_hi or abs(nv_q2) > num_hi:
        ovf += 1

    u_q = max(-lim, min(lim, frac_div_sat1_round(nu_q2, den_q2, frac_bits=subpel_bit)))  # S6 (1s+0i+5f) | SAT
    v_q = max(-lim, min(lim, frac_div_sat1_round(nv_q2, den_q2, frac_bits=subpel_bit)))  # S6 (1s+0i+5f) | SAT
    dx_q, dy_q = (v_q, u_q) if swapped else (u_q, v_q)
    if return_meta:
        return dx_q, dy_q, False, abs(den_q2), ovf
    return dx_q, dy_q, False


def subpel_parabolic_2d_force_fixed(patch_int, subpel_bit=5, return_meta=False, bw_out=None, clz_mag_bits=12):
    """
    實驗模式 1: 強制 2D Parabolic (取消凹向/鞍點退回 1D 保護，其餘與 subpel_parabolic_2d_fixed 相同)
      - 當 det <= 0 or a3 >= 0 or a4 >= 0 時，不執行 _p1d()，強迫計算 num_x/num_y 並呼叫 frac_div_sat1_round
        (遇 det == 0 時由 frac_div_sat1_round 自動安全回傳 0)，最後夾限於 [-lim, +lim]。
      - used_fallback_1d 永遠為 False；return_meta='full' 時額外回傳 guard_triggered 供統計分析。
      - 預設 clz_mag_bits=12 (CLZ S13)；亦支援 clz_mag_bits ∈ {6, 7, 8, 9, 10, 12}。
    """
    z = patch_int
    a1 = 2 * int(z[0, 2] - z[0, 0] + z[1, 2] - z[1, 0] + z[2, 2] - z[2, 0])
    a2 = 2 * int(z[2, 0] - z[0, 0] + z[2, 1] - z[0, 1] + z[2, 2] - z[0, 2])
    a3 = 2 * int(
        (int(z[0, 2]) + int(z[0, 0]) - 2 * int(z[0, 1]))
        + (int(z[1, 2]) + int(z[1, 0]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[2, 0]) - 2 * int(z[2, 1]))
    )
    a4 = 2 * int(
        (int(z[2, 0]) + int(z[0, 0]) - 2 * int(z[1, 0]))
        + (int(z[2, 1]) + int(z[0, 1]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[0, 2]) - 2 * int(z[1, 2]))
    )
    a5 = 3 * int(int(z[2, 2]) - int(z[2, 0]) - int(z[0, 2]) + int(z[0, 0]))
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(a3) << 1, abs(a4) << 1)

    mag_bits = int(clz_mag_bits)
    max_mag = (1 << mag_bits) - 1
    m = max(abs(a1), abs(a2), abs(a3), abs(a4), abs(a5))
    sh = max(0, m.bit_length() - mag_bits)
    if sh > 0:
        a1 = max(-max_mag, min(max_mag, sym_round_rshift(a1, sh)))
        a2 = max(-max_mag, min(max_mag, sym_round_rshift(a2, sh)))
        a3 = max(-max_mag, min(max_mag, sym_round_rshift(a3, sh)))
        a4 = max(-max_mag, min(max_mag, sym_round_rshift(a4, sh)))
        a5 = max(-max_mag, min(max_mag, sym_round_rshift(a5, sh)))

    det = 4 * a3 * a4 - a5 * a5
    lim = 1 << (subpel_bit - 1)
    det_bits = 2 * mag_bits + 4
    num_bits = 2 * mag_bits + 3
    det_hi = (1 << (det_bits - 1)) - 1
    det_lo = -(1 << (det_bits - 1))
    num_hi = (1 << (num_bits - 1)) - 1
    num_lo = -(1 << (num_bits - 1))
    ovf = 1 if (det > det_hi or det < det_lo) else 0
    guard_trig = (det <= 0 or a3 >= 0 or a4 >= 0)

    num_x = -2 * a4 * a1 + a5 * a2
    num_y = -2 * a3 * a2 + a5 * a1
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(det), abs(num_x), abs(num_y))
    if num_x > num_hi or num_x < num_lo:
        ovf += 1
    if num_y > num_hi or num_y < num_lo:
        ovf += 1
    dx_q = frac_div_sat1_round(num_x, det, frac_bits=subpel_bit)
    dy_q = frac_div_sat1_round(num_y, det, frac_bits=subpel_bit)
    dx_out = max(-lim, min(lim, dx_q))
    dy_out = max(-lim, min(lim, dy_q))
    if return_meta == 'full':
        return dx_out, dy_out, False, abs(det), ovf, guard_trig
    if return_meta:
        return dx_out, dy_out, False, abs(det), ovf
    return dx_out, dy_out, False


def subpel_parabolic_2d_zero_fixed(patch_int, subpel_bit=5, return_meta=False, bw_out=None, clz_mag_bits=12):
    """
    實驗模式 2: 遇凹向上/鞍點直接歸零 (取消退回 1D，直接輸出 dx_out=0, dy_out=0)
      - 其餘與 subpel_parabolic_2d_fixed 相同；預設 clz_mag_bits=12 (CLZ S13)。
      - 當 det <= 0 or a3 >= 0 or a4 >= 0 時回傳 (0, 0)；return_meta='full' 時額外回傳 zeroed 供與 1D fallback 區隔。
    """
    z = patch_int
    a1 = 2 * int(z[0, 2] - z[0, 0] + z[1, 2] - z[1, 0] + z[2, 2] - z[2, 0])
    a2 = 2 * int(z[2, 0] - z[0, 0] + z[2, 1] - z[0, 1] + z[2, 2] - z[0, 2])
    a3 = 2 * int(
        (int(z[0, 2]) + int(z[0, 0]) - 2 * int(z[0, 1]))
        + (int(z[1, 2]) + int(z[1, 0]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[2, 0]) - 2 * int(z[2, 1]))
    )
    a4 = 2 * int(
        (int(z[2, 0]) + int(z[0, 0]) - 2 * int(z[1, 0]))
        + (int(z[2, 1]) + int(z[0, 1]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[0, 2]) - 2 * int(z[1, 2]))
    )
    a5 = 3 * int(int(z[2, 2]) - int(z[2, 0]) - int(z[0, 2]) + int(z[0, 0]))
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(a3) << 1, abs(a4) << 1)

    mag_bits = int(clz_mag_bits)
    max_mag = (1 << mag_bits) - 1
    m = max(abs(a1), abs(a2), abs(a3), abs(a4), abs(a5))
    sh = max(0, m.bit_length() - mag_bits)
    if sh > 0:
        a1 = max(-max_mag, min(max_mag, sym_round_rshift(a1, sh)))
        a2 = max(-max_mag, min(max_mag, sym_round_rshift(a2, sh)))
        a3 = max(-max_mag, min(max_mag, sym_round_rshift(a3, sh)))
        a4 = max(-max_mag, min(max_mag, sym_round_rshift(a4, sh)))
        a5 = max(-max_mag, min(max_mag, sym_round_rshift(a5, sh)))

    det = 4 * a3 * a4 - a5 * a5
    if bw_out is not None:
        bw_out['det_or_den'] = abs(det)
    lim = 1 << (subpel_bit - 1)
    det_bits = 2 * mag_bits + 4
    num_bits = 2 * mag_bits + 3
    det_hi = (1 << (det_bits - 1)) - 1
    det_lo = -(1 << (det_bits - 1))
    num_hi = (1 << (num_bits - 1)) - 1
    num_lo = -(1 << (num_bits - 1))
    ovf = 1 if (det > det_hi or det < det_lo) else 0

    if det <= 0 or a3 >= 0 or a4 >= 0:
        if return_meta == 'full':
            return 0, 0, True, abs(det), ovf, True
        if return_meta:
            return 0, 0, True, abs(det), ovf
        return 0, 0, True

    num_x = -2 * a4 * a1 + a5 * a2
    num_y = -2 * a3 * a2 + a5 * a1
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(det), abs(num_x), abs(num_y))
    if num_x > num_hi or num_x < num_lo:
        ovf += 1
    if num_y > num_hi or num_y < num_lo:
        ovf += 1
    dx_q = frac_div_sat1_round(num_x, det, frac_bits=subpel_bit)
    dy_q = frac_div_sat1_round(num_y, det, frac_bits=subpel_bit)
    dx_out = max(-lim, min(lim, dx_q))
    dy_out = max(-lim, min(lim, dy_q))
    if return_meta == 'full':
        return dx_out, dy_out, False, abs(det), ovf, False
    if return_meta:
        return dx_out, dy_out, False, abs(det), ovf
    return dx_out, dy_out, False


def subpel_parabolic_2d_tikhonov_fixed(
    patch_int,
    subpel_bit=5,
    return_meta=False,
    bw_out=None,
    clz_mag_bits=12,
    tikh_cond_shift=1,
    tikh_damp_shift=4,
):
    """
    實驗模式: 旋轉不變「條件式對角線阻尼 (Conditional Tikhonov Damping)」2D 拋物面次像素求解
      - 前段係數萃取 (a1..a5)、CLZ 動態正規化至 S(clz_mag_bits+1) 與 det = 4*a3*a4 - a5^2
        與 subpel_parabolic_2d_fixed 完全一致；當 tikh_damp_shift == 0 時與 parabolic_2d 逐位元相同。
      - 當 a3 < 0 and a4 < 0 and tikh_damp_shift > 0 時，檢查旋轉不變條件數判準：
          s_avg = ((-a3) + (-a4)) >> 1  (嚴格落於 [0, max_mag]，複用既有乘法器)
          s2    = s_avg * s_avg
          thr   = (s2 << 1) >> tikh_cond_shift
                  (0: 2*s2 [κ>5.8], 1: s2 [κ>13.9, 預設], 2: s2>>1 [κ>30.0], 3: s2>>2 [κ>62.0])
        若 det < thr，施加對角線阻尼 lam = max(1, ((-a3) + (-a4)) >> tikh_damp_shift)：
          a3_r = a3 - lam, a4_r = a4 - lam
        若 max(|a3_r|, |a4_r|) > max_mag，將 a1, a2, a3_r, a4_r, a5 同步以 sym_round_rshift(..., 1)
        等比縮放並夾限於 ±max_mag，再重算 det = 4*a3*a4 - a5^2。
      - 若阻尼後仍 det <= 0 or a3 >= 0 or a4 >= 0（如深鞍點），安全退回 _p1d()。
    回傳:
      return_meta='full': (dx_q, dy_q, used_fallback_1d, abs_det, ovf_cnt, damp_trig)
      return_meta=True  : (dx_q, dy_q, used_fallback_1d, abs_det, ovf_cnt)
      return_meta=False : (dx_q, dy_q, used_fallback_1d)
    """
    z = patch_int
    a1 = 2 * int(z[0, 2] - z[0, 0] + z[1, 2] - z[1, 0] + z[2, 2] - z[2, 0])
    a2 = 2 * int(z[2, 0] - z[0, 0] + z[2, 1] - z[0, 1] + z[2, 2] - z[0, 2])
    a3 = 2 * int(
        (int(z[0, 2]) + int(z[0, 0]) - 2 * int(z[0, 1]))
        + (int(z[1, 2]) + int(z[1, 0]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[2, 0]) - 2 * int(z[2, 1]))
    )
    a4 = 2 * int(
        (int(z[2, 0]) + int(z[0, 0]) - 2 * int(z[1, 0]))
        + (int(z[2, 1]) + int(z[0, 1]) - 2 * int(z[1, 1]))
        + (int(z[2, 2]) + int(z[0, 2]) - 2 * int(z[1, 2]))
    )
    a5 = 3 * int(int(z[2, 2]) - int(z[2, 0]) - int(z[0, 2]) + int(z[0, 0]))
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(a3) << 1, abs(a4) << 1)

    mag_bits = int(clz_mag_bits)
    max_mag = (1 << mag_bits) - 1
    m = max(abs(a1), abs(a2), abs(a3), abs(a4), abs(a5))
    sh = max(0, m.bit_length() - mag_bits)
    if sh > 0:
        a1 = max(-max_mag, min(max_mag, sym_round_rshift(a1, sh)))
        a2 = max(-max_mag, min(max_mag, sym_round_rshift(a2, sh)))
        a3 = max(-max_mag, min(max_mag, sym_round_rshift(a3, sh)))
        a4 = max(-max_mag, min(max_mag, sym_round_rshift(a4, sh)))
        a5 = max(-max_mag, min(max_mag, sym_round_rshift(a5, sh)))

    det = 4 * a3 * a4 - a5 * a5
    lim = 1 << (subpel_bit - 1)
    det_bits = 2 * mag_bits + 4
    num_bits = 2 * mag_bits + 3
    det_hi = (1 << (det_bits - 1)) - 1
    det_lo = -(1 << (det_bits - 1))
    num_hi = (1 << (num_bits - 1)) - 1
    num_lo = -(1 << (num_bits - 1))
    ovf = 1 if (det > det_hi or det < det_lo) else 0

    damp_trig = False
    damp_sh = int(tikh_damp_shift)
    if a3 < 0 and a4 < 0 and damp_sh > 0:
        s_avg = ((-a3) + (-a4)) >> 1
        s2 = s_avg * s_avg
        thr = (s2 << 1) >> int(tikh_cond_shift)
        if det < thr:
            damp_trig = True
            lam = max(1, ((-a3) + (-a4)) >> damp_sh)
            a3_r = a3 - lam
            a4_r = a4 - lam
            if max(abs(a3_r), abs(a4_r)) > max_mag:
                a1 = max(-max_mag, min(max_mag, sym_round_rshift(a1, 1)))
                a2 = max(-max_mag, min(max_mag, sym_round_rshift(a2, 1)))
                a3 = max(-max_mag, min(max_mag, sym_round_rshift(a3_r, 1)))
                a4 = max(-max_mag, min(max_mag, sym_round_rshift(a4_r, 1)))
                a5 = max(-max_mag, min(max_mag, sym_round_rshift(a5, 1)))
            else:
                a3 = a3_r
                a4 = a4_r
            det = 4 * a3 * a4 - a5 * a5
            if det > det_hi or det < det_lo:
                ovf += 1

    if bw_out is not None:
        bw_out['det_or_den'] = abs(det)

    if det <= 0 or a3 >= 0 or a4 >= 0:
        def _p1d(s1, s2, s3):
            den = 2 * (2 * int(s2) - int(s1) - int(s3))
            if den <= 0:
                return 0
            num = int(s3) - int(s1)
            v = frac_div_sat1_round(num, den, frac_bits=subpel_bit)
            return max(-lim, min(lim, v))

        dx_fb = _p1d(z[1, 0], z[1, 1], z[1, 2])
        dy_fb = _p1d(z[0, 1], z[1, 1], z[2, 1])
        if return_meta == 'full':
            return dx_fb, dy_fb, True, abs(det), ovf, damp_trig
        if return_meta:
            return dx_fb, dy_fb, True, abs(det), ovf
        return dx_fb, dy_fb, True

    num_x = -2 * a4 * a1 + a5 * a2
    num_y = -2 * a3 * a2 + a5 * a1
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(det), abs(num_x), abs(num_y))
    if num_x > num_hi or num_x < num_lo:
        ovf += 1
    if num_y > num_hi or num_y < num_lo:
        ovf += 1
    dx_q = frac_div_sat1_round(num_x, det, frac_bits=subpel_bit)
    dy_q = frac_div_sat1_round(num_y, det, frac_bits=subpel_bit)
    dx_out = max(-lim, min(lim, dx_q))
    dy_out = max(-lim, min(lim, dy_q))
    if return_meta == 'full':
        return dx_out, dy_out, False, abs(det), ovf, damp_trig
    if return_meta:
        return dx_out, dy_out, False, abs(det), ovf
    return dx_out, dy_out, False


def subpel_parabolic_2d_decomp_guard_m_fixed(patch_int, subpel_bit=5, return_meta=False, bw_out=None,
                                             clamp_q6_63=False, den_damp_q12=0):
    """
    實驗模式 3: subpel_parabolic_2d_decomp_fixed 之單變因對照 (僅將第一道保護條件改為 M = max(d_x, d_y))
      - 原式: if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
      - 改為: M = max(d_x, d_y); if d_x <= 0 or d_y <= 0 or abs(a5) >= M:
      - 其餘 x0_q6, y0_q6, kx_q6, ky_q6, nx_q12, ny_q12, den_q12 與 den_q12 <= 0 退避邏輯 100% 保持不變。
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0
    y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0
    if clamp_q6_63:
        x0_q6 = max(-63, min(63, x0_q6))
        y0_q6 = max(-63, min(63, y0_q6))

    M = max(d_x, d_y)
    if d_x <= 0 or d_y <= 0 or abs(a5) >= M:
        if bw_out is not None:
            bw_out['det_or_den'] = 0
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))
        if return_meta:
            return dx_fb, dy_fb, True, 0, 0
        return dx_fb, dy_fb, True

    kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6)
    ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6)
    if clamp_q6_63:
        kx_q6 = max(-63, min(63, kx_q6))
        ky_q6 = max(-63, min(63, ky_q6))
    nx_q12 = (x0_q6 << 6) + kx_q6 * y0_q6
    ny_q12 = (y0_q6 << 6) + ky_q6 * x0_q6
    den_q12 = (1 << 12) - kx_q6 * ky_q6 + int(den_damp_q12)
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(nx_q12), abs(ny_q12), abs(den_q12))
    ovf = 1 if (abs(nx_q12) > 32767 or abs(ny_q12) > 32767 or den_q12 <= 0 or den_q12 > 32767) else 0
    if den_q12 <= 0:
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))
        if return_meta:
            return dx_fb, dy_fb, True, abs(den_q12), ovf
        return dx_fb, dy_fb, True

    dx_q = max(-lim, min(lim, frac_div_sat1_round(nx_q12, den_q12, frac_bits=subpel_bit)))
    dy_q = max(-lim, min(lim, frac_div_sat1_round(ny_q12, den_q12, frac_bits=subpel_bit)))
    if return_meta:
        return dx_q, dy_q, False, abs(den_q12), ovf
    return dx_q, dy_q, False


def subpel_parabolic_2d_approx_guard_m_fixed(patch_int, subpel_bit=5, bw_out=None):
    """
    實驗模式 4: subpel_parabolic_2d_approx_fixed 之單變因對照 (僅將第一道保護條件改為 M = max(d_x, d_y))
      - 原式: if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
      - 改為: M = max(d_x, d_y); if d_x <= 0 or d_y <= 0 or abs(a5) >= M:
      - 其餘 2-step Gauss-Seidel 疊代運算 100% 保持不變。
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_linear_sys(patch_int)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(a1), abs(a2), abs(a5))
        bw_out['dx_dy'] = max(abs(d_x), abs(d_y))
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = frac_div_sat1_round(a1, d_x, frac_bits=6) if d_x > 0 else 0
    y0_q6 = frac_div_sat1_round(a2, d_y, frac_bits=6) if d_y > 0 else 0
    M = max(d_x, d_y)
    if d_x <= 0 or d_y <= 0 or abs(a5) >= M:
        if bw_out is not None:
            bw_out['det_or_den'] = max(abs(x0_q6), abs(y0_q6))
        dx_fb = max(-lim, min(lim, sym_round_rshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, sym_round_rshift(y0_q6, q_shift)))
        return dx_fb, dy_fb, True

    kx_q6 = frac_div_sat1_round(a5, d_x, frac_bits=6)
    ky_q6 = frac_div_sat1_round(a5, d_y, frac_bits=6)
    x_q6 = x0_q6 + sym_round_rshift(kx_q6 * y0_q6, 6)
    y_q6 = y0_q6 + sym_round_rshift(ky_q6 * x_q6, 6)
    x_q6 = x0_q6 + sym_round_rshift(kx_q6 * y_q6, 6)
    y_q6 = y0_q6 + sym_round_rshift(ky_q6 * x_q6, 6)
    if bw_out is not None:
        bw_out['det_or_den'] = max(abs(x_q6), abs(y_q6))
    dx_q = max(-lim, min(lim, sym_round_rshift(x_q6, q_shift)))
    dy_q = max(-lim, min(lim, sym_round_rshift(y_q6, q_shift)))
    return dx_q, dy_q, False


def subpel_optnavi_3x3_fixed(patch_int, subpel_bit=5, bw_out=None):
    """
    基準對照組: 3x3 (1,2,1)>>2 投影 1D 次像素內插 + frac_div_sat1_round (外加 2*c - l - r > 0 凹向保護)，
    適合做極簡次像素架構 A/B 對比。
    """
    z = patch_int
    vl = (int(z[0, 0]) + 2 * int(z[1, 0]) + int(z[2, 0])) >> 2  # S(P) (Q.8) | TRUNC >>2
    vc = (int(z[0, 1]) + 2 * int(z[1, 1]) + int(z[2, 1])) >> 2  # S(P) (Q.8) | TRUNC >>2
    vr = (int(z[0, 2]) + 2 * int(z[1, 2]) + int(z[2, 2])) >> 2  # S(P) (Q.8) | TRUNC >>2

    ht = (int(z[0, 0]) + 2 * int(z[0, 1]) + int(z[0, 2])) >> 2  # S(P) (Q.8) | TRUNC >>2
    hc = (int(z[1, 0]) + 2 * int(z[1, 1]) + int(z[1, 2])) >> 2  # S(P) (Q.8) | TRUNC >>2
    hb = (int(z[2, 0]) + 2 * int(z[2, 1]) + int(z[2, 2])) >> 2  # S(P) (Q.8) | TRUNC >>2

    lim = 1 << (subpel_bit - 1)
    if bw_out is not None:
        bw_out['a1_a2_a5'] = max(abs(vr - vl), abs(hb - ht))
        bw_out['dx_dy'] = max(abs(2 * vc - vl - vr), abs(2 * hc - ht - hb))
        bw_out['det_or_den'] = max(abs(vc - min(vl, vr)), abs(hc - min(ht, hb)))

    def _interp(l, c, r):
        if (2 * c - l - r) <= 0:
            return 0
        min_v = min(l, r)
        y = ((r + l) >> 1) - min_v
        y_plus = c - min_v
        if y_plus <= 0 or y == 0:
            return 0
        res = frac_div_sat1_round(y, y_plus, frac_bits=subpel_bit)  # S7 (1s+1i+5f) | 2b/cyc shift-sub
        if l > r:
            res = -res
        return max(-lim, min(lim, res))                             # S6 (1s+0i+5f) | SAT [-16, +16]

    return _interp(vl, vc, vr), _interp(ht, hc, hb), False


class FixedPointTracker:
    """
    Bit-True 純定點數光學追蹤主體 (對應 Stage B IC Golden Model)
    特徵、相關曲面、CSBC 表、次像素內插、速度預測與 Keyframe 距離全數以純整數執行。
    """

    def __init__(self, search_radius=1, subpixel_scale=32,
                 keyframe_dist=2.5, squal_th=5.0,
                 use_corner_filter=False, corner_flat_bias=2,
                 use_bandpass_filter=True, bandpass_type='bandpass3x7',
                 feature_bits=None, feature_shift=None,
                 subpixel_mode='parabolic_2d',
                 zero_mean_cov=True,
                 max_phys_v=4.0, max_accel=4.0, coast_decay_interval=0,
                 max_coast_frames=0,
                 coast_sharp_thd_q8=0, coast_exit_cnt=1,
                 static_bias_table_q8=None,
                 ae_scalar_mode='none', bg_cal_level=None,
                 online_csbc_mode='off', csbc_decorr_px=24.0,
                 csbc_adapt_shift=6, csbc_warmup_min=6, csbc_max_lag=4,
                 csbc_scan_lags_per_frame=0, zero_anchor_init_samples=1,
                 surface_mode='manual', initial_surface='glass',
                 desk_enter_var_q8=350000, desk_enter_min_quad_act=140,
                 desk_enter_sat_pix=12,
                 glass_enter_core_e=6000, surface_debounce=24,
                 sup_jtr_mode=0, sup_jtr_in_thd_q8=48, sup_jtr_out_thd_q8=48,
                 sup_jtr_in_cnt=10, hyster_mode=0, hyster_step_thd_q8=32,
                 hyster_diag_min_len_q8=64,
                 subpel_clamp63=False, subpel_den_damp_q12=0, recenter_hill_climb=False,
                 clz_mag_bits=12, tikh_cond_shift=1, tikh_damp_shift=4, fixed_ref_core=False,
                 raw_shrink_bit=0, fpn_extra_mode='off',
                 landing_pred_mode='off', landing_max_range=16, landing_confirm_frames=2,
                 landing_sim_thd_q6=22, landing_max_frames=24,
                 raw_bits=None, roi_shape=None):
        self.r = int(search_radius)
        # subpixel_scale=32 -> subpel_bit=5
        self.subpixel_scale = int(subpixel_scale)
        self.subpel_bit = max(4, int(round(np.log2(max(2, self.subpixel_scale)))))
        self.use_corner_filter = bool(use_corner_filter)
        self.corner_flat_bias = int(corner_flat_bias)
        self.use_bandpass_filter = bool(use_bandpass_filter)
        self.bandpass_type = (bandpass_type or 'bandpass3x7').lower()
        self.subpixel_mode = (subpixel_mode or 'parabolic_2d').lower()
        self.subpel_clamp63 = bool(subpel_clamp63)
        self.subpel_den_damp_q12 = max(0, int(subpel_den_damp_q12))
        self.clz_mag_bits = int(clz_mag_bits)
        self.tikh_cond_shift = int(tikh_cond_shift)
        self.tikh_damp_shift = int(tikh_damp_shift)
        self.fixed_ref_core = bool(fixed_ref_core)
        self.recenter_hill_climb = bool(recenter_hill_climb)
        self.auto_stripe_active = False
        self.auto_stripe_db_cnt = 0
        self.auto_stripe_switches = 0
        self.auto_stripe_frames = 0
        self._auto_stripe_initialized = False
        self._auto_stripe_just_switched = False
        self.zero_mean_cov = bool(zero_mean_cov)

        if self.use_corner_filter and not self.use_bandpass_filter:
            self.feat_bits = int(feature_bits) if feature_bits is not None else 4
            self.feat_shift = int(feature_shift) if feature_shift is not None else 2
        else:
            self.feat_bits = int(feature_bits) if feature_bits is not None else 8
            self.feat_shift = int(feature_shift) if feature_shift is not None else 5

        self.ae_scalar_mode = (ae_scalar_mode or 'none').lower()
        self.online_csbc_mode = (online_csbc_mode or 'off').lower()
        self.csbc_decorr_d2_q16 = int(round((float(csbc_decorr_px) * 256.0) ** 2))
        self.csbc_adapt_shift = int(csbc_adapt_shift)
        self.csbc_warmup_min = int(csbc_warmup_min)
        self.csbc_scan_lags_per_frame = max(0, int(csbc_scan_lags_per_frame))
        self.zero_anchor_init_samples = max(1, int(zero_anchor_init_samples))
        self.bs_valid = False
        self.cold_blind_frames = 0
        self._init_calib_ref_var_q8 = 0
        self.tl_csbc_updates = 0
        self.tl_csbc_rejected = 0
        self.bs_fast_adapt_rem = 0
        self.bs_overest_cnt = 0
        self.anchor_mini_w = 0
        self.anchor_mini_h = 0
        self.anchor_mini_x0 = 0
        self.anchor_mini_y0 = 0
        self.fpn_extra_mode = (fpn_extra_mode or 'off').lower()
        self._feat_fpn_q4 = None

        if self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a'):
            L = int(csbc_max_lag)
            self.static_bias_table_q8 = np.zeros((2 * L + 1, 2 * L + 1), dtype=np.int32)
            self.csbc_max_lag = L
            self.base_bs00_q8 = 0
            self.csbc_bs00_q8 = 1
            self.csbc_state = 'INIT_CALIB'
            self.bs_valid = False
        elif self.online_csbc_mode in ('cold', 'mini_anchor_cold') and static_bias_table_q8 is None:
            L = int(csbc_max_lag)
            self.static_bias_table_q8 = np.zeros((2 * L + 1, 2 * L + 1), dtype=np.int32)
            self.csbc_max_lag = L
            self.base_bs00_q8 = 0
            self.csbc_bs00_q8 = 1
            self.csbc_state = 'COLD_WARMUP'
        elif static_bias_table_q8 is not None:
            self.static_bias_table_q8 = np.array(static_bias_table_q8, dtype=np.int32, copy=True)
            self.csbc_max_lag = (self.static_bias_table_q8.shape[0] - 1) // 2
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[self.csbc_max_lag, self.csbc_max_lag]))
            self.csbc_bs00_q8 = self.base_bs00_q8
            self.bs_valid = True
            if self.online_csbc_mode == 'adapt':
                self.csbc_state = 'ADAPT'
            elif self.online_csbc_mode in ('cold', 'mini_anchor_cold'):
                self.csbc_state = 'COLD_WARMUP'
            else:
                self.csbc_state = 'OFF'
        else:
            self.static_bias_table_q8 = None
            self.csbc_max_lag = 0
            self.base_bs00_q8 = 0
            self.csbc_bs00_q8 = 0
            self.csbc_state = 'OFF'
            if self.online_csbc_mode not in ('cold', 'zero_anchor_cold', 'mini_anchor_cold', 'lifecycle_0a'):
                self.online_csbc_mode = 'off'

        self.bg_cal_level = int(bg_cal_level) if bg_cal_level is not None and int(bg_cal_level) > 0 else 0
        self.ref_bg_level = 0
        self.cur_bg_level = 0
        self._frame_ae_scale_q8 = 256
        self.ae_scale_min_q8 = 256
        self.ae_scale_max_q8 = 256
        self._ae_scale_initialized = False

        self.anchor_feat = None
        self.anchor_bg = 0
        self.anchor_frame = 0
        self.anchor_var_q8 = 0
        self.anchor_dx_q8 = 0
        self.anchor_dy_q8 = 0
        self.csbc_updates = 0
        self.csbc_rejected = 0
        self.csbc_warmup_done_frame = -1
        self.csbc_scan_active = False
        self.csbc_scan_idx = 0        # 0..40 (對應 41 組中心對稱配對)
        self.csbc_scan_sub_idx = 0    # 0 或 1 (供 K=1 拆兩幀算同一對角配對)
        self.csbc_scan_max_raw = -(1 << 30)
        self.csbc_scan_max_asym = 0
        self.csbc_scan_pair_tmp = 0
        self._sym_lag_pairs = build_sym_lag_pairs(max(0, self.csbc_max_lag))
        self.csbc_obs_buf = np.zeros(len(self._sym_lag_pairs), dtype=np.int32)  # 41 x S24 = 123 B
        self._frame_csbc_scan_evals = 0
        self._frame_recenter_evals = 0
        self.max_corr_evals_per_frame = 0
        self.max_steady_corr_evals_per_frame = 0

        # 狀態變數全部以 Q.8 (1/256 px) 整數表示，避免慢速滑行累積捨去誤差
        self.max_phys_v_q8 = int(round(max_phys_v * 256.0))
        self.max_accel_q8 = int(round(max_accel * 256.0))
        self.coast_decay_interval = int(coast_decay_interval)
        self.max_coast_frames = max(0, int(max_coast_frames))
        self.raw_shrink_bit = max(0, int(raw_shrink_bit))

        if self.static_bias_table_q8 is not None:
            kf_px = min(float(keyframe_dist), 2.0)
            max_px = min(6.0, max(2.5, float(self.csbc_max_lag) - 0.5))
        else:
            kf_px = float(keyframe_dist)
            max_px = 6.0
        self.kf_d2_q16 = int(round((kf_px * 256.0) ** 2))
        self.max_d2_q16 = int(round((max_px * 256.0) ** 2))

        # CSBC 門檻預轉為純整數 (bs00_q8 * ratio >> 8)
        self._update_csbc_thresholds(self.csbc_bs00_q8)
        self.squal_th_int = int(round(float(squal_th)))

        self.keyframe_dist_cfg = float(keyframe_dist)
        self.surface_mode = (surface_mode or 'manual').lower()
        self.desk_enter_var_q8 = int(desk_enter_var_q8)
        self.desk_enter_min_quad_act = int(desk_enter_min_quad_act)
        self.desk_enter_sat_pix = int(desk_enter_sat_pix)
        self.glass_enter_core_e = int(glass_enter_core_e)
        self.surface_debounce = int(surface_debounce)
        self.surface_debounce_cnt = 0
        self.surface_switches = 0
        self.glass_frames = 0
        self.desk_frames = 0
        self._glass_bias_table_q8 = self.static_bias_table_q8
        if self.use_bandpass_filter and not self.use_corner_filter:
            self._glass_feat_bits = int(self.feat_bits)
            self._glass_feat_shift = int(self.feat_shift)
            self._glass_bandpass_type = str(self.bandpass_type).lower()
        else:
            self._glass_feat_bits = 8
            self._glass_feat_shift = 5
            self._glass_bandpass_type = 'bandpass3x7'

        if self.surface_mode == 'auto':
            init_surf = (initial_surface or 'glass').lower()
            if init_surf not in ('glass', 'desk'):
                init_surf = 'glass'
            self._apply_surface_profile(init_surf)
        else:
            self.active_surface = 'desk' if (self.use_corner_filter and not self.use_bandpass_filter) else 'glass'

        self.ref_frame = None
        self.ref_idx = -1
        self.last_dx_q8 = 0
        self.last_dy_q8 = 0
        self.global_x_q8 = 0
        self.global_y_q8 = 0
        self.out_global_x_q8 = 0
        self.out_global_y_q8 = 0
        self.vx_q8 = 0
        self.vy_q8 = 0
        self.consec_coast = 0
        self.coast_sharp_thd_q8 = max(0, int(coast_sharp_thd_q8))
        self.coast_exit_cnt = max(1, int(coast_exit_cnt))
        self.in_coasting = False
        self.coast_recover_cnt = 0
        self.post_proc = OutputPostProcessor(
            sup_jtr_mode=sup_jtr_mode,
            sup_jtr_in_thd_q8=sup_jtr_in_thd_q8,
            sup_jtr_out_thd_q8=sup_jtr_out_thd_q8,
            sup_jtr_in_cnt=sup_jtr_in_cnt,
            hyster_mode=hyster_mode,
            hyster_step_thd_q8=hyster_step_thd_q8,
            hyster_diag_min_len_q8=hyster_diag_min_len_q8,
        )
        self.landing = FixedPointLandingAcq(
            mode=landing_pred_mode,
            max_range=landing_max_range,
            confirm_frames=landing_confirm_frames,
            sim_thd_q6=landing_sim_thd_q6,
            max_acq_frames=landing_max_frames,
        )
        if self.landing.mode != 'off':
            min_phys_q8 = (self.landing.max_range + 2) << 8
            if self.max_phys_v_q8 < min_phys_q8:
                self.max_phys_v_q8 = min_phys_q8
            if self.max_accel_q8 < min_phys_q8:
                self.max_accel_q8 = min_phys_q8
        self.consec_loss_cnt = 0
        self.loss_reacq_count = 0

        self.stats = {
            'frames': 0,
            'coast_frames': 0,
            'coast_sharp_rejects': 0,
            'coast_exit_holds': 0,
            'center_hit_frames': 0,
            'border_hit_frames': 0,
            'recenter_frames': 0,
            'hill_climb_frames': 0,
            'keyframe_updates': 0,
            'spike_clamped_frames': 0,
        }
        self.fp_stats = {
            'feature_bits': self.feat_bits,
            'feature_shift': self.feat_shift,
            'subpixel_mode': self.subpixel_mode,
            'zero_mean_cov': self.zero_mean_cov,
            'overflow_count': 0,
            'sat_pixels': 0,
            'total_feature_pixels': 0,
            'max_filter_acc': 0,
            'max_corr_acc': 0,
            'max_mul_acc': 0,
            'max_subpel_det': 0,
            'subpel_fallback_1d_count': 0,
            'subpel_zeroed_count': 0,
            'subpel_guard_trig_count': 0,
            'subpel_damp_trig_count': 0,
        }
        self._validate_filter_config()
        self._bw_raw_bits = int(raw_bits) if raw_bits is not None else None
        self._bw_roi_shape = tuple(roi_shape) if roi_shape is not None else None  # (H_rows, W_cols)
        self._bw_specs = {}
        self._bw_max = {}
        self._bw_ovf = {}
        self._bw_initialized = False
        self._init_bitwidth_specs()
        if self.static_bias_table_q8 is not None:
            self._check_bs_s24_overflow()
            bs_max = int(np.max(np.abs(self.static_bias_table_q8)))
            self._bw_record('csbc_bs_q8', bs_max)

    def _init_bitwidth_specs(self, raw_frame=None):
        """依當下 (P_in, W x H, N, bandpass_type, apply_csbc) 動態計算整條 Pipeline 16 個關鍵節點之理論安全位寬"""
        if raw_frame is not None:
            h, w = raw_frame.shape
            self._bw_roi_shape = (int(h), int(w))
            if self._bw_raw_bits is None:
                if raw_frame.dtype == np.uint8:
                    self._bw_raw_bits = 8
                else:
                    max_pix = int(np.max(raw_frame)) if raw_frame.size > 0 else 0
                    self._bw_raw_bits = 10 if (max_pix > 255 or (h == 40 and w == 40)) else 8
        P_in = self._bw_raw_bits if self._bw_raw_bits is not None else 8
        if self._bw_roi_shape is not None:
            H, W = self._bw_roi_shape
        else:
            H, W = (40, 40) if P_in >= 10 else (36, 36)

        bt = str(self.bandpass_type).lower()
        # SurfaceMode=auto 時共用同一組矽智財匯流排，依雙路徑最大可能位寬 (max(desk 4b, glass _glass_feat_bits) + bandpass3x7 + CSBC) 配置規格，避免切換假溢位
        if self.surface_mode == 'auto':
            W_f, H_f = max(8, W - 2), max(8, H - 2)
            filt_bits, filt_formula = P_in + 9, "S(P_in+9) [auto]"
            N = max(4, int(self._glass_feat_bits), int(self.feat_bits))
            has_csbc = True
        elif bt in ('corner3x3', 'same_sign_corner3x3', 'hessian_shrink') or (self.use_corner_filter and not self.use_bandpass_filter and bt == 'none'):
            W_f, H_f = max(8, W - 2), max(8, H - 2)
            if bt == 'hessian_shrink':
                filt_bits, filt_formula = P_in + 3, "S(P_in+3)"
            else:
                filt_bits, filt_formula = P_in + 2, "S(P_in+2)"
            N = int(self.feat_bits)
            has_csbc = (self.static_bias_table_q8 is not None) or (self._glass_bias_table_q8 is not None)
        elif bt == 'bandpass3x7_r0':
            W_f, H_f = max(8, W - 6), max(8, H - 2)
            filt_bits, filt_formula = P_in + 8, "S(P_in+8)"
            N = int(self.feat_bits)
            has_csbc = (self.static_bias_table_q8 is not None) or (self._glass_bias_table_q8 is not None)
        elif bt in ('box2_saddle3', 'box2_lap4', 'box2_lap8', 'box2_hessian', 'box2_hessian_over', 'box2_hessian_auto', 'box2_extrema8'):
            W_f, H_f = max(8, W - 3), max(8, H - 3)
            if bt in ('box2_lap8', 'box2_hessian_auto'):
                filt_bits, filt_formula = P_in + 6, "S(P_in+6)"
            elif bt in ('box2_hessian', 'box2_hessian_over'):
                filt_bits, filt_formula = P_in + 5, "S(P_in+5)"
            else:
                filt_bits, filt_formula = P_in + 4, "S(P_in+4)"
            N = int(self.feat_bits)
            has_csbc = (self.static_bias_table_q8 is not None) or (self._glass_bias_table_q8 is not None)
        elif bt in ('dog5x5_zn', 'wide_dog5x5', 'star8_corner5x5'):
            W_f, H_f = max(8, W - 4), max(8, H - 4)
            if bt == 'wide_dog5x5':
                filt_bits, filt_formula = P_in + 6, "S(P_in+6)"
            elif bt == 'star8_corner5x5':
                filt_bits, filt_formula = P_in + 3, "S(P_in+3)"
            else:
                filt_bits, filt_formula = P_in + 5, "S(P_in+5)"
            N = int(self.feat_bits)
            has_csbc = (self.static_bias_table_q8 is not None) or (self._glass_bias_table_q8 is not None)
        elif bt == 'optnavi_ctrl':
            W_f, H_f = max(8, W - 5), max(8, H - 5)
            filt_bits, filt_formula = P_in + 6, "S(P_in+6)"
            N = int(self.feat_bits)
            has_csbc = (self.static_bias_table_q8 is not None) or (self._glass_bias_table_q8 is not None)
        else:
            W_f, H_f = max(8, W - 6), max(8, H - 2)
            filt_bits, filt_formula = P_in + 9, "S(P_in+9)"
            N = int(self.feat_bits)
            has_csbc = (self.static_bias_table_q8 is not None) or (self._glass_bias_table_q8 is not None)

        lim = (1 << (N - 1)) - 1
        B_wh = (W * H - 1).bit_length() if (W * H) > 1 else 1
        B_A = (W_f * H_f - 1).bit_length() if (W_f * H_f) > 1 else 1
        B_H = (H_f - 1).bit_length() if H_f > 1 else 1

        if not has_csbc:
            P = 2 * N + 7
            patch_formula = "S(2N+7)"
        elif self.ae_scalar_mode == 'none':
            P = 2 * N + 8
            patch_formula = "S(2N+8)"
        else:
            P = ((5 * lim * lim) << 8).bit_length() + 1
            patch_formula = "S(2N+9/10)"

        sm = self.subpixel_mode
        if sm == 'parabolic_2d':
            det_bits, det_formula = 28, "S28 (CLZ S13)"
        elif sm in ('parabolic_2d_force', 'parabolic_2d_zero'):
            det_bits = 2 * self.clz_mag_bits + 4
            tag = 'force' if sm == 'parabolic_2d_force' else 'zero'
            det_formula = f"S{det_bits} (CLZ S{self.clz_mag_bits + 1} {tag})"
        elif sm == 'parabolic_2d_tikhonov':
            det_bits = 2 * self.clz_mag_bits + 4
            det_formula = f"S{det_bits} (CLZ S{self.clz_mag_bits + 1} tikh)"
        elif sm == 'parabolic_2d_clz_s11':
            det_bits, det_formula = 24, "S24 (CLZ S11)"
        elif sm == 'parabolic_2d_clz_s10':
            det_bits, det_formula = 22, "S22 (CLZ S10)"
        elif sm == 'parabolic_2d_clz_s9':
            det_bits, det_formula = 20, "S20 (CLZ S9)"
        elif sm == 'parabolic_2d_clz_s8':
            det_bits, det_formula = 18, "S18 (CLZ S8)"
        elif sm == 'parabolic_2d_clz_s7':
            det_bits, det_formula = 16, "S16 (CLZ S7 0-mul)"
        elif sm == 'parabolic_2d_decomp_max_q8':
            det_bits, det_formula = 19, "S19 (decomp_max Q.8)"
        elif sm == 'parabolic_2d_decomp_max_q7':
            det_bits, det_formula = 17, "S17 (decomp_max Q.7)"
        elif sm == 'parabolic_2d_decomp_max_q6':
            det_bits, det_formula = 15, "S15 (decomp_max Q.6)"
        elif sm == 'parabolic_2d_decomp_guard_m':
            det_bits, det_formula = 16, "S16 (Q.12 guard_M)"
        elif sm == 'parabolic_2d_approx_guard_m':
            det_bits, det_formula = 10, "S10 (2-step Q.6 guard_M)"
        elif sm == 'parabolic_2d_decomp':
            det_bits, det_formula = 16, "S16 (Q.12)"
        elif sm == 'parabolic_2d_approx_s7':
            det_bits, det_formula = 13, "S13 (7x7 mul prod)"
        elif sm == 'parabolic_2d_approx':
            det_bits, det_formula = 10, "S10 (2-step Q.6)"
        else:
            det_bits, det_formula = P + 6, "S(P+6)"

        specs = [
            ('ae_sum',            'S0', False, P_in + B_wh,      "U(P_in+ceil(log2(W*H)))"),
            ('bg_sum_shr4',       'S0', False, P_in + B_wh - 4,  "U(P_in+ceil(log2(W*H))-4)"),
            ('filter_acc',        'S1', True,  filt_bits,        filt_formula),
            ('feature_map',       'S1', True,  N,                "S(N)"),
            ('corr_sum_rc',       'S2', True,  2 * N - 1 + B_A,  "S(2N-1+B_A)"),
            ('corr_mul_w',        'S2', True,  2 * N + 15 + B_H, "S(2N+15+B_H)"),
            ('patch_cov_q8',      'S2', True,  P,                patch_formula),
            ('csbc_bs_q8',        'S3', True,  2 * N + 8,        "S(2N+8)"),
            ('sharp_margin',      'S3', True,  P + 4,            "S(P+4)"),
            ('subpel_a1_a2_a5',   'S4', True,  P + 4,            "S(P+4)"),
            ('subpel_dx_dy',      'S4', True,  P + 6,            "S(P+6)"),
            ('subpel_det_or_den', 'S4', True,  det_bits,         det_formula),
            ('subpel_out_q5',     'S4', True,  self.subpel_bit + 1, "S6 (1s+0i+5f)"),
            ('vel_q8',            'S5', True,  16,               "S16 (1s+7i+8f)"),
            ('dist2_q16',         'S5', False, 24,               "U24 (0s+8i+16f)"),
            ('postproc_rem_q8',   'S6', True,  16,               "S16 (1s+7i+8f)"),
        ]
        self._bw_order = [s[0] for s in specs]
        self._bw_params = {
            'raw_bits': P_in,
            'roi_w': W,
            'roi_h': H,
            'feat_w': W_f,
            'feat_h': H_f,
            'feat_bits': N,
            'bandpass_type': bt,
            'subpixel_mode': sm,
            'has_csbc': has_csbc,
            'patch_bits_P': P,
        }
        for name, stage, signed, bits, formula in specs:
            lim_val = ((1 << (bits - 1)) - 1) if signed else ((1 << bits) - 1)
            self._bw_specs[name] = {
                'stage': stage,
                'signed': signed,
                'spec_bits': bits,
                'formula': formula,
                'limit': lim_val,
            }
            if name not in self._bw_max:
                self._bw_max[name] = 0
                self._bw_ovf[name] = 0
        if raw_frame is not None:
            self._bw_initialized = True

    def _bw_record(self, name, abs_val):
        """輕量單節點位寬探針 (記錄實測最大絕對值與理論位寬溢位次數，不改動任何數值)"""
        v = int(abs_val)
        if v > self._bw_max[name]:
            self._bw_max[name] = v
        if v > self._bw_specs[name]['limit']:
            self._bw_ovf[name] += 1

    def get_bitwidth_report(self):
        """
        回傳全 Pipeline 動態位寬體檢報告 (供 run_meta.json 與終端機摘要輸出):
          每個節點含 spec_bits, measured_max_abs, used_bits, margin_bits, ovf_count。
        """
        nodes = []
        total_ovf = 0
        for name in self._bw_order:
            sp = self._bw_specs[name]
            m_abs = int(self._bw_max[name])
            signed = sp['signed']
            prefix = 'S' if signed else 'U'
            if m_abs == 0:
                used_bits = 1
            else:
                used_bits = (m_abs.bit_length() + 1) if signed else m_abs.bit_length()
            spec_bits = int(sp['spec_bits'])
            margin_bits = spec_bits - used_bits
            ovf = int(self._bw_ovf[name])
            total_ovf += ovf
            nodes.append({
                'name': name,
                'stage': sp['stage'],
                'signed': signed,
                'formula': sp['formula'],
                'spec_bits': spec_bits,
                'spec_fmt': f"{prefix}{spec_bits}",
                'measured_max_abs': m_abs,
                'used_bits': used_bits,
                'used_fmt': f"{prefix}{used_bits}",
                'margin_bits': margin_bits,
                'ovf_count': ovf,
            })
        return {
            'params': dict(self._bw_params),
            'nodes': nodes,
            'total_ovf_count': total_ovf,
        }

    def format_bitwidth_report(self):
        """格式化精簡終端機位寬體檢表"""
        rep = self.get_bitwidth_report()
        p = rep['params']
        lines = [
            f"  [Bit-Width 體檢表] P_in=U{p['raw_bits']}, ROI={p['roi_w']}x{p['roi_h']} (col x row), "
            f"Feat={p['feat_w']}x{p['feat_h']} S{p['feat_bits']}, Filter={p['bandpass_type']}, "
            f"Subpel={p['subpixel_mode']}, CSBC={'ON' if p['has_csbc'] else 'OFF'} (P=S{p['patch_bits_P']})",
            "  Stage | Signal / Buffer   | Formula                   | Spec |   Measured Max | Used | Margin | Ovf",
            "  ------+-------------------+---------------------------+------+----------------+------+--------+----",
        ]
        for nd in rep['nodes']:
            lines.append(
                f"  {nd['stage']:<5s} | {nd['name']:<17s} | {nd['formula']:<25s} | "
                f"{nd['spec_fmt']:<4s} | {nd['measured_max_abs']:>14,d} | {nd['used_fmt']:<4s} | "
                f"{nd['margin_bits']:>+4d} b | {nd['ovf_count']:>3d}"
            )
        return "\n".join(lines)

    def _check_bs_s24_overflow(self):
        """顯式檢查 static_bias_table_q8 是否超出 S24 ([-8388608, +8388607])"""
        if self.static_bias_table_q8 is None:
            return
        s24_hi = (1 << 23) - 1
        s24_lo = -(1 << 23)
        ovf = int(np.sum((self.static_bias_table_q8 > s24_hi) | (self.static_bias_table_q8 < s24_lo)))
        if ovf > 0:
            self.fp_stats['overflow_count'] += ovf
            np.clip(self.static_bias_table_q8, s24_lo, s24_hi, out=self.static_bias_table_q8)
        if hasattr(self, '_bw_specs') and 'csbc_bs_q8' in self._bw_specs:
            self._bw_record('csbc_bs_q8', int(np.max(np.abs(self.static_bias_table_q8))))

    def _reset_csbc_scan_state(self):
        """清空 41 格中心對稱掃描緩衝區與 3 個純量暫存器"""
        self.csbc_scan_active = False
        self.csbc_scan_idx = 0
        self.csbc_scan_sub_idx = 0
        self.csbc_scan_max_raw = -(1 << 30)
        self.csbc_scan_max_asym = 0
        self.csbc_scan_pair_tmp = 0
        if len(self._sym_lag_pairs) != len(self.csbc_obs_buf):
            self.csbc_obs_buf = np.zeros(len(self._sym_lag_pairs), dtype=np.int32)
        else:
            self.csbc_obs_buf.fill(0)

    def _validate_filter_config(self):
        """嚴格檢查定點數模式濾波器配置，禁止靜默 fallback 回 bandpass3x7"""
        bt = str(self.bandpass_type).lower()
        if bt in (
            'corner3x3', 'same_sign_corner3x3', 'hessian_shrink',
            'box2_hessian', 'box2_hessian_over', 'box2_hessian_auto',
            'star8_corner5x5', 'box2_extrema8',
            'optnavi_ctrl', 'box2_saddle3', 'box2_lap4', 'box2_lap8', 'dog5x5_zn', 'wide_dog5x5',
        ):
            return
        if self.use_corner_filter and (not self.use_bandpass_filter) and bt == 'none':
            return
        if self.use_bandpass_filter and bt in ('bandpass3x7', 'bandpass3x7_r0'):
            return
        raise ValueError(
            f"FixedPointTracker 不支援的濾波器設定: bandpass_type={self.bandpass_type!r}, "
            f"use_bandpass_filter={self.use_bandpass_filter}, use_corner_filter={self.use_corner_filter}。"
            f"支援選項: 'bandpass3x7', 'bandpass3x7_r0', 'box2_lap4', 'box2_lap8', "
            f"'dog5x5_zn', 'wide_dog5x5', 'optnavi_ctrl', 'box2_saddle3', 'corner3x3'。"
        )

    def _apply_surface_profile(self, surf):
        """Stage D 共用硬體路徑切換: 切換 8b CSD 3x7+CSBC (玻璃) 或 4b Corner3x3+0B FPN (高紋理/重複條紋)"""
        if surf == 'desk':
            self.active_surface = 'desk'
            self.use_corner_filter = True
            self.use_bandpass_filter = False
            self.bandpass_type = 'none'
            self.feat_bits = 4
            self.feat_shift = 2
            self.static_bias_table_q8 = None
            kf_px = self.keyframe_dist_cfg
            max_px = 6.0
            self.kf_d2_q16 = int(round((kf_px * 256.0) ** 2))
            self.max_d2_q16 = int(round((max_px * 256.0) ** 2))
        else:
            self.active_surface = 'glass'
            self.use_corner_filter = False
            self.use_bandpass_filter = True
            self.bandpass_type = self._glass_bandpass_type
            self.feat_bits = self._glass_feat_bits
            self.feat_shift = self._glass_feat_shift
            self.static_bias_table_q8 = self._glass_bias_table_q8
            if self.static_bias_table_q8 is not None:
                self.csbc_max_lag = (self.static_bias_table_q8.shape[0] - 1) // 2
                if (self.online_csbc_mode in ('cold', 'mini_anchor_cold') and self.csbc_warmup_done_frame < 0) or (
                    self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a') and (not self.bs_valid)
                ):
                    self.base_bs00_q8 = 0
                    self._update_csbc_thresholds(1)
                else:
                    self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[self.csbc_max_lag, self.csbc_max_lag]))
                    self._update_csbc_thresholds(self.base_bs00_q8)
                kf_px = min(self.keyframe_dist_cfg, 2.0)
                max_px = min(6.0, max(2.5, float(self.csbc_max_lag) - 0.5))
            else:
                kf_px = self.keyframe_dist_cfg
                max_px = 6.0
            self.kf_d2_q16 = int(round((kf_px * 256.0) ** 2))
            self.max_d2_q16 = int(round((max_px * 256.0) ** 2))
        if hasattr(self, 'fp_stats'):
            self.fp_stats['feature_bits'] = self.feat_bits
            self.fp_stats['feature_shift'] = self.feat_shift
        if hasattr(self, '_bw_specs') and self._bw_specs:
            self._init_bitwidth_specs()

    def _update_csbc_thresholds(self, bs00_q8):
        """以純整數依當前有效 B_S(0,0) 更新 CSBC 滑行與 Keyframe 門檻"""
        if bs00_q8 <= 0:
            self.csbc_bs00_q8 = 0
            self.th_coast_sc_q8 = 0
            self.th_coast_var_q8 = 0
            self.th_kf_var_q8 = 0
            return
        bs00 = max(1, int(bs00_q8))
        self.csbc_bs00_q8 = bs00
        self.th_coast_sc_q8 = (bs00 * 13) >> 8   # ~ 0.05 * bs00
        self.th_coast_var_q8 = (bs00 * 8) >> 8   # ~ 0.03 * bs00
        self.th_kf_var_q8 = (bs00 * 20) >> 8     # ~ 0.08 * bs00

    def preprocess_frame_int(self, raw_frame):
        """純整數前處理 (CSD 3x7 / OptNavi box2+saddle3+corner / 單級 Corner 3x3)，禁止靜默 fallback"""
        bt = str(self.bandpass_type).lower()
        if bt == 'corner3x3' or (self.use_corner_filter and not self.use_bandpass_filter and bt == 'none'):
            feat, sat_c, tot_p, m_acc, ovf = corner3x3_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits, flat_bias=self.corner_flat_bias
            )
        elif bt == 'optnavi_ctrl':
            feat, sat_c, tot_p, m_acc, ovf = optnavi_ctrl_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits, flat_bias=0
            )
        elif bt == 'box2_saddle3':
            feat, sat_c, tot_p, m_acc, ovf = box2_saddle3_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'box2_lap4':
            feat, sat_c, tot_p, m_acc, ovf = box2_lap4_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'box2_lap8':
            feat, sat_c, tot_p, m_acc, ovf = box2_lap8_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'dog5x5_zn':
            feat, sat_c, tot_p, m_acc, ovf = dog5x5_zn_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'wide_dog5x5':
            feat, sat_c, tot_p, m_acc, ovf = wide_dog5x5_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'same_sign_corner3x3':
            feat, sat_c, tot_p, m_acc, ovf = same_sign_corner3x3_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'hessian_shrink':
            feat, sat_c, tot_p, m_acc, ovf = hessian_shrink3x3_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'box2_hessian':
            feat, sat_c, tot_p, m_acc, ovf = box2_hessian_shrink_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'box2_hessian_over':
            feat, sat_c, tot_p, m_acc, ovf = box2_hessian_shrink_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits, over_sh=3, deadzone=4
            )
        elif bt == 'star8_corner5x5':
            feat, sat_c, tot_p, m_acc, ovf = star8_samesign5x5_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'box2_extrema8':
            feat, sat_c, tot_p, m_acc, ovf = box2_extrema8_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif bt == 'box2_hessian_auto':
            feat, sat_c, tot_p, m_acc, ovf = self._preprocess_box2_hessian_auto_int(raw_frame)
        elif self.use_bandpass_filter and bt == 'bandpass3x7_r0':
            feat, sat_c, tot_p, m_acc, ovf = csd_bandpass3x7_r0_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        elif self.use_bandpass_filter and bt == 'bandpass3x7':
            feat, sat_c, tot_p, m_acc, ovf = csd_bandpass3x7_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        else:
            raise ValueError(
                f"FixedPointTracker 不支援的濾波器設定: bandpass_type={self.bandpass_type!r}, "
                f"use_bandpass_filter={self.use_bandpass_filter}, use_corner_filter={self.use_corner_filter}。"
                f"支援選項: 'bandpass3x7', 'bandpass3x7_r0', 'box2_lap4', 'box2_lap8', "
                f"'dog5x5_zn', 'wide_dog5x5', 'optnavi_ctrl', 'box2_saddle3', 'corner3x3'。"
            )

        self.fp_stats['sat_pixels'] += sat_c
        self.fp_stats['total_feature_pixels'] += tot_p
        if m_acc > self.fp_stats['max_filter_acc']:
            self.fp_stats['max_filter_acc'] = m_acc
        self.fp_stats['overflow_count'] += ovf
        self._bw_record('filter_acc', m_acc)
        if feat.size > 0:
            self._bw_record('feature_map', int(np.max(np.abs(feat))))
        return feat

    def _preprocess_box2_hessian_auto_int(self, raw_frame):
        """
        路線一: 共用 3 條 Line Buffer (box2 + 3x3) 之 0-mul 全局條紋自動切換濾波核:
          - 以去極性 Hessian 全局方向相干度 g_coh / g_tot 判別全局平行條紋 (開迴路零乒乓震盪):
              進入條紋護盾: g_coh * 4  > g_tot * 3   (0.7500)
              退出條紋護盾: g_coh * 16 < g_tot * 11  (0.6875)
          - 條紋模式 (auto_stripe_active=True): 輸出 box2_hessian (shift = max(1, feat_shift - 1))
          - 線性模式 (auto_stripe_active=False): 無 CSBC 桌面輸出同電路零額外成本之 box2_saddle3 (shift = feat_shift)，
            有 CSBC 玻璃輸出同視窗等向 box2_lap8 (shift = feat_shift)，兼顧超低 rev_glitch 與玻璃微塵相容性。
        """
        x = np.asarray(raw_frame, dtype=np.int32)
        b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
        m2, u2, v2, r2 = _hessian_components_3x3(b)

        du = np.where(m2 >= 0, u2, -u2)
        dv = np.where(m2 >= 0, v2, -v2)
        su = abs(int(np.sum(du)))
        sv = abs(int(np.sum(dv)))
        g_coh = max(su, sv) + ((3 * min(su, sv)) >> 3)
        g_tot = max(1, int(np.sum(np.abs(m2))))

        self._auto_stripe_just_switched = False
        if not self._auto_stripe_initialized:
            self.auto_stripe_active = ((g_coh << 2) > (g_tot * 3))
            self.auto_stripe_db_cnt = 0
            self._auto_stripe_initialized = True
        else:
            if not self.auto_stripe_active:
                if (g_coh << 2) > (g_tot * 3):
                    self.auto_stripe_db_cnt += 1
                    if self.auto_stripe_db_cnt >= 8:
                        self.auto_stripe_active = True
                        self.auto_stripe_db_cnt = 0
                        self.auto_stripe_switches += 1
                        self._auto_stripe_just_switched = True
                else:
                    self.auto_stripe_db_cnt = 0
            else:
                if (g_coh << 4) < (g_tot * 11):
                    self.auto_stripe_db_cnt += 1
                    if self.auto_stripe_db_cnt >= 8:
                        self.auto_stripe_active = False
                        self.auto_stripe_db_cnt = 0
                        self.auto_stripe_switches += 1
                        self._auto_stripe_just_switched = True
                else:
                    self.auto_stripe_db_cnt = 0

        if self.auto_stripe_active:
            self.auto_stripe_frames += 1
            diff = np.maximum(0, np.abs(m2) - r2)
            out = np.where(m2 >= 0, diff, -diff).astype(np.int32)
            eff_shift = max(1, int(self.feat_shift) - 1)
        else:
            if self.feat_bits >= 6:
                ring8 = (
                    b[:-2, :-2] + b[:-2, 1:-1] + b[:-2, 2:]
                    + b[1:-1, :-2] + b[1:-1, 2:]
                    + b[2:, :-2] + b[2:, 1:-1] + b[2:, 2:]
                )
                out = ((b[1:-1, 1:-1] << 3) - ring8).astype(np.int32)
            else:
                out = ((b[:-2, 2:] + b[2:, :-2]) - (b[:-2, :-2] + b[2:, 2:])).astype(np.int32)
            eff_shift = int(self.feat_shift)

        max_acc = int(np.max(np.abs(out))) if out.size > 0 else 0
        ovf_cnt = int(np.sum((out > ((1 << 17) - 1)) | (out < -(1 << 17))))
        q = sym_round_rshift_arr(out, eff_shift)
        lim = (1 << (self.feat_bits - 1)) - 1
        sat_cnt = int(np.sum((q > lim) | (q < -lim)))
        q_clip = np.clip(q, -lim, lim).astype(np.int32)
        return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt

    def eval_cov_fixed_q8(self, ref_i, cur_i, ux, uy, apply_csbc=False):
        """
        無除法器面積歸一化整數協方差 (+ CSBC 查表扣除)，輸出 Q.8 整數。
        N(面積) = rw * rh；用 INV_Q16[rw], INV_Q16[rh] 兩次乘移 >>12 取代除以 rw*rh。
        若啟用 fixed_ref_core 且 |ux|,|uy|<=r，固定以 ref_i 內縮 r 格共同核心做相關以消除參考邊界相位偏置。
        """
        h, w = ref_i.shape
        if (
            self.fixed_ref_core
            and (not apply_csbc)
            and abs(ux) <= self.r
            and abs(uy) <= self.r
            and h >= (2 * self.r + 8)
            and w >= (2 * self.r + 8)
        ):
            y1, y2 = self.r, h - self.r
            x1, x2 = self.r, w - self.r
        else:
            y1, y2 = max(0, -uy), min(h, h - uy)
            x1, x2 = max(0, -ux), min(w, w - ux)
        rw, rh = x2 - x1, y2 - y1
        if rh < 8 or rw < 8:
            return -(1 << 30)

        subR = ref_i[y1:y2, x1:x2]
        subC = cur_i[y1 + uy:y2 + uy, x1 + ux:x2 + ux]

        sum_rc = int(np.sum(subR * subC))  # S(2N-1+B_A) (1s+(2N+B_A-2)i+0f) | exact acc (4b:S18, 8b:S26)
        abs_rc = abs(sum_rc)
        if abs_rc > self.fp_stats['max_corr_acc']:
            self.fp_stats['max_corr_acc'] = abs_rc
        self._bw_record('corr_sum_rc', abs_rc)
        # 嚴格依檔頭硬體規格 S26 ([-33554432, +33554431]) 檢查相關累加器溢位
        if sum_rc > ((1 << 25) - 1) or sum_rc < -(1 << 25):
            self.fp_stats['overflow_count'] += 1

        iw, ih = INV_Q16[rw], INV_Q16[rh]  # U14 (0s+0i+14f) | 1D area reciprocal ROM
        mul_w = sum_rc * iw                # S(2N+15+B_H) | exact mul (4b:S29, 8b:S37, chk S40)
        abs_mul_w = abs(mul_w)
        if abs_mul_w > self.fp_stats['max_mul_acc']:
            self.fp_stats['max_mul_acc'] = abs_mul_w
        self._bw_record('corr_mul_w', abs_mul_w)
        if abs_mul_w > ((1 << 39) - 1):
            self.fp_stats['overflow_count'] += 1

        # (sum_rc << 8) / (rw*rh) = sym_round_rshift(sym_round_rshift(sum_rc * INV_Q16[rw], 12) * INV_Q16[rh], 12)
        avg_rc_q8 = sym_round_rshift(sym_round_rshift(mul_w, 12) * ih, 12)  # S(2N+7) (Q.8) | SYM_ROUND >>12 x2
        if self.zero_mean_cov:
            sum_r = int(np.sum(subR))      # S(N+B_A) | exact row-col sum
            sum_c = int(np.sum(subC))      # S(N+B_A) | exact row-col sum
            avg_r_q8 = sym_round_rshift(sym_round_rshift(sum_r * iw, 12) * ih, 12)  # S(N+8) (Q.8) | SYM_ROUND >>12 x2
            avg_c_q8 = sym_round_rshift(sym_round_rshift(sum_c * iw, 12) * ih, 12)  # S(N+8) (Q.8) | SYM_ROUND >>12 x2
            cov_q8 = avg_rc_q8 - sym_round_rshift(avg_r_q8 * avg_c_q8, 8)           # S(2N+7) (Q.8) | zero-mean cov
        else:
            cov_q8 = avg_rc_q8

        if apply_csbc and self.static_bias_table_q8 is not None:
            L = self.csbc_max_lag
            if abs(ux) <= L and abs(uy) <= L:
                bval = int(self.static_bias_table_q8[uy + L, ux + L])  # S(2N+8) (Q.8) | static bias B_S
                if self._frame_ae_scale_q8 != 256:
                    bval = sym_round_rshift(bval * self._frame_ae_scale_q8, 8)  # S(2N+10) (Q.8) | AE scaled B_S
                cov_q8 -= bval                                         # S(P) (1s+(P-9)i+8f) | patch_int
        self._bw_record('patch_cov_q8', abs(cov_q8))
        return cov_q8

    def eval_cov_mini_anchor_q8(self, mini_a, x0, y0, cur_i, ux, uy):
        """
        Center-1/4 Mini-Anchor 純整數面積歸一化協方差 (128~162 B 4-bit SRAM, -75% Anchor 面積):
          mini_a[0:mh, 0:mw] 對應原始 cur_i[y0:y0+mh, x0:x0+mw]，保持 1x 連續像素平移對稱性。
          嚴格檢查 S26 / S40 溢位。
        """
        mh, mw = mini_a.shape
        fh, fw = cur_i.shape
        r1 = max(0, -(y0 + uy))
        r2 = min(mh, fh - (y0 + uy))
        c1 = max(0, -(x0 + ux))
        c2 = min(mw, fw - (x0 + ux))

        rw_m = c2 - c1
        rh_m = r2 - r1
        if rh_m < 4 or rw_m < 4:
            return -(1 << 30)

        subR = mini_a[r1:r2, c1:c2]
        subC = cur_i[y0 + uy + r1:y0 + uy + r2, x0 + ux + c1:x0 + ux + c2]

        sum_rc = int(np.sum(subR * subC))
        abs_rc = abs(sum_rc)
        if abs_rc > self.fp_stats['max_corr_acc']:
            self.fp_stats['max_corr_acc'] = abs_rc
        self._bw_record('corr_sum_rc', abs_rc)
        if sum_rc > ((1 << 25) - 1) or sum_rc < -(1 << 25):
            self.fp_stats['overflow_count'] += 1

        iw, ih = INV_Q16[rw_m], INV_Q16[rh_m]
        mul_w = sum_rc * iw
        abs_mul_w = abs(mul_w)
        if abs_mul_w > self.fp_stats['max_mul_acc']:
            self.fp_stats['max_mul_acc'] = abs_mul_w
        self._bw_record('corr_mul_w', abs_mul_w)
        if abs_mul_w > ((1 << 39) - 1):
            self.fp_stats['overflow_count'] += 1

        avg_rc_q8 = sym_round_rshift(sym_round_rshift(mul_w, 12) * ih, 12)
        if self.zero_mean_cov:
            sum_r = int(np.sum(subR))
            sum_c = int(np.sum(subC))
            avg_r_q8 = sym_round_rshift(sym_round_rshift(sum_r * iw, 12) * ih, 12)
            avg_c_q8 = sym_round_rshift(sym_round_rshift(sum_c * iw, 12) * ih, 12)
            cov_q8 = avg_rc_q8 - sym_round_rshift(avg_r_q8 * avg_c_q8, 8)
        else:
            cov_q8 = avg_rc_q8
        return cov_q8

    @staticmethod
    def calibrate_csbc_table_fixed(raw_loader_fn, total_frames, preprocess_int_fn,
                                   max_lag=4, zero_mean_cov=True, return_bg_cal=False):
        """
        純整數離線批次跨幀 CSBC 靜態偏置表校準 (輸出 int32 中心對稱 Q.8 表，共 41 個對稱純量；
        區別於執行期因果更新 _update_online_csbc_fsm)。
        若 return_bg_cal=True，同時回傳校準基準亮度 bg_cal_level (純整數)。
        """
        lag_f = max(60, total_frames // 10)
        if total_frames <= lag_f + 5:
            lag_f = max(1, total_frames // 3)
        step = max(1, (total_frames - lag_f) // 100)

        def _collect(min_sad):
            samp = {(dy, dx): [] for dy in range(-max_lag, max_lag + 1) for dx in range(-max_lag, max_lag + 1)}
            bg_vals = []
            cnt = 0
            for idx in range(0, max(1, total_frames - lag_f), step):
                fa = raw_loader_fn(idx)
                fb = raw_loader_fn(idx + lag_f)
                if fa is None or fb is None:
                    continue
                if int(np.mean(np.abs(fa.astype(np.int32) - fb.astype(np.int32)))) < min_sad:
                    continue
                bg_vals.append(compute_bg_sum_shr4(fa))
                A = preprocess_int_fn(fa)
                B = preprocess_int_fn(fb)
                h, w = A.shape
                for dy in range(-max_lag, max_lag + 1):
                    for dx in range(-max_lag, max_lag + 1):
                        y1, y2 = max(0, -dy), min(h, h - dy)
                        x1, x2 = max(0, -dx), min(w, w - dx)
                        rw, rh = x2 - x1, y2 - y1
                        sA = A[y1:y2, x1:x2]
                        sB = B[y1 + dy:y2 + dy, x1 + dx:x2 + dx]
                        iw, ih = INV_Q16[rw], INV_Q16[rh]
                        arc = sym_round_rshift(sym_round_rshift(int(np.sum(sA * sB)) * iw, 12) * ih, 12)
                        if zero_mean_cov:
                            ar = sym_round_rshift(sym_round_rshift(int(np.sum(sA)) * iw, 12) * ih, 12)
                            ac = sym_round_rshift(sym_round_rshift(int(np.sum(sB)) * iw, 12) * ih, 12)
                            val = arc - sym_round_rshift(ar * ac, 8)
                        else:
                            val = arc
                        samp[(dy, dx)].append(val)
                cnt += 1
            return samp, bg_vals, cnt

        samples, bg_vals, pair_cnt = _collect(min_sad=1)
        if pair_cnt < 10:
            samples, bg_vals, pair_cnt = _collect(min_sad=0)

        bs_q8 = np.zeros((2 * max_lag + 1, 2 * max_lag + 1), dtype=np.int32)
        for dy in range(-max_lag, max_lag + 1):
            for dx in range(-max_lag, max_lag + 1):
                vals = samples[(dy, dx)]
                if vals:
                    vals_sorted = sorted(vals)
                    mid = len(vals_sorted) // 2
                    bs_q8[dy + max_lag, dx + max_lag] = int(vals_sorted[mid])
        bs_q8 = sym_round_rshift_arr(bs_q8 + bs_q8[::-1, ::-1], 1).astype(np.int32)
        if return_bg_cal:
            if bg_vals:
                bg_sorted = sorted(bg_vals)
                bg_cal_level = int(bg_sorted[len(bg_sorted) // 2])
            else:
                bg_cal_level = 1
            return bs_q8, bg_cal_level
        return bs_q8

    def _update_velocity_fixed(self, fdx_q8, fdy_q8, is_coasting):
        if is_coasting:
            self.consec_coast += 1
            self.stats['coast_frames'] += 1
            if self.coast_decay_interval > 0 and (self.consec_coast % self.coast_decay_interval == 0):
                self.vx_q8 -= sym_round_rshift(self.vx_q8, 3)
                self.vy_q8 -= sym_round_rshift(self.vy_q8, 3)
            return
        self.consec_coast = 0

        cdx = max(-self.max_phys_v_q8, min(self.max_phys_v_q8, fdx_q8))
        cdy = max(-self.max_phys_v_q8, min(self.max_phys_v_q8, fdy_q8))
        ex = cdx - self.vx_q8
        ey = cdy - self.vy_q8
        if abs(ex) > self.max_accel_q8 or abs(ey) > self.max_accel_q8:
            self.stats['spike_clamped_frames'] += 1
            ex = max(-self.max_accel_q8, min(self.max_accel_q8, ex))
            ey = max(-self.max_accel_q8, min(self.max_accel_q8, ey))
            sh = 4  # >>4 (1/16)
        else:
            sh = 2  # >>2 (1/4)
        self.vx_q8 += sym_round_rshift(ex, sh)  # S16 (1s+7i+8f) | SYM_ROUND >>2/>>4
        self.vy_q8 += sym_round_rshift(ey, sh)  # S16 (1s+7i+8f) | SYM_ROUND >>2/>>4
        # 顯式檢查 vx_q8 / vy_q8 是否超出 S16 ([-32768, +32767])
        if self.vx_q8 > 32767 or self.vx_q8 < -32768:
            self.fp_stats['overflow_count'] += 1
            self.vx_q8 = max(-32768, min(32767, self.vx_q8))
        if self.vy_q8 > 32767 or self.vy_q8 < -32768:
            self.fp_stats['overflow_count'] += 1
            self.vy_q8 = max(-32768, min(32767, self.vy_q8))
        self._bw_record('vel_q8', max(abs(self.vx_q8), abs(self.vy_q8)))

    def _compute_subpixel(self, patch_int):
        bw = {}
        if self.subpixel_mode == 'optnavi_3x3':
            dx_q, dy_q, _ = subpel_optnavi_3x3_fixed(patch_int, subpel_bit=self.subpel_bit, bw_out=bw)
        elif self.subpixel_mode == 'parabolic_1d_proj':
            dx_q, dy_q, _ = subpel_parabolic_1d_proj_fixed(patch_int, subpel_bit=self.subpel_bit, bw_out=bw)
        elif self.subpixel_mode == 'parabolic_2d_approx_s7':
            dx_q, dy_q, fb1d = subpel_parabolic_2d_approx_s7_fixed(patch_int, subpel_bit=self.subpel_bit, bw_out=bw)
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_approx':
            dx_q, dy_q, fb1d = subpel_parabolic_2d_approx_fixed(patch_int, subpel_bit=self.subpel_bit, bw_out=bw)
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_decomp':
            dx_q, dy_q, fb1d, abs_den, ovf = subpel_parabolic_2d_decomp_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta=True, bw_out=bw,
                clamp_q6_63=self.subpel_clamp63, den_damp_q12=self.subpel_den_damp_q12,
            )
            if abs_den > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_den
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_decomp_guard_m':
            dx_q, dy_q, fb1d, abs_den, ovf = subpel_parabolic_2d_decomp_guard_m_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta=True, bw_out=bw,
                clamp_q6_63=self.subpel_clamp63, den_damp_q12=self.subpel_den_damp_q12,
            )
            if abs_den > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_den
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_approx_guard_m':
            dx_q, dy_q, fb1d = subpel_parabolic_2d_approx_guard_m_fixed(
                patch_int, subpel_bit=self.subpel_bit, bw_out=bw
            )
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_force':
            dx_q, dy_q, fb1d, abs_det, ovf, guard_trig = subpel_parabolic_2d_force_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta='full', bw_out=bw,
                clz_mag_bits=self.clz_mag_bits,
            )
            if abs_det > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_det
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if guard_trig:
                self.fp_stats['subpel_guard_trig_count'] += 1
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_zero':
            dx_q, dy_q, zeroed, abs_det, ovf, guard_trig = subpel_parabolic_2d_zero_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta='full', bw_out=bw,
                clz_mag_bits=self.clz_mag_bits,
            )
            if abs_det > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_det
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if guard_trig:
                self.fp_stats['subpel_guard_trig_count'] += 1
            if zeroed:
                self.fp_stats['subpel_zeroed_count'] += 1
        elif self.subpixel_mode == 'parabolic_2d_tikhonov':
            dx_q, dy_q, fb1d, abs_det, ovf, damp_trig = subpel_parabolic_2d_tikhonov_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta='full', bw_out=bw,
                clz_mag_bits=self.clz_mag_bits,
                tikh_cond_shift=self.tikh_cond_shift,
                tikh_damp_shift=self.tikh_damp_shift,
            )
            if abs_det > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_det
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if damp_trig:
                self.fp_stats['subpel_damp_trig_count'] += 1
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode in ('parabolic_2d_decomp_max_q6', 'parabolic_2d_decomp_max_q7', 'parabolic_2d_decomp_max_q8'):
            qb = 6 if self.subpixel_mode.endswith('_q6') else (7 if self.subpixel_mode.endswith('_q7') else 8)
            dx_q, dy_q, fb1d, abs_den, ovf = subpel_parabolic_2d_decomp_max_fixed(
                patch_int, q_bits=qb, subpel_bit=self.subpel_bit, return_meta=True, bw_out=bw
            )
            if abs_den > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_den
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        elif self.subpixel_mode in ('parabolic_2d_clz_s7', 'parabolic_2d_clz_s8', 'parabolic_2d_clz_s9', 'parabolic_2d_clz_s10', 'parabolic_2d_clz_s11'):
            clz_mb_map = {
                'parabolic_2d_clz_s7': 6,
                'parabolic_2d_clz_s8': 7,
                'parabolic_2d_clz_s9': 8,
                'parabolic_2d_clz_s10': 9,
                'parabolic_2d_clz_s11': 10,
            }
            mb = clz_mb_map[self.subpixel_mode]
            dx_q, dy_q, fb1d, abs_det, ovf = subpel_parabolic_2d_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta=True, bw_out=bw, clz_mag_bits=mb
            )
            if abs_det > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_det
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        else:
            dx_q, dy_q, fb1d, abs_det, ovf = subpel_parabolic_2d_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta=True, bw_out=bw
            )
            if abs_det > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_det
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
        if bw:
            self._bw_record('subpel_a1_a2_a5', bw.get('a1_a2_a5', 0))
            self._bw_record('subpel_dx_dy', bw.get('dx_dy', 0))
            self._bw_record('subpel_det_or_den', bw.get('det_or_den', 0))
        self._bw_record('subpel_out_q5', max(abs(dx_q), abs(dy_q)))
        return dx_q, dy_q

    def _compute_ae_inv_scale_q8(self, bg_a, bg_b, ref_cal_bg=None):
        """
        0 除法器純整數 AE 反向正規化乘數 (歸一化回 bg_cal^2)，複用 frac_div_sat1_round。
        """
        cal_bg = self.bg_cal_level if ref_cal_bg is None else int(ref_cal_bg)
        if self.ae_scalar_mode == 'raw_sum' and cal_bg > 0 and bg_a > 0 and bg_b > 0:
            ra = ratio_q8_clamp_2x(cal_bg, bg_a)
            rc2 = ratio_q8_clamp_2x(cal_bg, bg_b)
            return max(64, min(1024, sym_round_rshift(ra * rc2, 8)))
        return 256

    def _unpack_sym_buf_to_grid(self):
        """將 41 格中心對稱緩衝 (123 B) 展開為 (2L+1)x(2L+1) 完整對稱表"""
        L = self.csbc_max_lag
        side = 2 * L + 1
        obs = np.zeros((side, side), dtype=np.int32)
        for idx, (p1, p2) in enumerate(self._sym_lag_pairs):
            val = int(self.csbc_obs_buf[idx])
            dy1, dx1 = p1
            obs[dy1 + L, dx1 + L] = val
            if p2 is not None:
                dy2, dx2 = p2
                obs[dy2 + L, dx2 + L] = val
        return obs

    def _advance_sym_csbc_scan(self, feat_a, feat_b, bg_a, bg_b, budget_evals, ref_cal_bg=None, use_mini_anchor=False):
        """
        41 格中心對稱成對分時掃描引擎 (123 B SRAM + 3 純量暫存器，0 通用除法):
          - budget_evals >= 2 時同一幀成對計算 (dy, dx) 與 (-dy, -dx)，當下即時對摺並更新 max_raw / max_asym，
            消除跨 40 幀的對稱檢查時間誤差。
          - budget_evals == 1 時先暫存 pair_tmp，下一幀補算對角點後對摺。
        回傳: (done, obs_grid_or_None, is_clean_peak_sym)
        """
        if budget_evals <= 0:
            return False, None, False
        n_pairs = len(self._sym_lag_pairs)
        if not self.csbc_scan_active:
            self._reset_csbc_scan_state()
            self.csbc_scan_active = True

        inv_sc_q8 = self._compute_ae_inv_scale_q8(bg_a, bg_b, ref_cal_bg=ref_cal_bg)
        rem = int(budget_evals)

        while rem > 0 and self.csbc_scan_idx < n_pairs:
            p1, p2 = self._sym_lag_pairs[self.csbc_scan_idx]
            if p2 is None:
                # 最後一項: 中心點 (0, 0)
                dy1, dx1 = p1
                v1 = (
                    self.eval_cov_mini_anchor_q8(feat_a, self.anchor_mini_x0, self.anchor_mini_y0, feat_b, dx1, dy1)
                    if use_mini_anchor
                    else self.eval_cov_fixed_q8(feat_a, feat_b, dx1, dy1, apply_csbc=False)
                )
                if inv_sc_q8 != 256:
                    v1 = sym_round_rshift(int(v1) * inv_sc_q8, 8)
                self.csbc_obs_buf[self.csbc_scan_idx] = int(v1)
                if v1 > self.csbc_scan_max_raw:
                    self.csbc_scan_max_raw = int(v1)
                self.csbc_scan_idx += 1
                self.csbc_scan_sub_idx = 0
                self._frame_csbc_scan_evals += 1
                rem -= 1
            else:
                if self.csbc_scan_sub_idx == 0:
                    dy1, dx1 = p1
                    v1 = (
                        self.eval_cov_mini_anchor_q8(feat_a, self.anchor_mini_x0, self.anchor_mini_y0, feat_b, dx1, dy1)
                        if use_mini_anchor
                        else self.eval_cov_fixed_q8(feat_a, feat_b, dx1, dy1, apply_csbc=False)
                    )
                    if inv_sc_q8 != 256:
                        v1 = sym_round_rshift(int(v1) * inv_sc_q8, 8)
                    self.csbc_scan_pair_tmp = int(v1)
                    if v1 > self.csbc_scan_max_raw:
                        self.csbc_scan_max_raw = int(v1)
                    self.csbc_scan_sub_idx = 1
                    self._frame_csbc_scan_evals += 1
                    rem -= 1
                    if rem <= 0:
                        break
                # 計算對角點 p2 = (-dy, -dx) 並當下對摺寫入 41 格緩衝
                dy2, dx2 = p2
                v2 = (
                    self.eval_cov_mini_anchor_q8(feat_a, self.anchor_mini_x0, self.anchor_mini_y0, feat_b, dx2, dy2)
                    if use_mini_anchor
                    else self.eval_cov_fixed_q8(feat_a, feat_b, dx2, dy2, apply_csbc=False)
                )
                if inv_sc_q8 != 256:
                    v2 = sym_round_rshift(int(v2) * inv_sc_q8, 8)
                v1 = self.csbc_scan_pair_tmp
                if v2 > self.csbc_scan_max_raw:
                    self.csbc_scan_max_raw = int(v2)
                asym = abs(v1 - int(v2))
                if asym > self.csbc_scan_max_asym:
                    self.csbc_scan_max_asym = asym
                self.csbc_obs_buf[self.csbc_scan_idx] = sym_round_rshift(v1 + int(v2), 1)
                self.csbc_scan_idx += 1
                self.csbc_scan_sub_idx = 0
                self._frame_csbc_scan_evals += 1
                rem -= 1

        if self.csbc_scan_idx < n_pairs:
            return False, None, False

        origin_val = int(self.csbc_obs_buf[-1])
        asym_lim = origin_val if use_mini_anchor else (origin_val >> 1)
        is_clean_peak_sym = (
            (origin_val > 0)
            and (origin_val >= self.csbc_scan_max_raw)
            and (self.csbc_scan_max_asym < asym_lim)
        )
        obs = self._unpack_sym_buf_to_grid()
        self._reset_csbc_scan_state()
        return True, obs, is_clean_peak_sym

    def _compute_sym_csbc_obs(self, anchor_feat, cur_feat, anchor_bg, cur_bg, return_quality=False, use_mini_anchor=False):
        """
        Burst (K=0) 計算 anchor 與 cur 間 [-L, L]x[-L, L] 中心對稱協方差觀測表 (0 通用除法器)。
        """
        L = self.csbc_max_lag
        side = 2 * L + 1
        raw_obs = np.zeros((side, side), dtype=np.int32)
        for dy in range(-L, L + 1):
            for dx in range(-L, L + 1):
                raw_obs[dy + L, dx + L] = (
                    self.eval_cov_mini_anchor_q8(anchor_feat, self.anchor_mini_x0, self.anchor_mini_y0, cur_feat, dx, dy)
                    if use_mini_anchor
                    else self.eval_cov_fixed_q8(anchor_feat, cur_feat, dx, dy, apply_csbc=False)
                )
        origin_val = int(raw_obs[L, L])
        asym = int(np.max(np.abs(raw_obs - raw_obs[::-1, ::-1])))
        asym_lim = origin_val if use_mini_anchor else (origin_val >> 1)
        is_clean_peak_sym = (origin_val > 0) and (origin_val >= int(np.max(raw_obs))) and (asym < asym_lim)

        obs = sym_round_rshift_arr(raw_obs + raw_obs[::-1, ::-1], 1).astype(np.int32)
        inv_sc_q8 = self._compute_ae_inv_scale_q8(anchor_bg, cur_bg)
        if inv_sc_q8 != 256:
            obs = sym_round_rshift_arr(obs.astype(np.int64) * inv_sc_q8, 8).astype(np.int32)
        if return_quality:
            return obs, is_clean_peak_sym
        return obs

    def _refresh_csbc_anchor(self, cur_frame, frame_idx, cur_var_q8=None):
        """刷新線上 CSBC 因果錨點幀與累進位移計數器 (mini_anchor_cold 僅存 Stride-2, -75% SRAM)"""
        if self.online_csbc_mode == 'mini_anchor_cold':
            fh, fw = cur_frame.shape
            mw, mh = (fw + 1) >> 1, (fh + 1) >> 1
            x0, y0 = (fw - mw) >> 1, (fh - mh) >> 1
            mini = cur_frame[y0:y0 + mh, x0:x0 + mw].copy()
            self.anchor_feat = mini
            self.anchor_mini_h, self.anchor_mini_w = int(mh), int(mw)
            self.anchor_mini_x0, self.anchor_mini_y0 = int(x0), int(y0)
            self.anchor_var_q8 = (
                int(cur_var_q8)
                if cur_var_q8 is not None
                else self.eval_cov_mini_anchor_q8(mini, x0, y0, cur_frame, 0, 0)
            )
        else:
            self.anchor_feat = cur_frame.copy()
            self.anchor_mini_h, self.anchor_mini_w = int(cur_frame.shape[0]), int(cur_frame.shape[1])
            self.anchor_mini_x0, self.anchor_mini_y0 = 0, 0
            self.anchor_var_q8 = (
                int(cur_var_q8)
                if cur_var_q8 is not None
                else self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            )
        self.anchor_bg = self.cur_bg_level
        self.anchor_frame = frame_idx
        self.anchor_dx_q8 = 0
        self.anchor_dy_q8 = 0
        self._reset_csbc_scan_state()

    def on_lift_land(self):
        """
        真實產品生命週期介面 — 抬起滑鼠再放下 (Lift-off -> Land):
        先記憶離地前速度供 Landing Acq 試探使用，再重置 ref_frame 與追蹤瞬態，完整保留 B_S 與 bs_valid。
        """
        self.landing.on_lift(self.vx_q8, self.vy_q8)
        self.ref_frame = None
        self.ref_idx = -1
        self.ref_bg_level = 0
        self.last_dx_q8 = 0
        self.last_dy_q8 = 0
        self.vx_q8 = 0
        self.vy_q8 = 0
        self.consec_coast = 0
        self.in_coasting = False
        self.coast_recover_cnt = 0
        self.consec_loss_cnt = 0
        self.bs_overest_cnt = 0
        if self.online_csbc_mode == 'lifecycle_0a' and self.bs_valid:
            self.bs_fast_adapt_rem = 2
        self._reset_csbc_scan_state()

    def on_sleep_wake(self, deep_sleep=False):
        """
        真實產品生命週期介面 — 休眠喚醒 (Light Sleep vs Deep Sleep):
          - deep_sleep=False (Light Sleep): 假設 123B B_S 置於 Retention Reg，保留 B_S 與 bs_valid，喚醒 0 延遲。
          - deep_sleep=True  (Deep Sleep) : 全斷電清空 B_S 與 bs_valid=False，喚醒後重新執行冷啟動。
        """
        self.on_lift_land()
        if deep_sleep and self.static_bias_table_q8 is not None:
            self.static_bias_table_q8.fill(0)
            self.base_bs00_q8 = 0
            self.csbc_bs00_q8 = 1
            self._update_csbc_thresholds(1)
            self.bg_cal_level = 0
            self._frame_ae_scale_q8 = 256
            self.bs_valid = False
            self.csbc_updates = 0
            self.csbc_rejected = 0
            self.tl_csbc_updates = 0
            self.tl_csbc_rejected = 0
            self.csbc_warmup_done_frame = -1
            self.cold_blind_frames = 0
            self._init_calib_ref_var_q8 = 0
            self.bs_fast_adapt_rem = 0
            self.bs_overest_cnt = 0
            if self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a'):
                self.csbc_state = 'INIT_CALIB'
            elif self.online_csbc_mode in ('cold', 'mini_anchor_cold'):
                self.csbc_state = 'COLD_WARMUP'

    def _step_zero_anchor_init_calib(self, cur_frame, frame_idx, cur_raw_var_q8):
        """
        方案 B 階段一 (INIT_CALIB, 0 Anchor SRAM):
        在玻璃模式且 bs_valid == False 時，凍結現有 ref_frame 當暫時錨點並將輸出壓為 (0, 0)。
        當 K > 0 時利用主追蹤空窗採對稱分時掃描 (每幀最多 min(14, max(K, 10)) 點)，徹底消滅 81-lag Burst。
        """
        L = self.csbc_max_lag
        side = 2 * L + 1
        total_lags = side * side
        self.csbc_state = 'INIT_CALIB'
        self.cold_blind_frames += 1

        if (frame_idx - self.ref_idx) < 15:
            return False

        decorr_num = 192
        if self.csbc_scan_lags_per_frame > 0:
            budget = min(14, max(self.csbc_scan_lags_per_frame, 14))
            if not self.csbc_scan_active:
                obs00 = self.eval_cov_fixed_q8(self.ref_frame, cur_frame, 0, 0, apply_csbc=False)
                self._frame_csbc_scan_evals += 1
                min_var = min(self._init_calib_ref_var_q8, int(cur_raw_var_q8))
                if obs00 <= 0 or obs00 >= sym_round_rshift(min_var * decorr_num, 8):
                    return False
                budget = max(1, budget - 1)
            ref_cal = self.bg_cal_level if self.bg_cal_level > 0 else self.ref_bg_level
            done, obs, is_clean_peak_sym = self._advance_sym_csbc_scan(
                self.ref_frame, cur_frame, self.ref_bg_level, self.cur_bg_level, budget, ref_cal_bg=ref_cal
            )
            if not done:
                return False
        else:
            obs00 = self.eval_cov_fixed_q8(self.ref_frame, cur_frame, 0, 0, apply_csbc=False)
            self._frame_csbc_scan_evals += 1
            min_var = min(self._init_calib_ref_var_q8, int(cur_raw_var_q8))
            if obs00 <= 0 or obs00 >= sym_round_rshift(min_var * decorr_num, 8):
                return False
            obs, is_clean_peak_sym = self._compute_sym_csbc_obs(
                self.ref_frame, cur_frame, self.ref_bg_level, self.cur_bg_level, return_quality=True
            )
            self._frame_csbc_scan_evals += total_lags

        if not is_clean_peak_sym:
            return False

        if self.csbc_updates == 0:
            if self.ae_scalar_mode == 'raw_sum' and self.bg_cal_level <= 0 and self.ref_bg_level > 0:
                self.bg_cal_level = self.ref_bg_level
                if self.csbc_scan_lags_per_frame == 0 and self.cur_bg_level > 0:
                    inv_sc_q8 = self._compute_ae_inv_scale_q8(self.ref_bg_level, self.cur_bg_level)
                    if inv_sc_q8 != 256:
                        obs = sym_round_rshift_arr(obs.astype(np.int64) * inv_sc_q8, 8).astype(np.int32)
            self.static_bias_table_q8[:] = obs
            self._check_bs_s24_overflow()
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
            self._update_csbc_thresholds(self.base_bs00_q8)
            self.csbc_updates += 1
        else:
            obs00_sym = int(obs[L, L])
            if 0 < obs00_sym <= ((self.base_bs00_q8 * 3) >> 1):
                self.static_bias_table_q8[:] = self.static_bias_table_q8 + sym_round_rshift_arr(
                    obs - self.static_bias_table_q8, 1
                )
                self._check_bs_s24_overflow()
                self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
                self._update_csbc_thresholds(self.base_bs00_q8)
                self.csbc_updates += 1
            else:
                self.csbc_rejected += 1

        # 刷新凍結的 ref_frame（或歸還給正常追蹤）
        self.ref_frame = cur_frame
        self.ref_idx = frame_idx
        self.ref_bg_level = self.cur_bg_level
        self._init_calib_ref_var_q8 = int(cur_raw_var_q8)
        self.last_dx_q8 = 0
        self.last_dy_q8 = 0
        self.vx_q8 = 0
        self.vy_q8 = 0

        if self.csbc_updates >= self.zero_anchor_init_samples:
            self.bs_valid = True
            self.csbc_state = 'TL_ADAPT'
            if self.csbc_warmup_done_frame < 0:
                self.csbc_warmup_done_frame = frame_idx
            return True
        return False

    def _update_zero_anchor_tl_adapt(self, cur_frame, frame_idx, raw_energy_ok, tl_ref_frame, tl_ref_bg, tl_ref_idx,
                                     max_scan_budget=14):
        """
        方案 B 階段二 (TL_ADAPT, 0 Anchor SRAM):
        嚴格套用兩道防污染閘門:
          1. 僅限純低能量 TL 幀觸發 (not raw_energy_ok，嚴禁 sharp_rej 觸發幀)
          2. 非靜止保護 (|vx_q8| + |vy_q8| > 0) 且確保跨幀 (tl_ref_idx != frame_idx)
        支援跨多次 TL 區段的 41 格中心對稱成對分時掃描 (123 B)，離開 TL 時保留進度。
        """
        if (not self.bs_valid) or self.static_bias_table_q8 is None or tl_ref_frame is None:
            return
        if tl_ref_idx == frame_idx:
            return
        if raw_energy_ok or (abs(self.vx_q8) + abs(self.vy_q8) == 0):
            return

        L = self.csbc_max_lag
        side = 2 * L + 1
        total_lags = side * side
        self.csbc_state = 'TL_ADAPT'

        if self.csbc_scan_lags_per_frame > 0:
            budget = min(self.csbc_scan_lags_per_frame, max(0, int(max_scan_budget)))
            done, obs, is_clean_peak_sym = self._advance_sym_csbc_scan(
                tl_ref_frame, cur_frame, tl_ref_bg, self.cur_bg_level, budget
            )
            if not done:
                return
        else:
            obs, is_clean_peak_sym = self._compute_sym_csbc_obs(
                tl_ref_frame, cur_frame, tl_ref_bg, self.cur_bg_level, return_quality=True
            )
            self._frame_csbc_scan_evals += total_lags

        obs00 = int(obs[L, L])
        b00 = max(1, int(self.static_bias_table_q8[L, L]))
        fast_mode = (self.online_csbc_mode == 'lifecycle_0a' and self.bs_fast_adapt_rem > 0)
        lo_ok = (obs00 >= (b00 >> 2)) if fast_mode else (obs00 >= (b00 >> 1))
        hi_ok = (obs00 <= ((b00 * 5) >> 1)) if fast_mode else (obs00 <= ((b00 * 3) >> 1))
        if (not is_clean_peak_sym) or (not lo_ok) or (not hi_ok):
            self.csbc_rejected += 1
            self.tl_csbc_rejected += 1
        else:
            lim = max(512, b00) if fast_mode else max(256, b00 >> 3)
            sh = 1 if fast_mode else self.csbc_adapt_shift
            diff = np.clip(obs - self.static_bias_table_q8, -lim, lim)
            self.static_bias_table_q8[:] = self.static_bias_table_q8 + sym_round_rshift_arr(diff, sh)
            self._check_bs_s24_overflow()
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
            if self.ae_scalar_mode == 'none':
                self._update_csbc_thresholds(self.base_bs00_q8)
            self.csbc_updates += 1
            self.tl_csbc_updates += 1
            if fast_mode:
                self.bs_fast_adapt_rem = max(0, self.bs_fast_adapt_rem - 1)

    def _update_online_csbc_fsm(self, cur_frame, frame_idx, fdx_q8, fdy_q8, is_coasting,
                                raw_energy_ok=True, tl_ref_frame=None, tl_ref_bg=0, tl_ref_idx=-1,
                                cur_raw_var_q8=0, max_scan_budget=14):
        """
        線上因果 CSBC 自校準狀態機 (0 通用除法器, 41 格對稱成對掃描 123 B, 全生命週期算力 <= 14 次/幀)
        回傳 True 表示 COLD_WARMUP 首筆初始化重置了參考幀。
        """
        if self.online_csbc_mode == 'off' or self.static_bias_table_q8 is None:
            return False
        if self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a'):
            self._update_zero_anchor_tl_adapt(
                cur_frame, frame_idx, raw_energy_ok, tl_ref_frame, tl_ref_bg, tl_ref_idx,
                max_scan_budget=max_scan_budget
            )
            return False

        is_mini = (self.online_csbc_mode == 'mini_anchor_cold')
        if is_mini:
            fh_c, fw_c = cur_frame.shape
            mw_c, mh_c = (fw_c + 1) >> 1, (fh_c + 1) >> 1
            x0_c, y0_c = (fw_c - mw_c) >> 1, (fh_c - mh_c) >> 1
            eff_cur_var_q8 = self.eval_cov_mini_anchor_q8(
                cur_frame[y0_c:y0_c + mh_c, x0_c:x0_c + mw_c], x0_c, y0_c, cur_frame, 0, 0
            )
        else:
            eff_cur_var_q8 = int(cur_raw_var_q8)
        decorr_num = 192
        L = self.csbc_max_lag
        side = 2 * L + 1
        total_lags = side * side

        if self.online_csbc_mode in ('cold', 'mini_anchor_cold') and self.csbc_updates < self.csbc_warmup_min:
            self.csbc_state = 'COLD_WARMUP'
            if self.csbc_updates == 0:
                if (frame_idx - self.anchor_frame) < 15:
                    return False

                if self.csbc_scan_lags_per_frame > 0:
                    budget = min(14, max(self.csbc_scan_lags_per_frame, int(max_scan_budget)))
                    if not self.csbc_scan_active:
                        if budget <= 0:
                            return False
                        obs00 = (
                            self.eval_cov_mini_anchor_q8(self.anchor_feat, self.anchor_mini_x0, self.anchor_mini_y0, cur_frame, 0, 0)
                            if is_mini
                            else self.eval_cov_fixed_q8(self.anchor_feat, cur_frame, 0, 0, apply_csbc=False)
                        )
                        self._frame_csbc_scan_evals += 1
                        min_var = min(self.anchor_var_q8, int(eff_cur_var_q8))
                        if obs00 <= 0 or obs00 >= sym_round_rshift(min_var * decorr_num, 8):
                            return False
                        budget -= 1
                    ref_cal = self.bg_cal_level if self.bg_cal_level > 0 else self.anchor_bg
                    done, obs, is_clean_peak_sym = self._advance_sym_csbc_scan(
                        self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, budget,
                        ref_cal_bg=ref_cal, use_mini_anchor=is_mini
                    )
                    if not done:
                        return False
                else:
                    obs00 = (
                        self.eval_cov_mini_anchor_q8(self.anchor_feat, self.anchor_mini_x0, self.anchor_mini_y0, cur_frame, 0, 0)
                        if is_mini
                        else self.eval_cov_fixed_q8(self.anchor_feat, cur_frame, 0, 0, apply_csbc=False)
                    )
                    self._frame_csbc_scan_evals += 1
                    min_var = min(self.anchor_var_q8, int(eff_cur_var_q8))
                    if obs00 <= 0 or obs00 >= sym_round_rshift(min_var * decorr_num, 8):
                        return False
                    obs, is_clean_peak_sym = self._compute_sym_csbc_obs(
                        self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level,
                        return_quality=True, use_mini_anchor=is_mini
                    )
                    self._frame_csbc_scan_evals += total_lags

                if not is_clean_peak_sym:
                    return False

                if self.ae_scalar_mode == 'raw_sum' and self.bg_cal_level <= 0 and self.anchor_bg > 0:
                    self.bg_cal_level = self.anchor_bg
                    if self.csbc_scan_lags_per_frame == 0 and self.cur_bg_level > 0:
                        inv_sc_q8 = self._compute_ae_inv_scale_q8(self.anchor_bg, self.cur_bg_level)
                        if inv_sc_q8 != 256:
                            obs = sym_round_rshift_arr(obs.astype(np.int64) * inv_sc_q8, 8).astype(np.int32)

                self.static_bias_table_q8[:] = obs
                self._check_bs_s24_overflow()
                self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
                self._update_csbc_thresholds(self.base_bs00_q8)
                self.ref_frame = cur_frame
                self.ref_idx = frame_idx
                self.ref_bg_level = self.cur_bg_level
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.csbc_updates += 1
                self._refresh_csbc_anchor(cur_frame, frame_idx, cur_var_q8=eff_cur_var_q8)
                return True

            # 1 <= csbc_updates < csbc_warmup_min: 累積空間位移 >= 16.0 px + 41 格對稱成對分時掃描 (K>0) 或 Burst (K=0)
            if is_coasting:
                return False
            if self.csbc_scan_lags_per_frame > 0:
                if not self.csbc_scan_active:
                    self.anchor_dx_q8 += fdx_q8
                    self.anchor_dy_q8 += fdy_q8
                    dist2_anchor = self.anchor_dx_q8 * self.anchor_dx_q8 + self.anchor_dy_q8 * self.anchor_dy_q8
                    warmup_d2_q16 = int((16 * 256) ** 2)
                    if dist2_anchor < warmup_d2_q16:
                        return False
                budget = min(self.csbc_scan_lags_per_frame, max(0, int(max_scan_budget)))
                done, obs, is_clean_peak_sym = self._advance_sym_csbc_scan(
                    self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, budget,
                    use_mini_anchor=is_mini
                )
                if not done:
                    return False
            else:
                self.anchor_dx_q8 += fdx_q8
                self.anchor_dy_q8 += fdy_q8
                dist2_anchor = self.anchor_dx_q8 * self.anchor_dx_q8 + self.anchor_dy_q8 * self.anchor_dy_q8
                warmup_d2_q16 = int((16 * 256) ** 2)
                if dist2_anchor < warmup_d2_q16:
                    return False
                obs, is_clean_peak_sym = self._compute_sym_csbc_obs(
                    self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level,
                    return_quality=True, use_mini_anchor=is_mini
                )
                self._frame_csbc_scan_evals += total_lags

            obs00_sym = int(obs[L, L])
            if is_clean_peak_sym and 0 < obs00_sym <= ((self.base_bs00_q8 * 3) >> 1):
                sh = 1 if self.csbc_updates == 1 else (2 if self.csbc_updates < 4 else 3)
                self.static_bias_table_q8[:] = self.static_bias_table_q8 + sym_round_rshift_arr(obs - self.static_bias_table_q8, sh)
                self._check_bs_s24_overflow()
                self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
                self._update_csbc_thresholds(self.base_bs00_q8)
                self.csbc_updates += 1
            else:
                self.csbc_rejected += 1

            self._refresh_csbc_anchor(cur_frame, frame_idx, cur_var_q8=eff_cur_var_q8)
            if self.csbc_updates >= self.csbc_warmup_min:
                self.csbc_state = 'ADAPT'
                if self.csbc_warmup_done_frame < 0:
                    self.csbc_warmup_done_frame = frame_idx
            return False

        # ADAPT / FROZEN 穩態自適應分支
        if is_coasting:
            self.csbc_state = 'FROZEN'
            return False

        if self.csbc_scan_lags_per_frame > 0:
            # 41 格中心對稱成對分時掃描 (123 B SRAM)
            if not self.csbc_scan_active:
                self.anchor_dx_q8 += fdx_q8
                self.anchor_dy_q8 += fdy_q8
                dist2_anchor = self.anchor_dx_q8 * self.anchor_dx_q8 + self.anchor_dy_q8 * self.anchor_dy_q8
                if dist2_anchor < self.csbc_decorr_d2_q16:
                    self.csbc_state = 'FROZEN'
                    return False

            self.csbc_state = 'ADAPT'
            budget = min(self.csbc_scan_lags_per_frame, max(0, int(max_scan_budget)))
            done, obs, is_clean_peak_sym = self._advance_sym_csbc_scan(
                self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, budget,
                use_mini_anchor=is_mini
            )
            if not done:
                return False
        else:
            # Burst 原做法 (K=0)：達去相關距離當幀一次算完 81 個 lag
            self.anchor_dx_q8 += fdx_q8
            self.anchor_dy_q8 += fdy_q8
            dist2_anchor = self.anchor_dx_q8 * self.anchor_dx_q8 + self.anchor_dy_q8 * self.anchor_dy_q8
            if dist2_anchor < self.csbc_decorr_d2_q16:
                self.csbc_state = 'FROZEN'
                return False

            self.csbc_state = 'ADAPT'
            obs, is_clean_peak_sym = self._compute_sym_csbc_obs(
                self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level,
                return_quality=True, use_mini_anchor=is_mini
            )
            self._frame_csbc_scan_evals += total_lags

        obs00 = int(obs[L, L])
        b00 = max(1, int(self.static_bias_table_q8[L, L]))
        if (not is_clean_peak_sym) or obs00 < (b00 >> 1) or obs00 > ((b00 * 3) >> 1):
            self.csbc_rejected += 1
        else:
            lim = max(256, b00 >> 3)
            diff = np.clip(obs - self.static_bias_table_q8, -lim, lim)
            self.static_bias_table_q8[:] = self.static_bias_table_q8 + sym_round_rshift_arr(diff, self.csbc_adapt_shift)
            self._check_bs_s24_overflow()
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
            if self.ae_scalar_mode == 'none':
                self._update_csbc_thresholds(self.base_bs00_q8)
            self.csbc_updates += 1

        # 無論通過或拒收皆刷新錨點並清空分時緩衝區，防止永久鎖死在髒錨點
        self._refresh_csbc_anchor(cur_frame, frame_idx, cur_var_q8=eff_cur_var_q8)
        return False

    def _update_auto_surface_fsm(self, raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
        """
        Stage D 多材質共存自動切換 FSM (Schmitt Trigger 遲滯雙門檻 + surface_debounce 幀防抖)
        回傳 True 表示本幀觸發材質切換並重建參考幀 (保持 global_x_q8/global_y_q8 連續)。
        """
        if self.surface_mode != 'auto':
            return False

        if self.active_surface == 'glass':
            if self.feat_bits == 8:
                act_th = 16
                var_th = self.desk_enter_var_q8
                quad_th = self.desk_enter_min_quad_act
            else:
                # 低位寬 (如 4b>>base_sh8) 因飽和裁切至 ±lim 會壓縮高紋理變異數，變異數門檻多右移 1 bit，四象限活躍門檻維持原值防髒玻璃誤觸發
                base_sh8_map = {
                    'bandpass3x7': 5,
                    'bandpass3x7_r0': 4,
                    'box2_lap4': 1,
                    'box2_lap8': 2,
                    'dog5x5_zn': 2,
                    'wide_dog5x5': 3,
                    'box2_saddle3': 1,
                    'optnavi_ctrl': 2,
                }
                base_sh8 = base_sh8_map.get(str(self.bandpass_type).lower(), 5)
                delta_sh = max(0, int(self.feat_shift) - base_sh8)
                act_th = max(1, 16 >> delta_sh)
                var_th = max(256, self.desk_enter_var_q8 >> (2 * delta_sh + 1))
                quad_th = self.desk_enter_min_quad_act
            ab = (np.abs(cur_frame) >= act_th)
            fh, fw = ab.shape
            min_q = min(
                int(np.sum(ab[:fh // 2, :fw // 2])),
                int(np.sum(ab[:fh // 2, fw // 2:])),
                int(np.sum(ab[fh // 2:, :fw // 2])),
                int(np.sum(ab[fh // 2:, fw // 2:])),
            )
            want_desk = (cur_raw_var_q8 > var_th) and (min_q >= quad_th)
            if want_desk:
                self.surface_debounce_cnt += 1
            else:
                self.surface_debounce_cnt = 0
            if self.surface_debounce_cnt >= self.surface_debounce:
                self._apply_surface_profile('desk')
                self.ref_frame = self.preprocess_frame_int(raw_frame)
                self.ref_idx = frame_idx
                self.ref_bg_level = self.cur_bg_level
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.consec_coast = 0
                self.surface_debounce_cnt = 0
                self.surface_switches += 1
                self.stats['keyframe_updates'] += 1
                return True
        else:
            cor_e = int(np.sum(cur_frame * cur_frame))
            want_glass = (cor_e < self.glass_enter_core_e)
            if want_glass:
                self.surface_debounce_cnt += 1
            else:
                self.surface_debounce_cnt = 0
            if self.surface_debounce_cnt >= self.surface_debounce:
                self._apply_surface_profile('glass')
                new_ref = self.preprocess_frame_int(raw_frame)
                self.ref_frame = new_ref
                self.ref_idx = frame_idx
                self.ref_bg_level = self.cur_bg_level
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.consec_coast = 0
                self.surface_debounce_cnt = 0
                self.surface_switches += 1
                self.stats['keyframe_updates'] += 1
                if self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a'):
                    if not self.bs_valid:
                        self._init_calib_ref_var_q8 = self.eval_cov_fixed_q8(new_ref, new_ref, 0, 0, apply_csbc=False)
                        self.csbc_state = 'INIT_CALIB'
                    else:
                        self.csbc_state = 'TL_ADAPT'
                elif self.online_csbc_mode != 'off':
                    self._refresh_csbc_anchor(new_ref, frame_idx)
                return True
        return False

    def _maybe_hill_climb_patch(self, cur_frame, patch, dx_int, dy_int, apply_csbc):
        """
        Recenter 後之 1-Step Integer Hill-Climb (選配開關 recenter_hill_climb):
          - 僅在 patch 外圍 8 格最大值「嚴格大於」中心 patch[1,1] 時觸發 (防止 45° 山脊滑動)
          - CSBC 啟用時加上邊界防呆: 新中心須滿足 |new_dx|, |new_dy| <= csbc_max_lag - 1，避免跨出 B_S 靜態偏置表
          - 複用舊 patch 重疊格，僅補算新方向缺漏 3~5 點並計入 _frame_recenter_evals
        """
        if not self.recenter_hill_climb:
            return patch, dx_int, dy_int
        best_val = int(patch[1, 1])
        best_dr, best_dc = 0, 0
        for r2 in range(3):
            for c2 in range(3):
                if r2 == 1 and c2 == 1:
                    continue
                v = int(patch[r2, c2])
                if v > best_val:
                    best_val = v
                    best_dr = r2 - 1
                    best_dc = c2 - 1
        if best_dr == 0 and best_dc == 0:
            return patch, dx_int, dy_int
        new_dx = dx_int + best_dc
        new_dy = dy_int + best_dr
        if apply_csbc and self.static_bias_table_q8 is not None:
            lim_lag = self.csbc_max_lag - 1
            if abs(new_dx) > lim_lag or abs(new_dy) > lim_lag:
                return patch, dx_int, dy_int
        new_patch = np.zeros((3, 3), dtype=np.int64)
        for dy2 in range(-1, 2):
            for dx2 in range(-1, 2):
                old_r = 1 + best_dr + dy2
                old_c = 1 + best_dc + dx2
                if 0 <= old_r <= 2 and 0 <= old_c <= 2:
                    new_patch[dy2 + 1, dx2 + 1] = patch[old_r, old_c]
                else:
                    new_patch[dy2 + 1, dx2 + 1] = self.eval_cov_fixed_q8(
                        self.ref_frame, cur_frame, new_dx + dx2, new_dy + dy2, apply_csbc=apply_csbc
                    )
                    self._frame_recenter_evals += 1
        self.stats['hill_climb_frames'] += 1
        return new_patch, new_dx, new_dy

    def _zero_step_dict(self, frame_idx, kf_updated=False):
        inv256 = 1.0 / 256.0
        return {
            'frame': frame_idx,
            'est_x': self.out_global_x_q8 * inv256,
            'est_y': self.out_global_y_q8 * inv256,
            'est_dx': 0.0,
            'est_dy': 0.0,
            'pred_x': self.global_x_q8 * inv256,
            'pred_y': self.global_y_q8 * inv256,
            'score': 0,
            'squal': 0.0,
            'ref_idx': self.ref_idx,
            'int_peak': None,
            'kf_updated': bool(kf_updated),
        }

    def _trigger_loss_reacq(self, raw_frame, cur_frame, frame_idx):
        self.consec_loss_cnt = 0
        self.loss_reacq_count += 1
        self.landing.on_lift(self.vx_q8, self.vy_q8)
        self.ref_frame = cur_frame
        self.ref_idx = frame_idx
        self.ref_bg_level = self.cur_bg_level
        self.last_dx_q8 = 0
        self.last_dy_q8 = 0
        self.vx_q8 = 0
        self.vy_q8 = 0
        self.in_coasting = False
        self.consec_coast = 0
        self.coast_recover_cnt = 0
        self.landing.state = 'ACQUIRING'
        self.landing.total_triggers += 1
        if self.landing.mode in ('pyramid', 'proj1d'):
            self.landing.save_raw(raw_frame)
        return self._zero_step_dict(frame_idx, kf_updated=True)

    def step(self, raw_frame, frame_idx):
        """單幀 Bit-True 純定點數追蹤主迴圈 (內部無任何浮點運算)"""
        self.stats['frames'] += 1
        self._frame_csbc_scan_evals = 0
        self._frame_recenter_evals = 0
        self._frame_ae_scale_q8 = 256
        if self.surface_mode == 'auto':
            if self.active_surface == 'glass':
                self.glass_frames += 1
            else:
                self.desk_frames += 1
        if not self._bw_initialized:
            self._init_bitwidth_specs(raw_frame=raw_frame)
        if self.raw_shrink_bit > 0:
            raw_frame = np.asarray(raw_frame, dtype=np.int32) >> self.raw_shrink_bit
        ae_sum_frame = int(np.sum(raw_frame, dtype=np.int32))  # U(P_in+ceil(log2(W*H))) | exact AE_SUM (1x/frame)
        bg_shr4_frame = max(1, ae_sum_frame >> 4)              # U(P_in+ceil(log2(W*H))-4) | TRUNC >>4 (1x/frame)
        self._bw_record('ae_sum', ae_sum_frame)
        self._bw_record('bg_sum_shr4', bg_shr4_frame)
        if self.ae_scalar_mode == 'raw_sum' or self.online_csbc_mode != 'off':
            self.cur_bg_level = bg_shr4_frame
        sat_before = self.fp_stats['sat_pixels']
        cur_frame = self.preprocess_frame_int(raw_frame)
        frame_sat_cnt = self.fp_stats['sat_pixels'] - sat_before
        if self.fpn_extra_mode in ('spatial_dz1', 'spatial_dz2'):
            dz = 1 if self.fpn_extra_mode == 'spatial_dz1' else 2
            cur_frame = np.where(np.abs(cur_frame) <= dz, 0, cur_frame).astype(np.int32)
        elif self.fpn_extra_mode == 'online_feat_iir':
            lim_fx = (1 << (self.feat_bits - 1)) - 1
            if self._feat_fpn_q4 is None:
                self._feat_fpn_q4 = np.zeros_like(cur_frame, dtype=np.int32)
            fpn_int = sym_round_rshift_arr(self._feat_fpn_q4, 4)
            cur_clean = np.clip(cur_frame - fpn_int, -lim_fx, lim_fx).astype(np.int32)
            if (abs(self.vx_q8) + abs(self.vy_q8)) >= 32:
                self._feat_fpn_q4 = self._feat_fpn_q4 + sym_round_rshift_arr((cur_frame << 4) - self._feat_fpn_q4, 4)
            cur_frame = cur_clean

        if self._auto_stripe_just_switched and self.ref_frame is not None:
            self.ref_frame = cur_frame
            self.ref_idx = frame_idx
            self.ref_bg_level = self.cur_bg_level
            self.last_dx_q8 = 0
            self.last_dy_q8 = 0
            self._auto_stripe_just_switched = False
            return self._zero_step_dict(frame_idx, kf_updated=True)

        if self.ref_frame is None:
            self.ref_frame = cur_frame
            self.ref_idx = frame_idx
            self.ref_bg_level = self.cur_bg_level
            if self.landing.mode != 'off' and self.landing.state == 'ARMED':
                self.landing.state = 'ACQUIRING'
                self.landing.total_triggers += 1
                if self.landing.mode in ('pyramid', 'proj1d'):
                    self.landing.save_raw(raw_frame)
            if (
                self.static_bias_table_q8 is not None
                and self.online_csbc_mode not in ('cold', 'mini_anchor_cold', 'zero_anchor_cold', 'lifecycle_0a')
                and self.bg_cal_level <= 0
                and self.cur_bg_level > 0
            ):
                self.bg_cal_level = self.cur_bg_level
            if self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a'):
                if not self.bs_valid:
                    self._init_calib_ref_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            elif self.online_csbc_mode != 'off':
                self._refresh_csbc_anchor(cur_frame, frame_idx)
            return self._zero_step_dict(frame_idx, kf_updated=False)

        # 高速落地速度捕獲 (Skating Guard: Plan 1/2/3，與 c_core/src/tog_tracker.c 100% Bit-True)
        if self.landing.mode != 'off' and self.landing.state == 'ACQUIRING':
            has_bs = self.static_bias_table_q8 is not None
            locked, locked_vx_q8, locked_vy_q8, timed_out = self.landing.step(
                raw_frame, self.ref_frame, cur_frame,
                has_bs, self.csbc_max_lag, self.eval_cov_fixed_q8
            )
            self.ref_frame = cur_frame
            self.ref_idx = frame_idx
            self.ref_bg_level = self.cur_bg_level
            self.last_dx_q8 = 0
            self.last_dy_q8 = 0
            if self.landing.mode in ('pyramid', 'proj1d') and (not locked) and (not timed_out):
                self.landing.save_raw(raw_frame)
            if locked:
                self.vx_q8 = locked_vx_q8
                self.vy_q8 = locked_vy_q8
            elif timed_out:
                self.vx_q8 = 0
                self.vy_q8 = 0
            return self._zero_step_dict(frame_idx, kf_updated=True)

        # 方案 B (zero_anchor_cold / lifecycle_0a) 階段一：在玻璃模式且 bs_valid == False 時借用 ref_frame 建初始表
        if (
            self.online_csbc_mode in ('zero_anchor_cold', 'lifecycle_0a')
            and self.static_bias_table_q8 is not None
            and (not self.bs_valid)
        ):
            cur_raw_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            # 先檢核 Stage D 表面切換：若放在滑鼠墊上開機，立即切入 desk 模式 0 延遲追蹤
            if not self._update_auto_surface_fsm(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
                kf_upd = self._step_zero_anchor_init_calib(cur_frame, frame_idx, cur_raw_var_q8)
                if self._frame_csbc_scan_evals > self.max_corr_evals_per_frame:
                    self.max_corr_evals_per_frame = self._frame_csbc_scan_evals
                inv256 = 1.0 / 256.0
                return {
                    'frame': frame_idx,
                    'est_x': self.out_global_x_q8 * inv256,
                    'est_y': self.out_global_y_q8 * inv256,
                    'est_dx': 0.0,
                    'est_dy': 0.0,
                    'pred_x': self.global_x_q8 * inv256,
                    'pred_y': self.global_y_q8 * inv256,
                    'score': 0,
                    'squal': 0.0,
                    'ref_idx': self.ref_idx,
                    'int_peak': None,
                    'kf_updated': kf_upd,
                }
            else:
                # 剛切至 desk 模式：立即以 desk ref_frame 回傳本幀 (下一幀即正常追蹤)
                inv256 = 1.0 / 256.0
                return {
                    'frame': frame_idx,
                    'est_x': self.out_global_x_q8 * inv256,
                    'est_y': self.out_global_y_q8 * inv256,
                    'est_dx': 0.0,
                    'est_dy': 0.0,
                    'pred_x': self.global_x_q8 * inv256,
                    'pred_y': self.global_y_q8 * inv256,
                    'score': 0,
                    'squal': 0.0,
                    'ref_idx': self.ref_idx,
                    'int_peak': None,
                    'kf_updated': True,
                }

        # 方案 A (cold / mini_anchor_cold) 第 1 筆暖機空窗 (B_S == 0 且 K > 0)：跳過無效的 B_S=0 主搜尋，將完整 14 點/幀預算給第 1 筆分時掃描 (6 幀完成)
        if (
            self.online_csbc_mode in ('cold', 'mini_anchor_cold')
            and self.static_bias_table_q8 is not None
            and self.csbc_updates == 0
            and self.csbc_scan_lags_per_frame > 0
        ):
            cur_raw_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            kf_upd = False
            if not self._update_auto_surface_fsm(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
                kf_upd = self._update_online_csbc_fsm(
                    cur_frame, frame_idx, 0, 0, False,
                    cur_raw_var_q8=cur_raw_var_q8, max_scan_budget=14
                )
            else:
                kf_upd = True
            if self._frame_csbc_scan_evals > self.max_corr_evals_per_frame:
                self.max_corr_evals_per_frame = self._frame_csbc_scan_evals
            inv256 = 1.0 / 256.0
            return {
                'frame': frame_idx,
                'est_x': self.out_global_x_q8 * inv256,
                'est_y': self.out_global_y_q8 * inv256,
                'est_dx': 0.0,
                'est_dy': 0.0,
                'pred_x': self.global_x_q8 * inv256,
                'pred_y': self.global_y_q8 * inv256,
                'score': 0,
                'squal': 0.0,
                'ref_idx': self.ref_idx,
                'int_peak': None,
                'kf_updated': kf_upd,
            }

        # AE 純量連動：每幀僅算 1 次 (0 通用除法，複用 frac_div_sat1_round)，不再塞進 eval_cov_fixed_q8 迴圈
        if self.ae_scalar_mode == 'raw_sum' and self.bg_cal_level > 0 and self.base_bs00_q8 > 0 and self.cur_bg_level > 0:
            rc = ratio_q8_clamp_2x(self.cur_bg_level, self.bg_cal_level)
            sc_self_q8 = max(64, min(1024, sym_round_rshift(rc * rc, 8)))
            self._update_csbc_thresholds(sym_round_rshift(self.base_bs00_q8 * sc_self_q8, 8))
            if self.ref_bg_level > 0:
                rr = ratio_q8_clamp_2x(self.ref_bg_level, self.bg_cal_level)
                ae_scale_q8 = max(64, min(1024, sym_round_rshift(rr * rc, 8)))
                self._frame_ae_scale_q8 = ae_scale_q8
                if not self._ae_scale_initialized:
                    self.ae_scale_min_q8 = ae_scale_q8
                    self.ae_scale_max_q8 = ae_scale_q8
                    self._ae_scale_initialized = True
                else:
                    if ae_scale_q8 < self.ae_scale_min_q8:
                        self.ae_scale_min_q8 = ae_scale_q8
                    if ae_scale_q8 > self.ae_scale_max_q8:
                        self.ae_scale_max_q8 = ae_scale_q8

        # 預測搜尋中心 (Q.8 -> 整數像素)
        pred_x_q8 = self.last_dx_q8 + self.vx_q8
        pred_y_q8 = self.last_dy_q8 + self.vy_q8
        px = sym_round_rshift(pred_x_q8, 8)
        py = sym_round_rshift(pred_y_q8, 8)

        r = self.r
        side = 2 * r + 1
        surface = np.zeros((side, side), dtype=np.int64)
        best_score = -(1 << 40)
        u_idx = r
        v_idx = r
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                sc = self.eval_cov_fixed_q8(self.ref_frame, cur_frame, px + dx, py + dy, apply_csbc=True)
                surface[dy + r, dx + r] = sc
                if sc > best_score:
                    best_score = sc
                    u_idx = dx + r
                    v_idx = dy + r

        int_peak = None
        kf_updated = False
        is_coasting = False

        cur_raw_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
        if self.static_bias_table_q8 is not None:
            cur_var_q8 = cur_raw_var_q8 - self.csbc_bs00_q8
            squal_int = max(0, (cur_var_q8 * 25) >> 8)

            raw_energy_ok = (best_score >= self.th_coast_sc_q8) and (cur_var_q8 >= self.th_coast_var_q8)
            if self.landing.mode != 'off':
                glass_fast_lost = (
                    (not raw_energy_ok)
                    and (cur_var_q8 >= (self.th_kf_var_q8 << 1))
                    and ((abs(self.vx_q8) > 512) or (abs(self.vy_q8) > 512))
                )
                if glass_fast_lost:
                    self.consec_loss_cnt += 1
                    if self.consec_loss_cnt >= 2:
                        return self._trigger_loss_reacq(raw_frame, cur_frame, frame_idx)
                elif raw_energy_ok:
                    self.consec_loss_cnt = 0
            if self.coast_sharp_thd_q8 > 0:
                b_sc = int(best_score)
                if b_sc <= 0:
                    sharp_ok = False
                else:
                    if r == 1:
                        sum9 = int(np.sum(surface))
                    else:
                        u0 = max(1, min(2 * r - 1, u_idx))
                        v0 = max(1, min(2 * r - 1, v_idx))
                        sum9 = int(np.sum(surface[v0 - 1:v0 + 2, u0 - 1:u0 + 2]))
                    sharp_margin = 9 * b_sc - sum9                         # S(P+4) (Q.8) | 0-mul sharpness margin (chk S32)
                    sharp_req = (b_sc * self.coast_sharp_thd_q8) >> 5      # S(P+3) (Q.8) | TRUNC >>5 (chk S32)
                    self._bw_record('sharp_margin', max(abs(sharp_margin), abs(sharp_req)))
                    s32_hi = (1 << 31) - 1
                    s32_lo = -(1 << 31)
                    if sharp_margin > s32_hi or sharp_margin < s32_lo or sharp_req > s32_hi or sharp_req < s32_lo:
                        self.fp_stats['overflow_count'] += 1
                    sharp_ok = (sharp_margin >= sharp_req)
            else:
                sharp_ok = True

            if (not raw_energy_ok) or (not sharp_ok):
                if raw_energy_ok and (not sharp_ok):
                    self.stats['coast_sharp_rejects'] += 1
                is_coasting = True
                self.in_coasting = True
                self.coast_recover_cnt = 0
            elif self.in_coasting and self.coast_exit_cnt > 1:
                self.coast_recover_cnt += 1
                if self.coast_recover_cnt < self.coast_exit_cnt:
                    is_coasting = True
                    self.stats['coast_exit_holds'] += 1
                else:
                    is_coasting = False
                    self.in_coasting = False
                    self.coast_recover_cnt = 0
            else:
                is_coasting = False
                self.in_coasting = False
                self.coast_recover_cnt = 0

            if is_coasting:
                if self.max_coast_frames > 0 and self.consec_coast >= self.max_coast_frames:
                    self.vx_q8 = 0
                    self.vy_q8 = 0
                    fdx_q8 = 0
                    fdy_q8 = 0
                    dx_q8 = self.last_dx_q8
                    dy_q8 = self.last_dy_q8
                    self._update_velocity_fixed(0, 0, is_coasting=True)
                else:
                    fdx_q8 = self.vx_q8
                    fdy_q8 = self.vy_q8
                    dx_q8 = self.last_dx_q8 + fdx_q8
                    dy_q8 = self.last_dy_q8 + fdy_q8
                    self._update_velocity_fixed(fdx_q8, fdy_q8, is_coasting=True)
            else:
                if u_idx == r and v_idx == r:
                    self.stats['center_hit_frames'] += 1
                elif u_idx == 0 or u_idx == 2 * r or v_idx == 0 or v_idx == 2 * r:
                    self.stats['border_hit_frames'] += 1

                dx_int = px + (u_idx - r)
                dy_int = py + (v_idx - r)
                int_peak = (int(dx_int), int(dy_int))

                if 0 < u_idx < 2 * r and 0 < v_idx < 2 * r:
                    patch = surface[v_idx - 1:v_idx + 2, u_idx - 1:u_idx + 2]
                else:
                    self.stats['recenter_frames'] += 1
                    patch = np.zeros((3, 3), dtype=np.int64)
                    for dy2 in range(-1, 2):
                        for dx2 in range(-1, 2):
                            sv = v_idx + dy2
                            su = u_idx + dx2
                            if 0 <= sv <= 2 * r and 0 <= su <= 2 * r:
                                patch[dy2 + 1, dx2 + 1] = surface[sv, su]
                            else:
                                patch[dy2 + 1, dx2 + 1] = self.eval_cov_fixed_q8(
                                    self.ref_frame, cur_frame, dx_int + dx2, dy_int + dy2, apply_csbc=True
                                )
                                self._frame_recenter_evals += 1
                    patch, dx_int, dy_int = self._maybe_hill_climb_patch(cur_frame, patch, dx_int, dy_int, apply_csbc=True)
                    int_peak = (int(dx_int), int(dy_int))
                sx_q5, sy_q5 = self._compute_subpixel(patch)
                q_shift = 8 - self.subpel_bit  # 5->3
                dx_q8 = ((dx_int << self.subpel_bit) + sx_q5) << q_shift
                dy_q8 = ((dy_int << self.subpel_bit) + sy_q5) << q_shift
                fdx_q8 = dx_q8 - self.last_dx_q8
                fdy_q8 = dy_q8 - self.last_dy_q8
                self._update_velocity_fixed(fdx_q8, fdy_q8, is_coasting=False)

            self.global_x_q8 += fdx_q8
            self.global_y_q8 += fdy_q8
            self.last_dx_q8 = dx_q8
            self.last_dy_q8 = dy_q8

            tl_ref_frame = self.ref_frame
            tl_ref_bg = self.ref_bg_level
            tl_ref_idx = self.ref_idx

            dist2_q16 = self.last_dx_q8 * self.last_dx_q8 + self.last_dy_q8 * self.last_dy_q8  # U24 (0s+8i+16f) | 0-sqrt dist^2
            self._bw_record('vel_q8', max(abs(self.last_dx_q8), abs(self.last_dy_q8)))
            self._bw_record('dist2_q16', dist2_q16)
            if (dist2_q16 >= self.kf_d2_q16 and cur_var_q8 >= self.th_kf_var_q8) or (dist2_q16 >= self.max_d2_q16):
                self.ref_frame = cur_frame
                self.ref_idx = frame_idx
                self.ref_bg_level = self.cur_bg_level
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.stats['keyframe_updates'] += 1
                kf_updated = True

            # lifecycle_0a 高估自癒 (B_S(0,0) 若連續 16 幀高於原始總變異數 >1.33x，自動按 0.75x 衰減並觸發 2 次快速重適應)
            if self.online_csbc_mode == 'lifecycle_0a' and self.bs_valid:
                if cur_raw_var_q8 > 0 and cur_raw_var_q8 < ((self.csbc_bs00_q8 * 3) >> 2):
                    self.bs_overest_cnt += 1
                    if self.bs_overest_cnt >= 16:
                        self.static_bias_table_q8[:] = sym_round_rshift_arr(
                            self.static_bias_table_q8.astype(np.int64) * 3, 2
                        ).astype(np.int32)
                        self._check_bs_s24_overflow()
                        self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[self.csbc_max_lag, self.csbc_max_lag]))
                        self._update_csbc_thresholds(self.base_bs00_q8)
                        self.bs_overest_cnt = 0
                        self.bs_fast_adapt_rem = 2
                else:
                    self.bs_overest_cnt = 0

            # Stage D 多材質切換檢核; 若未切換再執行 Stage C 線上 CSBC 更新 (含單幀總運算 <= 14 Backpressure)
            rem_scan_budget = max(0, 14 - (side * side + self._frame_recenter_evals))
            if self._update_auto_surface_fsm(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
                kf_updated = True
            elif self._update_online_csbc_fsm(
                cur_frame, frame_idx, fdx_q8, fdy_q8, is_coasting,
                raw_energy_ok=raw_energy_ok, tl_ref_frame=tl_ref_frame, tl_ref_bg=tl_ref_bg, tl_ref_idx=tl_ref_idx,
                cur_raw_var_q8=cur_raw_var_q8, max_scan_budget=rem_scan_budget
            ):
                kf_updated = True
        else:
            # 非 CSBC 路徑 (如 4-bit Corner3x3 滑鼠墊): 0 乘法/0 除法協方差匹配
            if self.landing.mode != 'off':
                corr_lost = (best_score <= 0) or (cur_raw_var_q8 > 0 and (int(best_score) * 8 < int(cur_raw_var_q8)))
                fast_vel = (abs(self.vx_q8) > 512) or (abs(self.vy_q8) > 512)
                if corr_lost and fast_vel:
                    self.consec_loss_cnt += 1
                    if self.consec_loss_cnt >= 2:
                        return self._trigger_loss_reacq(raw_frame, cur_frame, frame_idx)
                elif not corr_lost:
                    self.consec_loss_cnt = 0
            squal_q8, sq_ovf = compute_squal_lap_var_q8(cur_frame, return_ovf=True)
            if sq_ovf > 0:
                self.fp_stats['overflow_count'] += sq_ovf
            squal_int = squal_q8 >> 8
            if u_idx == r and v_idx == r:
                self.stats['center_hit_frames'] += 1
            elif u_idx == 0 or u_idx == 2 * r or v_idx == 0 or v_idx == 2 * r:
                self.stats['border_hit_frames'] += 1

            dx_int = px + (u_idx - r)
            dy_int = py + (v_idx - r)
            int_peak = (int(dx_int), int(dy_int))

            if 0 < u_idx < 2 * r and 0 < v_idx < 2 * r:
                patch = surface[v_idx - 1:v_idx + 2, u_idx - 1:u_idx + 2]
            else:
                self.stats['recenter_frames'] += 1
                patch = np.zeros((3, 3), dtype=np.int64)
                for dy2 in range(-1, 2):
                    for dx2 in range(-1, 2):
                        sv = v_idx + dy2
                        su = u_idx + dx2
                        if 0 <= sv <= 2 * r and 0 <= su <= 2 * r:
                            patch[dy2 + 1, dx2 + 1] = surface[sv, su]
                        else:
                            patch[dy2 + 1, dx2 + 1] = self.eval_cov_fixed_q8(
                                self.ref_frame, cur_frame, dx_int + dx2, dy_int + dy2, apply_csbc=False
                            )
                            self._frame_recenter_evals += 1
                patch, dx_int, dy_int = self._maybe_hill_climb_patch(cur_frame, patch, dx_int, dy_int, apply_csbc=False)
                int_peak = (int(dx_int), int(dy_int))
            sx_q5, sy_q5 = self._compute_subpixel(patch)

            q_shift = 8 - self.subpel_bit
            dx_q8 = ((dx_int << self.subpel_bit) + sx_q5) << q_shift
            dy_q8 = ((dy_int << self.subpel_bit) + sy_q5) << q_shift
            fdx_q8 = dx_q8 - self.last_dx_q8
            fdy_q8 = dy_q8 - self.last_dy_q8
            self._update_velocity_fixed(fdx_q8, fdy_q8, is_coasting=False)

            self.global_x_q8 += fdx_q8
            self.global_y_q8 += fdy_q8
            self.last_dx_q8 = dx_q8
            self.last_dy_q8 = dy_q8

            dist2_q16 = self.last_dx_q8 * self.last_dx_q8 + self.last_dy_q8 * self.last_dy_q8  # U24 (0s+8i+16f) | 0-sqrt dist^2
            self._bw_record('vel_q8', max(abs(self.last_dx_q8), abs(self.last_dy_q8)))
            self._bw_record('dist2_q16', dist2_q16)
            # 4-bit feat_shift=2 下 SQUAL 以等價尺度換算後常遠高於 5，仍保留低紋理保護
            if (dist2_q16 >= self.kf_d2_q16 and squal_int >= 1) or (dist2_q16 >= self.max_d2_q16):
                self.ref_frame = cur_frame
                self.ref_idx = frame_idx
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.stats['keyframe_updates'] += 1
                kf_updated = True

            if self._update_auto_surface_fsm(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
                kf_updated = True

        # 統計單幀相關引擎峰值負載 (主搜尋 (2r+1)^2 點 + Recenter 實算 3~5 點 + 線上 CSBC 掃描 lag 數；
        # 註：cur_raw_var_q8 於 RTL 採濾波寫回 On-the-fly 累加，不佔相關引擎週期)
        frame_corr_evals = (side * side) + self._frame_recenter_evals + self._frame_csbc_scan_evals
        if frame_corr_evals > self.max_corr_evals_per_frame:
            self.max_corr_evals_per_frame = frame_corr_evals
        if frame_corr_evals > self.max_steady_corr_evals_per_frame:
            self.max_steady_corr_evals_per_frame = frame_corr_evals

        # 輸出後處理 (靜止防抖鎖定 + 換向遲滯; 預設關閉時 out==raw 完全位元相等)
        out_dx_q8, out_dy_q8 = self.post_proc.process(fdx_q8, fdy_q8, self.vx_q8, self.vy_q8)  # S16 (1s+7i+8f) | 1x/frame
        self._bw_record('postproc_rem_q8', max(abs(self.post_proc.rem_x_q8), abs(self.post_proc.rem_y_q8), abs(out_dx_q8), abs(out_dy_q8)))
        self.out_global_x_q8 += out_dx_q8  # S32 (1s+23i+8f) | cumulative Q.8 X
        self.out_global_y_q8 += out_dy_q8  # S32 (1s+23i+8f) | cumulative Q.8 Y

        # 僅於輸出界面轉回浮點 (Q.8 / 256.0)，內部狀態與次一步計算完全不受浮點數影響
        inv256 = 1.0 / 256.0
        return {
            'frame': frame_idx,
            'est_x': self.out_global_x_q8 * inv256,
            'est_y': self.out_global_y_q8 * inv256,
            'est_dx': out_dx_q8 * inv256,
            'est_dy': out_dy_q8 * inv256,
            'pred_x': (self.global_x_q8 - self.last_dx_q8 + pred_x_q8) * inv256,
            'pred_y': (self.global_y_q8 - self.last_dy_q8 + pred_y_q8) * inv256,
            'score': int(best_score),
            'squal': float(squal_int),
            'ref_idx': self.ref_idx,
            'int_peak': int_peak,
            'kf_updated': kf_updated,
        }

    def get_diagnostics(self):
        n_track = max(1, self.stats['frames'] - 1)
        n_match = max(1, n_track - self.stats['coast_frames'])
        return {
            'frames': self.stats['frames'],
            'coast_frames': self.stats['coast_frames'],
            'coast_ratio_pct': round(100.0 * self.stats['coast_frames'] / n_track, 2),
            'coast_sharp_rejects': self.stats['coast_sharp_rejects'],
            'coast_exit_holds': self.stats['coast_exit_holds'],
            'center_hit_frames': self.stats['center_hit_frames'],
            'pp_center_hit_pct': round(100.0 * self.stats['center_hit_frames'] / n_match, 2),
            'border_hit_frames': self.stats['border_hit_frames'],
            'border_hit_pct': round(100.0 * self.stats['border_hit_frames'] / n_match, 2),
            'recenter_frames': self.stats['recenter_frames'],
            'hill_climb_frames': self.stats['hill_climb_frames'],
            'keyframe_updates': self.stats['keyframe_updates'],
            'spike_clamped_frames': self.stats['spike_clamped_frames'],
        }

    def get_fixed_point_stats(self):
        tot_pix = max(1, self.fp_stats['total_feature_pixels'])
        final_bs00 = (
            int(self.static_bias_table_q8[self.csbc_max_lag, self.csbc_max_lag])
            if self.static_bias_table_q8 is not None
            else 0
        )
        return {
            'feature_bits': self.fp_stats['feature_bits'],
            'feature_shift': self.fp_stats['feature_shift'],
            'subpixel_mode': self.fp_stats['subpixel_mode'],
            'zero_mean_cov': self.fp_stats['zero_mean_cov'],
            'overflow_count': self.fp_stats['overflow_count'],
            'sat_pixels': self.fp_stats['sat_pixels'],
            'feature_sat_rate_pct': round(100.0 * self.fp_stats['sat_pixels'] / tot_pix, 4),
            'max_filter_acc': self.fp_stats['max_filter_acc'],
            'max_corr_acc': self.fp_stats['max_corr_acc'],
            'corr_acc_req_bits': (self.fp_stats['max_corr_acc'].bit_length() + 1) if self.fp_stats['max_corr_acc'] > 0 else 1,
            'max_mul_acc': self.fp_stats['max_mul_acc'],
            'max_subpel_det': self.fp_stats['max_subpel_det'],
            'subpel_fallback_1d_count': self.fp_stats['subpel_fallback_1d_count'],
            'subpel_zeroed_count': self.fp_stats['subpel_zeroed_count'],
            'subpel_guard_trig_count': self.fp_stats['subpel_guard_trig_count'],
            'subpel_damp_trig_count': self.fp_stats['subpel_damp_trig_count'],
            'clz_mag_bits': self.clz_mag_bits,
            'tikh_cond_shift': self.tikh_cond_shift,
            'tikh_damp_shift': self.tikh_damp_shift,
            'ae_scalar_mode': self.ae_scalar_mode,
            'online_csbc_mode': self.online_csbc_mode,
            'csbc_state': self.csbc_state,
            'csbc_updates': self.csbc_updates,
            'csbc_rejected': self.csbc_rejected,
            'tl_csbc_updates': self.tl_csbc_updates,
            'tl_csbc_rejected': self.tl_csbc_rejected,
            'bs_valid': self.bs_valid,
            'cold_blind_frames': self.cold_blind_frames,
            'csbc_warmup_done_frame': self.csbc_warmup_done_frame,
            'csbc_scan_lags_per_frame': self.csbc_scan_lags_per_frame,
            'max_corr_evals_per_frame': self.max_corr_evals_per_frame,
            'max_steady_corr_evals_per_frame': self.max_steady_corr_evals_per_frame,
            'ae_scale_min_q8': self.ae_scale_min_q8,
            'ae_scale_max_q8': self.ae_scale_max_q8,
            'final_bs00_q8': final_bs00,
            'surface_mode': self.surface_mode,
            'active_surface': self.active_surface,
            'surface_switches': self.surface_switches,
            'glass_frames': self.glass_frames,
            'desk_frames': self.desk_frames,
            'sup_jtr_mode': self.post_proc.sup_jtr_mode,
            'hyster_mode': self.post_proc.hyster_mode,
            'jtr_suppressed_frames': self.post_proc.jtr_suppressed_frames,
            'hyster_held_frames': self.post_proc.hyster_held_frames,
            'reversal_glitches_before': self.post_proc.reversal_glitches_before,
            'reversal_glitches_after': self.post_proc.reversal_glitches_after,
            'coast_sharp_thd_q8': self.coast_sharp_thd_q8,
            'coast_exit_cnt': self.coast_exit_cnt,
            'coast_sharp_rejects': self.stats['coast_sharp_rejects'],
            'coast_exit_holds': self.stats['coast_exit_holds'],
            'hill_climb_frames': self.stats['hill_climb_frames'],
            'landing_pred_mode': self.landing.mode,
            'landing_triggers': self.landing.total_triggers,
            'landing_locks': self.landing.total_locks,
            'landing_timeouts': self.landing.total_timeouts,
            'loss_reacq_count': self.loss_reacq_count,
            'fixed_ref_core': self.fixed_ref_core,
            'auto_stripe_active': self.auto_stripe_active,
            'auto_stripe_frames': self.auto_stripe_frames,
            'auto_stripe_switches': self.auto_stripe_switches,
        }
