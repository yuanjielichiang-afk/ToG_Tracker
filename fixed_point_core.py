"""
========================================================================================
ToG Tracker Core (Stage B): Bit-True Pure-Integer Fixed-Point Golden Model
========================================================================================
本模組為 100% 純整數定點數 (Bit-True Fixed-Point) 追蹤核心，對應實際 ASIC/RTL 管線：
  1. 0 乘法前處理濾波：
       - CSD 移位加減 bandpass3x7_int (四象限對稱摺疊 + 純移位加減, 0 乘法器, 0 除法器)
       - OptNavi 4-Corner corner3x3_int (0/45/90/135 度二階差分 + 比較器, 0 乘法器)
  2. 無除法器面積補償協方差 + CSBC 扣除：
       - 復用 OptNavi xCreateCorNorRatioTable / xNormalizeCorrelation 1D 倒數查表 INV_Q16 (72B)
       - 使用雙移位乘法取代 /(w*h) 硬體除法器，輸出 Q.8 定點協方差
  3. 無除法器次像素峰值內插：
       - 復用 OptNavi xDivision2 (2-comparator bit-serial shift-and-subtract, 3 cycles)
       - 支援 2D 橢圓拋物面解析解 (+ 安全 1D 凹向保護退避) 與 OptNavi 3x3 (1,2,1)>>2
  4. 0 乘法移位速度預測器 shift_iir (Q.8 = 1/256 px) 與 0 開根號平方距離 Keyframe 更新
  5. 全程禁止任何 float32/float64 參與推論計算，並即時記錄溢位 (overflow) 與飽和 (saturation) 計數

Hardware Q-Format Summary (36x36 default, bandpass3x7 + CSBC, r=1):
  - RAW pixel input     : U8   (0..255)
  - CSD filter acc      : S20  ([-524288, +524287]; measured max ~ 18,148)
  - Feature map & Ref   : S8   ([-127, +127] after >>5 sym round, 1,020B Ref SRAM)
                          or S4 ([-7, +7] after >>2 sym round for Corner3x3 MousePad)
  - Corr sum(R*C) acc   : S26  (9..34x30 pixel pairs)
  - Reciprocal LUT      : U14  (INV_Q16[1..36] = 36 x 16b = 72B)
  - Cov / CSBC B_S      : S24  (Q.8 fixed covariance; symmetric 41-entry B_S)
  - Subpixel 2D det     : S40  (intermediate products) -> xDivision2 -> S6 (Q.5, 1/32 px)
  - State / Velocity    : S16  (Q.8, 1/256 px internal) -> Global Pos S32 (Q.8)
========================================================================================
"""

import os
import numpy as np


def load_tracker_cfg(cfg_path):
    """
    解析類似 OptNavi optmouse.cfg 的 Key : Value # Comment 設定檔，回傳參數字典。
    """
    cfg = {}
    if not cfg_path or not os.path.exists(cfg_path):
        return cfg
    with open(cfg_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            k, v = [p.strip() for p in line.split(":", 1)]
            if not v:
                continue
            if k == "ValidRegion":
                parts = [int(p) for p in v.replace(",", " ").split()]
                if len(parts) == 4:
                    cfg[k] = tuple(parts)
            elif k in (
                "RawShrinkBit", "FeatureBits", "FeatureShift", "CornerFlatBias",
                "SearchRadius", "CoastDecayInterval", "CoastSharpThdQ8", "CoastExitCount",
                "CsbcAdaptShift", "CsbcWarmupMin", "CsbcScanLagsPerFrame", "ZeroAnchorInitSamples",
                "DeskEnterVarQ8", "DeskEnterMinQuadAct", "GlassEnterCoreE", "SurfaceDebounce",
                "SupJtrMode", "SupJtrInThdQ8", "SupJtrOutThdQ8", "SupJtrInCount",
                "HysterMode", "HysterStepThdQ8", "HysterDiagMinLenQ8",
            ):
                cfg[k] = int(v.split()[0])
            elif k in ("MaxPhysV", "MaxAccel", "KeyframeDist", "CsbcDecorrPx"):
                cfg[k] = float(v.split()[0])
            else:
                cfg[k] = v.split()[0]
    return cfg


class OutputPostProcessor:
    """
    OptNavi.cpp 風格純整數輸出後處理器 (Stationary Jitter Suppression + Output Hysteresis):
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

        # 1. Stationary Jitter Suppression (OptNavi.cpp L1184-1209)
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

        # 2. Output Hysteresis (OptNavi.cpp L2167-2211)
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

        self.rem_x_q8 = acc_x - out_x
        self.rem_y_q8 = acc_y - out_y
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


# OptNavi::xCreateCorNorRatioTable 概念改良：Rounded Q16 1D 面積倒數 LUT
# 對 36x36 影像，只需 i=1..36 共 36 個項目 (i>=8 最大值為 8192，14-bit unsigned 可存於 72B ROM)
INV_Q16 = [0] + [((1 << 16) + (i >> 1)) // i for i in range(1, 65)]


def compute_bg_level_int(raw_frame):
    """純整數全幀亮度估算 (複用 IC 現有 AE_SUM 全幀累加器，0 除法、0 乘法、0 額外 LineBuf)"""
    return max(1, int(np.sum(raw_frame, dtype=np.int32)) >> 4)


def compute_inv_q24(bg_val):
    """[僅供離線校準相容保留] Q.24 倒數計算；執行期 step() 已全面改用 0-除法 compute_ratio_q8_fixed"""
    b = max(1, int(bg_val))
    return ((1 << 24) + (b >> 1)) // b


def compute_ratio_q8_fixed(num, den):
    """
    複用 xdivision2_round 的純移位減法比例運算 (0 通用除法器, 0 39-bit 乘法器, 僅 5 cycles):
    計算 round((num / den) * 256)，夾限於 [128, 512] (即 0.5x ~ 2.0x in Q.8)。
    """
    n = int(num)
    d = int(den)
    if n <= 0 or d <= 0:
        return 256
    if n >= (d << 1):
        return 512
    if (n << 1) <= d:
        return 128
    # 0.5 < n/d < 2.0 => n < 2*d => xdivision2_round(n, 2*d, 9) == round((n/d)*256)
    return max(128, min(512, xdivision2_round(n, d << 1, out_frac_bit=9)))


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


def rrshift(val, sh):
    """硬體對稱四捨五入算術右移 (Symmetric Round-Half-Up Arithmetic Shift, 無負數偏誤)"""
    if sh <= 0:
        return int(val)
    v = int(val)
    half = 1 << (sh - 1)
    if v >= 0:
        return (v + half) >> sh
    return -((-v + half) >> sh)


def rrshift_arr(arr, sh):
    """NumPy 整數陣列向量化對稱四捨五入右移 (位元精確等效 rrshift)"""
    if sh <= 0:
        return arr
    half = 1 << (sh - 1)
    return np.where(arr >= 0, (arr + half) >> sh, -((-arr + half) >> sh))


def xdivision2_round(numer, denom, out_frac_bit=5):
    """
    復用 OptNavi::xDivision2 雙比較器位元逐次移位減法器 (0 通用硬體除法器！)
    以 |numer| < |denom| 為前提，執行 (out_frac_bit+1)/2 個週期 (out_frac_bit=5 僅 3 cycles)，
    再做對稱四捨五入至 Q.out_frac_bit，徹底消除負向無條件捨去造成的內縮偏誤。
    """
    if numer == 0 or denom == 0:
        return 0
    sign = -1 if ((numer > 0) ^ (denom > 0)) else 1
    n = abs(int(numer))
    d = abs(int(denom))
    if n >= d:
        return sign * (1 << out_frac_bit)

    extra = 2 if (out_frac_bit & 1) == 0 else 1
    fb = out_frac_bit + extra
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

    # 對稱四捨五入至 out_frac_bit
    if extra == 1:
        q = (res + 1) >> 1
    else:
        q = (res + 2) >> 2
    return sign * q


def csd_bandpass3x7_int(raw_frame, shift_bits=5, feat_bits=8):
    """
    0 硬體乘法器 CSD (Canonical Signed Digit) 3x7 扁長方形零均值帶通濾波器：
      - 原始核僅 6 種絕對權重 {1, 7, 11, 15, 17, 116}，利用四象限對稱先相加再移位加減
      - 輸出經對稱右移 rrshift_arr(..., shift_bits) 並飽和截斷至 signed feat_bits ([-lim, +lim])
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
    acc = t116 + t7 - s1 - t11 - t15 - t17

    max_acc = int(np.max(np.abs(acc)))
    # S20 累加器範圍檢查 [-524288, +524287]
    ovf_cnt = int(np.sum((acc > ((1 << 19) - 1)) | (acc < -(1 << 19))))

    q = rrshift_arr(acc, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def corner3x3_int(raw_frame, shift_bits=2, feat_bits=4, flat_bias=2, acc_bits=16):
    """
    純整數 OptNavi::xSurfaceAlignFilterCorner (0 乘法器):
      - 利用 0/45/90/135 四方向二階差分 (2*c - a - b，僅左移 <<1 與加減) 抑制重複條紋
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

    no_align = rrshift_arr(c045 + c135, 1)
    abs_stack = np.stack([np.abs(c000), np.abs(c045), np.abs(c090), np.abs(c135)], axis=-1)
    max_abs = np.max(abs_stack, axis=-1)
    min_abs = np.min(abs_stack, axis=-1)

    cond = (max_abs - min_abs) > (np.abs(no_align) + int(flat_bias))
    out = np.where(cond, min_abs, no_align).astype(np.int32)

    max_acc = int(np.max(np.abs(out)))
    # S{acc_bits} 累加器範圍檢查 (預設 S16: [-32768, +32767]；串聯級聯可用 S20)
    acc_hi = (1 << (acc_bits - 1)) - 1
    acc_lo = -(1 << (acc_bits - 1))
    ovf_cnt = int(np.sum((out > acc_hi) | (out < acc_lo)))

    q = rrshift_arr(out, shift_bits)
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
    b = x[:-1, :-1] + x[:-1, 1:] + x[1:, :-1] + x[1:, 1:]
    s = (b[:-2, 2:] + b[2:, :-2]) - (b[:-2, :-2] + b[2:, 2:])

    max_acc = int(np.max(np.abs(s)))
    # S16 檢查 [-32768, +32767] (10-bit 像素理論上限 8184)
    ovf_cnt = int(np.sum((s > 32767) | (s < -32768)))

    q = rrshift_arr(s, shift_bits)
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


def compute_squal_laplacian_int(feat_int, return_ovf=False):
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
    lap_s = rrshift_arr(lap, 2)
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
    avg_l2 = rrshift(rrshift(mul_l2, 12) * ih, 12)
    avg_l = rrshift(rrshift(sum_l * iw, 12) * ih, 12)
    val = max(0, avg_l2 - rrshift(avg_l * avg_l, 8))  # Q.8 format (scaled by 1/16)
    return (val, ovf) if return_ovf else val


def subpel_parabolic_2d_fixed(patch_int, subpel_bit=5, return_meta=False):
    """
    全整數 2D 橢圓拋物面最小平方法次像素峰值求解 (0 通用除法器, 13x13-bit 乘法 -> S28 det -> xDivision2 3 cycles):
      z(x,y) coeff 同乘 12 後，利用二次齊次式比值不變性，以 CLZ 動態右移 sh = max(0, bit_length(m) - 12)
      將 a1..a5 統一壓縮至 S13 ([-4095, +4095])，徹底消滅 29x29-bit 乘法與 S60 溢位。
    回傳:
      return_meta=False: (dx_q, dy_q, used_fallback_1d)
      return_meta=True : (dx_q, dy_q, used_fallback_1d, abs_det, ovf_cnt)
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

    # CLZ 動態正規化：將 a1..a5 壓進 S13 ([-4095, +4095])，乘法器由 29x29 縮至 13x13-bit
    m = max(abs(a1), abs(a2), abs(a3), abs(a4), abs(a5))
    sh = max(0, m.bit_length() - 12)
    if sh > 0:
        a1 = max(-4095, min(4095, rrshift(a1, sh)))
        a2 = max(-4095, min(4095, rrshift(a2, sh)))
        a3 = max(-4095, min(4095, rrshift(a3, sh)))
        a4 = max(-4095, min(4095, rrshift(a4, sh)))
        a5 = max(-4095, min(4095, rrshift(a5, sh)))

    det = 4 * a3 * a4 - a5 * a5
    lim = 1 << (subpel_bit - 1)  # ±0.5 px in Q.subpel_bit
    s28_hi = (1 << 27) - 1
    s28_lo = -(1 << 27)
    ovf = 1 if (det > s28_hi or det < s28_lo) else 0

    if det <= 0 or a3 >= 0 or a4 >= 0:
        # 單軸平坦或鞍點時，安全退回具凹向保護的 1D 拋物線 (使用 xdivision2_round)
        def _p1d(s1, s2, s3):
            den = 2 * (2 * int(s2) - int(s1) - int(s3))
            if den <= 0:
                return 0
            num = int(s3) - int(s1)
            v = xdivision2_round(num, den, out_frac_bit=subpel_bit)
            return max(-lim, min(lim, v))

        dx_fb = _p1d(z[1, 0], z[1, 1], z[1, 2])
        dy_fb = _p1d(z[0, 1], z[1, 1], z[2, 1])
        if return_meta:
            return dx_fb, dy_fb, True, abs(det), ovf
        return dx_fb, dy_fb, True

    num_x = -2 * a4 * a1 + a5 * a2
    num_y = -2 * a3 * a2 + a5 * a1
    if num_x > s28_hi or num_x < s28_lo:
        ovf += 1
    if num_y > s28_hi or num_y < s28_lo:
        ovf += 1
    dx_q = xdivision2_round(num_x, det, out_frac_bit=subpel_bit)
    dy_q = xdivision2_round(num_y, det, out_frac_bit=subpel_bit)
    dx_out = max(-lim, min(lim, dx_q))
    dy_out = max(-lim, min(lim, dy_q))
    if return_meta:
        return dx_out, dy_out, False, abs(det), ovf
    return dx_out, dy_out, False


def _extract_parabolic_2d_coeffs(z):
    """
    提取 3x3 曲面之 2D 拋物面純加減移位係數 (0 乘法器):
      Dx = -2*a3 (>0 凹向下), Dy = -2*a4 (>0 凹向下), a1, a2, a5
    """
    a1 = (int(z[0, 2]) - int(z[0, 0]) + int(z[1, 2]) - int(z[1, 0]) + int(z[2, 2]) - int(z[2, 0])) << 1
    a2 = (int(z[2, 0]) - int(z[0, 0]) + int(z[2, 1]) - int(z[0, 1]) + int(z[2, 2]) - int(z[0, 2])) << 1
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
    d_x = dx_sum << 2
    d_y = dy_sum << 2
    d_diag = int(z[2, 2]) - int(z[2, 0]) - int(z[0, 2]) + int(z[0, 0])
    a5 = (d_diag << 1) + d_diag
    return a1, a2, d_x, d_y, a5


def subpel_parabolic_1d_proj_fixed(patch_int, subpel_bit=5):
    """
    2602 化簡階梯 1: 3x3 投影 1D 拋物線 (拿掉交叉項 a5，0 乘法器，僅 2 次 xdivision2，~500 gates)
      x = a1 / D_x,  y = a2 / D_y
    """
    a1, a2, d_x, d_y, _ = _extract_parabolic_2d_coeffs(patch_int)
    lim = 1 << (subpel_bit - 1)
    dx_q = max(-lim, min(lim, xdivision2_round(a1, d_x, out_frac_bit=subpel_bit))) if d_x > 0 else 0
    dy_q = max(-lim, min(lim, xdivision2_round(a2, d_y, out_frac_bit=subpel_bit))) if d_y > 0 else 0
    return dx_q, dy_q, False


def subpel_parabolic_2d_approx_fixed(patch_int, subpel_bit=5):
    """
    2602 化簡階梯 2: 「先除後乘」1 步近似 2D 修正 (0 大乘法器，僅 2 次 7x7 或 6-cycle 移位加減，4 次 xdivision2)
      x0 = a1/Dx, y0 = a2/Dy, kx = a5/Dx, ky = a5/Dy (皆 Q.6 7-bit)
      x = x0 + kx * y0,  y = y0 + ky * x   (Gauss-Seidel 1-step，略去分母 1 - kx*ky)
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_2d_coeffs(patch_int)
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = xdivision2_round(a1, d_x, out_frac_bit=6) if d_x > 0 else 0
    y0_q6 = xdivision2_round(a2, d_y, out_frac_bit=6) if d_y > 0 else 0
    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        dx_fb = max(-lim, min(lim, rrshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, rrshift(y0_q6, q_shift)))
        return dx_fb, dy_fb, True

    kx_q6 = xdivision2_round(a5, d_x, out_frac_bit=6)
    ky_q6 = xdivision2_round(a5, d_y, out_frac_bit=6)
    x_q6 = x0_q6 + rrshift(kx_q6 * y0_q6, 6)
    y_q6 = y0_q6 + rrshift(ky_q6 * x_q6, 6)
    dx_q = max(-lim, min(lim, rrshift(x_q6, q_shift)))
    dy_q = max(-lim, min(lim, rrshift(y_q6, q_shift)))
    return dx_q, dy_q, False


def subpel_parabolic_2d_decomp_fixed(patch_int, subpel_bit=5, return_meta=False):
    """
    2602 化簡階梯 3: 「先除後乘」精確分解 2D 拋物面 (與完整 parabolic_2d 數學 100% 等價！)
      - 0 通用除法器、0 大乘法器 (僅 3 次 7x7 小乘法，乘積 <= 4096 僅 13-bit，亦可用 6-cycle 移位加減取代)
      - 0 乘法凹向防呆: D_x > 0, D_y > 0 且 |a5| < min(D_x, D_y) 自動保證 1 - kx*ky > 0
      x = (x0 + kx*y0) / (1 - kx*ky),  y = (y0 + ky*x0) / (1 - kx*ky)
    """
    a1, a2, d_x, d_y, a5 = _extract_parabolic_2d_coeffs(patch_int)
    lim = 1 << (subpel_bit - 1)
    q_shift = max(0, 6 - subpel_bit)
    x0_q6 = xdivision2_round(a1, d_x, out_frac_bit=6) if d_x > 0 else 0
    y0_q6 = xdivision2_round(a2, d_y, out_frac_bit=6) if d_y > 0 else 0

    if d_x <= 0 or d_y <= 0 or abs(a5) >= d_x or abs(a5) >= d_y:
        dx_fb = max(-lim, min(lim, rrshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, rrshift(y0_q6, q_shift)))
        if return_meta:
            return dx_fb, dy_fb, True, 0, 0
        return dx_fb, dy_fb, True

    kx_q6 = xdivision2_round(a5, d_x, out_frac_bit=6)
    ky_q6 = xdivision2_round(a5, d_y, out_frac_bit=6)
    # 7x7 小乘法 (最大 64*63 = 4032 < 2^12)
    nx_q12 = (x0_q6 << 6) + kx_q6 * y0_q6
    ny_q12 = (y0_q6 << 6) + ky_q6 * x0_q6
    den_q12 = (1 << 12) - kx_q6 * ky_q6
    # 顯式 S16 檢查 (理論上限 <= 8192)
    ovf = 1 if (abs(nx_q12) > 32767 or abs(ny_q12) > 32767 or den_q12 <= 0 or den_q12 > 32767) else 0
    if den_q12 <= 0:
        dx_fb = max(-lim, min(lim, rrshift(x0_q6, q_shift)))
        dy_fb = max(-lim, min(lim, rrshift(y0_q6, q_shift)))
        if return_meta:
            return dx_fb, dy_fb, True, abs(den_q12), ovf
        return dx_fb, dy_fb, True

    dx_q = max(-lim, min(lim, xdivision2_round(nx_q12, den_q12, out_frac_bit=subpel_bit)))
    dy_q = max(-lim, min(lim, xdivision2_round(ny_q12, den_q12, out_frac_bit=subpel_bit)))
    if return_meta:
        return dx_q, dy_q, False, abs(den_q12), ovf
    return dx_q, dy_q, False


def subpel_optnavi_3x3_fixed(patch_int, subpel_bit=5):
    """
    復用 OptNavi::xSubpelInterp3X3 + xDivision2 (外加 2*c - l - r > 0 凹向保護)
    純 (1,2,1)>>2 投影 + 雙比較器位元除法，適合做極簡次像素架構 A/B 對比。
    """
    z = patch_int
    vl = (int(z[0, 0]) + 2 * int(z[1, 0]) + int(z[2, 0])) >> 2
    vc = (int(z[0, 1]) + 2 * int(z[1, 1]) + int(z[2, 1])) >> 2
    vr = (int(z[0, 2]) + 2 * int(z[1, 2]) + int(z[2, 2])) >> 2

    ht = (int(z[0, 0]) + 2 * int(z[0, 1]) + int(z[0, 2])) >> 2
    hc = (int(z[1, 0]) + 2 * int(z[1, 1]) + int(z[1, 2])) >> 2
    hb = (int(z[2, 0]) + 2 * int(z[2, 1]) + int(z[2, 2])) >> 2

    lim = 1 << (subpel_bit - 1)

    def _interp(l, c, r):
        if (2 * c - l - r) <= 0:
            return 0
        min_v = min(l, r)
        y = ((r + l) >> 1) - min_v
        y_plus = c - min_v
        if y_plus <= 0 or y == 0:
            return 0
        res = xdivision2_round(y, y_plus, out_frac_bit=subpel_bit)
        if l > r:
            res = -res
        return max(-lim, min(lim, res))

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
                 hyster_diag_min_len_q8=64):
        self.r = int(search_radius)
        # subpixel_scale=32 -> subpel_bit=5
        self.subpixel_scale = int(subpixel_scale)
        self.subpel_bit = max(4, int(round(np.log2(max(2, self.subpixel_scale)))))
        self.use_corner_filter = bool(use_corner_filter)
        self.corner_flat_bias = int(corner_flat_bias)
        self.use_bandpass_filter = bool(use_bandpass_filter)
        self.bandpass_type = (bandpass_type or 'bandpass3x7').lower()
        self.subpixel_mode = (subpixel_mode or 'parabolic_2d').lower()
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

        if self.online_csbc_mode == 'zero_anchor_cold':
            L = int(csbc_max_lag)
            self.static_bias_table_q8 = np.zeros((2 * L + 1, 2 * L + 1), dtype=np.int32)
            self.csbc_max_lag = L
            self.base_bs00_q8 = 0
            self.csbc_bs00_q8 = 1
            self.csbc_state = 'INIT_CALIB'
            self.bs_valid = False
        elif self.online_csbc_mode == 'cold' and static_bias_table_q8 is None:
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
            elif self.online_csbc_mode == 'cold':
                self.csbc_state = 'COLD_WARMUP'
            else:
                self.csbc_state = 'OFF'
        else:
            self.static_bias_table_q8 = None
            self.csbc_max_lag = 0
            self.base_bs00_q8 = 0
            self.csbc_bs00_q8 = 0
            self.csbc_state = 'OFF'
            if self.online_csbc_mode not in ('cold', 'zero_anchor_cold'):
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

        self.stats = {
            'frames': 0,
            'coast_frames': 0,
            'coast_sharp_rejects': 0,
            'coast_exit_holds': 0,
            'center_hit_frames': 0,
            'border_hit_frames': 0,
            'recenter_frames': 0,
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
        }
        self._validate_filter_config()
        if self.static_bias_table_q8 is not None:
            self._check_bs_s24_overflow()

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
        if bt == 'corner3x3':
            return
        if self.use_corner_filter and (not self.use_bandpass_filter) and bt == 'none':
            return
        if bt == 'optnavi_ctrl':
            return
        if bt == 'box2_saddle3':
            return
        if self.use_bandpass_filter and bt == 'bandpass3x7':
            return
        raise ValueError(
            f"FixedPointTracker 不支援的濾波器設定: bandpass_type={self.bandpass_type!r}, "
            f"use_bandpass_filter={self.use_bandpass_filter}, use_corner_filter={self.use_corner_filter}。"
            f"支援選項: 'bandpass3x7', 'optnavi_ctrl', 'box2_saddle3', 'corner3x3'。"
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
            self.bandpass_type = 'bandpass3x7'
            self.feat_bits = 8
            self.feat_shift = 5
            self.static_bias_table_q8 = self._glass_bias_table_q8
            if self.static_bias_table_q8 is not None:
                self.csbc_max_lag = (self.static_bias_table_q8.shape[0] - 1) // 2
                if (self.online_csbc_mode == 'cold' and self.csbc_warmup_done_frame < 0) or (
                    self.online_csbc_mode == 'zero_anchor_cold' and (not self.bs_valid)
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
        elif self.use_bandpass_filter and bt == 'bandpass3x7':
            feat, sat_c, tot_p, m_acc, ovf = csd_bandpass3x7_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        else:
            raise ValueError(
                f"FixedPointTracker 不支援的濾波器設定: bandpass_type={self.bandpass_type!r}, "
                f"use_bandpass_filter={self.use_bandpass_filter}, use_corner_filter={self.use_corner_filter}。"
                f"支援選項: 'bandpass3x7', 'optnavi_ctrl', 'box2_saddle3', 'corner3x3'。"
            )

        self.fp_stats['sat_pixels'] += sat_c
        self.fp_stats['total_feature_pixels'] += tot_p
        if m_acc > self.fp_stats['max_filter_acc']:
            self.fp_stats['max_filter_acc'] = m_acc
        self.fp_stats['overflow_count'] += ovf
        return feat

    def eval_cov_fixed_q8(self, ref_i, cur_i, ux, uy, apply_csbc=True):
        """
        無除法器面積歸一化整數協方差 (+ CSBC 查表扣除)，輸出 Q.8 整數。
        N(面積) = rw * rh；用 INV_Q16[rw], INV_Q16[rh] 兩次乘移 >>12 取代除以 rw*rh。
        """
        h, w = ref_i.shape
        y1, y2 = max(0, -uy), min(h, h - uy)
        x1, x2 = max(0, -ux), min(w, w - ux)
        rw, rh = x2 - x1, y2 - y1
        if rh < 8 or rw < 8:
            return -(1 << 30)

        subR = ref_i[y1:y2, x1:x2]
        subC = cur_i[y1 + uy:y2 + uy, x1 + ux:x2 + ux]

        sum_rc = int(np.sum(subR * subC))
        abs_rc = abs(sum_rc)
        if abs_rc > self.fp_stats['max_corr_acc']:
            self.fp_stats['max_corr_acc'] = abs_rc
        if abs_rc > ((1 << 31) - 1):
            self.fp_stats['overflow_count'] += 1

        iw, ih = INV_Q16[rw], INV_Q16[rh]
        mul_w = sum_rc * iw
        if abs(mul_w) > self.fp_stats['max_mul_acc']:
            self.fp_stats['max_mul_acc'] = abs(mul_w)
        if abs(mul_w) > ((1 << 39) - 1):
            self.fp_stats['overflow_count'] += 1

        # (sum_rc << 8) / (rw*rh) = rrshift(rrshift(sum_rc * INV_Q16[rw], 12) * INV_Q16[rh], 12)
        avg_rc_q8 = rrshift(rrshift(mul_w, 12) * ih, 12)
        if self.zero_mean_cov:
            sum_r = int(np.sum(subR))
            sum_c = int(np.sum(subC))
            avg_r_q8 = rrshift(rrshift(sum_r * iw, 12) * ih, 12)
            avg_c_q8 = rrshift(rrshift(sum_c * iw, 12) * ih, 12)
            cov_q8 = avg_rc_q8 - rrshift(avg_r_q8 * avg_c_q8, 8)
        else:
            cov_q8 = avg_rc_q8

        if apply_csbc and self.static_bias_table_q8 is not None:
            L = self.csbc_max_lag
            if abs(ux) <= L and abs(uy) <= L:
                bval = int(self.static_bias_table_q8[uy + L, ux + L])
                if self._frame_ae_scale_q8 != 256:
                    bval = rrshift(bval * self._frame_ae_scale_q8, 8)
                cov_q8 -= bval
        return cov_q8

    @staticmethod
    def calibrate_csbc_table_fixed(raw_loader_fn, total_frames, preprocess_int_fn,
                                   max_lag=4, zero_mean_cov=True, return_bg_cal=False):
        """
        純整數線上/跨幀 CSBC 靜態偏置表校準 (輸出 int32 中心對稱 Q.8 表，共 41 個對稱純量)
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
                bg_vals.append(compute_bg_level_int(fa))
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
                        arc = rrshift(rrshift(int(np.sum(sA * sB)) * iw, 12) * ih, 12)
                        if zero_mean_cov:
                            ar = rrshift(rrshift(int(np.sum(sA)) * iw, 12) * ih, 12)
                            ac = rrshift(rrshift(int(np.sum(sB)) * iw, 12) * ih, 12)
                            val = arc - rrshift(ar * ac, 8)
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
        bs_q8 = rrshift_arr(bs_q8 + bs_q8[::-1, ::-1], 1).astype(np.int32)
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
                self.vx_q8 -= rrshift(self.vx_q8, 3)
                self.vy_q8 -= rrshift(self.vy_q8, 3)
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
        self.vx_q8 += rrshift(ex, sh)
        self.vy_q8 += rrshift(ey, sh)
        # 顯式檢查 vx_q8 / vy_q8 是否超出 S16 ([-32768, +32767])
        if self.vx_q8 > 32767 or self.vx_q8 < -32768:
            self.fp_stats['overflow_count'] += 1
            self.vx_q8 = max(-32768, min(32767, self.vx_q8))
        if self.vy_q8 > 32767 or self.vy_q8 < -32768:
            self.fp_stats['overflow_count'] += 1
            self.vy_q8 = max(-32768, min(32767, self.vy_q8))

    def _compute_subpixel(self, patch_int):
        if self.subpixel_mode == 'optnavi_3x3':
            dx_q, dy_q, _ = subpel_optnavi_3x3_fixed(patch_int, subpel_bit=self.subpel_bit)
            return dx_q, dy_q
        if self.subpixel_mode == 'parabolic_1d_proj':
            dx_q, dy_q, _ = subpel_parabolic_1d_proj_fixed(patch_int, subpel_bit=self.subpel_bit)
            return dx_q, dy_q
        if self.subpixel_mode == 'parabolic_2d_approx':
            dx_q, dy_q, fb1d = subpel_parabolic_2d_approx_fixed(patch_int, subpel_bit=self.subpel_bit)
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
            return dx_q, dy_q
        if self.subpixel_mode == 'parabolic_2d_decomp':
            dx_q, dy_q, fb1d, abs_den, ovf = subpel_parabolic_2d_decomp_fixed(
                patch_int, subpel_bit=self.subpel_bit, return_meta=True
            )
            if abs_den > self.fp_stats['max_subpel_det']:
                self.fp_stats['max_subpel_det'] = abs_den
            if ovf > 0:
                self.fp_stats['overflow_count'] += ovf
            if fb1d:
                self.fp_stats['subpel_fallback_1d_count'] += 1
            return dx_q, dy_q
        dx_q, dy_q, fb1d, abs_det, ovf = subpel_parabolic_2d_fixed(
            patch_int, subpel_bit=self.subpel_bit, return_meta=True
        )
        if abs_det > self.fp_stats['max_subpel_det']:
            self.fp_stats['max_subpel_det'] = abs_det
        if ovf > 0:
            self.fp_stats['overflow_count'] += ovf
        if fb1d:
            self.fp_stats['subpel_fallback_1d_count'] += 1
        return dx_q, dy_q

    def _compute_ae_inv_scale_q8(self, bg_a, bg_b, ref_cal_bg=None):
        """
        0 除法器純整數 AE 反向正規化乘數 (歸一化回 bg_cal^2)，複用 xdivision2_round。
        """
        cal_bg = self.bg_cal_level if ref_cal_bg is None else int(ref_cal_bg)
        if self.ae_scalar_mode == 'raw_sum' and cal_bg > 0 and bg_a > 0 and bg_b > 0:
            ra = compute_ratio_q8_fixed(cal_bg, bg_a)
            rc2 = compute_ratio_q8_fixed(cal_bg, bg_b)
            return max(64, min(1024, rrshift(ra * rc2, 8)))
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

    def _advance_sym_csbc_scan(self, feat_a, feat_b, bg_a, bg_b, budget_evals, ref_cal_bg=None):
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
                v1 = self.eval_cov_fixed_q8(feat_a, feat_b, dx1, dy1, apply_csbc=False)
                if inv_sc_q8 != 256:
                    v1 = rrshift(int(v1) * inv_sc_q8, 8)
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
                    v1 = self.eval_cov_fixed_q8(feat_a, feat_b, dx1, dy1, apply_csbc=False)
                    if inv_sc_q8 != 256:
                        v1 = rrshift(int(v1) * inv_sc_q8, 8)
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
                v2 = self.eval_cov_fixed_q8(feat_a, feat_b, dx2, dy2, apply_csbc=False)
                if inv_sc_q8 != 256:
                    v2 = rrshift(int(v2) * inv_sc_q8, 8)
                v1 = self.csbc_scan_pair_tmp
                if v2 > self.csbc_scan_max_raw:
                    self.csbc_scan_max_raw = int(v2)
                asym = abs(v1 - int(v2))
                if asym > self.csbc_scan_max_asym:
                    self.csbc_scan_max_asym = asym
                self.csbc_obs_buf[self.csbc_scan_idx] = rrshift(v1 + int(v2), 1)
                self.csbc_scan_idx += 1
                self.csbc_scan_sub_idx = 0
                self._frame_csbc_scan_evals += 1
                rem -= 1

        if self.csbc_scan_idx < n_pairs:
            return False, None, False

        origin_val = int(self.csbc_obs_buf[-1])
        is_clean_peak_sym = (
            (origin_val > 0)
            and (origin_val >= self.csbc_scan_max_raw)
            and (self.csbc_scan_max_asym < (origin_val >> 1))
        )
        obs = self._unpack_sym_buf_to_grid()
        self._reset_csbc_scan_state()
        return True, obs, is_clean_peak_sym

    def _compute_sym_csbc_obs(self, anchor_feat, cur_feat, anchor_bg, cur_bg, return_quality=False):
        """
        Burst (K=0) 計算 anchor 與 cur 間 [-L, L]x[-L, L] 中心對稱協方差觀測表 (0 通用除法器)。
        """
        L = self.csbc_max_lag
        side = 2 * L + 1
        raw_obs = np.zeros((side, side), dtype=np.int32)
        for dy in range(-L, L + 1):
            for dx in range(-L, L + 1):
                raw_obs[dy + L, dx + L] = self.eval_cov_fixed_q8(anchor_feat, cur_feat, dx, dy, apply_csbc=False)
        origin_val = int(raw_obs[L, L])
        asym = int(np.max(np.abs(raw_obs - raw_obs[::-1, ::-1])))
        is_clean_peak_sym = (origin_val > 0) and (origin_val >= int(np.max(raw_obs))) and (asym < (origin_val >> 1))

        obs = rrshift_arr(raw_obs + raw_obs[::-1, ::-1], 1).astype(np.int32)
        inv_sc_q8 = self._compute_ae_inv_scale_q8(anchor_bg, cur_bg)
        if inv_sc_q8 != 256:
            obs = rrshift_arr(obs.astype(np.int64) * inv_sc_q8, 8).astype(np.int32)
        if return_quality:
            return obs, is_clean_peak_sym
        return obs

    def _refresh_csbc_anchor(self, cur_frame, frame_idx, cur_var_q8=None):
        """刷新線上 CSBC 因果錨點幀與累進位移計數器 (同時清空未完成的分時掃描狀態)"""
        self.anchor_feat = cur_frame.copy()
        self.anchor_bg = self.cur_bg_level
        self.anchor_frame = frame_idx
        self.anchor_var_q8 = (
            int(cur_var_q8)
            if cur_var_q8 is not None
            else self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
        )
        self.anchor_dx_q8 = 0
        self.anchor_dy_q8 = 0
        self._reset_csbc_scan_state()

    def on_lift_land(self):
        """
        真實產品生命週期介面 — 抬起滑鼠再放下 (Lift-off -> Land):
        重置 ref_frame 與追蹤瞬態並中斷未完成的 TL 分時掃描，但完整保留 B_S 與 bs_valid，實現落地 0 延遲。
        """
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
            if self.online_csbc_mode == 'zero_anchor_cold':
                self.csbc_state = 'INIT_CALIB'
            elif self.online_csbc_mode == 'cold':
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

        if self.csbc_scan_lags_per_frame > 0:
            budget = min(14, max(self.csbc_scan_lags_per_frame, 14))
            if not self.csbc_scan_active:
                obs00 = self.eval_cov_fixed_q8(self.ref_frame, cur_frame, 0, 0, apply_csbc=False)
                self._frame_csbc_scan_evals += 1
                min_var = min(self._init_calib_ref_var_q8, int(cur_raw_var_q8))
                if obs00 <= 0 or obs00 >= rrshift(min_var * 192, 8):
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
            if obs00 <= 0 or obs00 >= rrshift(min_var * 192, 8):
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
                        obs = rrshift_arr(obs.astype(np.int64) * inv_sc_q8, 8).astype(np.int32)
            self.static_bias_table_q8[:] = obs
            self._check_bs_s24_overflow()
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
            self._update_csbc_thresholds(self.base_bs00_q8)
            self.csbc_updates += 1
        else:
            obs00_sym = int(obs[L, L])
            if 0 < obs00_sym <= ((self.base_bs00_q8 * 3) >> 1):
                self.static_bias_table_q8[:] = self.static_bias_table_q8 + rrshift_arr(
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
        if (not is_clean_peak_sym) or obs00 < (b00 >> 1) or obs00 > ((b00 * 3) >> 1):
            self.csbc_rejected += 1
            self.tl_csbc_rejected += 1
        else:
            lim = max(256, b00 >> 3)
            diff = np.clip(obs - self.static_bias_table_q8, -lim, lim)
            self.static_bias_table_q8[:] = self.static_bias_table_q8 + rrshift_arr(diff, self.csbc_adapt_shift)
            self._check_bs_s24_overflow()
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
            if self.ae_scalar_mode == 'none':
                self._update_csbc_thresholds(self.base_bs00_q8)
            self.csbc_updates += 1
            self.tl_csbc_updates += 1

    def _update_online_csbc_fsm(self, cur_frame, frame_idx, fdx_q8, fdy_q8, is_coasting,
                                raw_energy_ok=True, tl_ref_frame=None, tl_ref_bg=0, tl_ref_idx=-1,
                                cur_raw_var_q8=0, max_scan_budget=14):
        """
        線上因果 CSBC 自校準狀態機 (0 通用除法器, 41 格對稱成對掃描 123 B, 全生命週期算力 <= 14 次/幀)
        回傳 True 表示 COLD_WARMUP 首筆初始化重置了參考幀。
        """
        if self.online_csbc_mode == 'off' or self.static_bias_table_q8 is None:
            return False
        if self.online_csbc_mode == 'zero_anchor_cold':
            self._update_zero_anchor_tl_adapt(
                cur_frame, frame_idx, raw_energy_ok, tl_ref_frame, tl_ref_bg, tl_ref_idx,
                max_scan_budget=max_scan_budget
            )
            return False

        L = self.csbc_max_lag
        side = 2 * L + 1
        total_lags = side * side

        if self.online_csbc_mode == 'cold' and self.csbc_updates < self.csbc_warmup_min:
            self.csbc_state = 'COLD_WARMUP'
            if self.csbc_updates == 0:
                if (frame_idx - self.anchor_frame) < 15:
                    return False

                if self.csbc_scan_lags_per_frame > 0:
                    budget = min(14, max(self.csbc_scan_lags_per_frame, int(max_scan_budget)))
                    if not self.csbc_scan_active:
                        if budget <= 0:
                            return False
                        obs00 = self.eval_cov_fixed_q8(self.anchor_feat, cur_frame, 0, 0, apply_csbc=False)
                        self._frame_csbc_scan_evals += 1
                        min_var = min(self.anchor_var_q8, int(cur_raw_var_q8))
                        if obs00 <= 0 or obs00 >= rrshift(min_var * 192, 8):
                            return False
                        budget -= 1
                    ref_cal = self.bg_cal_level if self.bg_cal_level > 0 else self.anchor_bg
                    done, obs, is_clean_peak_sym = self._advance_sym_csbc_scan(
                        self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, budget, ref_cal_bg=ref_cal
                    )
                    if not done:
                        return False
                else:
                    obs00 = self.eval_cov_fixed_q8(self.anchor_feat, cur_frame, 0, 0, apply_csbc=False)
                    self._frame_csbc_scan_evals += 1
                    min_var = min(self.anchor_var_q8, int(cur_raw_var_q8))
                    if obs00 <= 0 or obs00 >= rrshift(min_var * 192, 8):
                        return False
                    obs, is_clean_peak_sym = self._compute_sym_csbc_obs(
                        self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, return_quality=True
                    )
                    self._frame_csbc_scan_evals += total_lags

                if not is_clean_peak_sym:
                    return False

                if self.ae_scalar_mode == 'raw_sum' and self.bg_cal_level <= 0 and self.anchor_bg > 0:
                    self.bg_cal_level = self.anchor_bg
                    if self.csbc_scan_lags_per_frame == 0 and self.cur_bg_level > 0:
                        inv_sc_q8 = self._compute_ae_inv_scale_q8(self.anchor_bg, self.cur_bg_level)
                        if inv_sc_q8 != 256:
                            obs = rrshift_arr(obs.astype(np.int64) * inv_sc_q8, 8).astype(np.int32)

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
                self._refresh_csbc_anchor(cur_frame, frame_idx, cur_var_q8=cur_raw_var_q8)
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
                    self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, budget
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
                    self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, return_quality=True
                )
                self._frame_csbc_scan_evals += total_lags

            obs00_sym = int(obs[L, L])
            if is_clean_peak_sym and 0 < obs00_sym <= ((self.base_bs00_q8 * 3) >> 1):
                sh = 1 if self.csbc_updates == 1 else (2 if self.csbc_updates < 4 else 3)
                self.static_bias_table_q8[:] = self.static_bias_table_q8 + rrshift_arr(obs - self.static_bias_table_q8, sh)
                self._check_bs_s24_overflow()
                self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
                self._update_csbc_thresholds(self.base_bs00_q8)
                self.csbc_updates += 1
            else:
                self.csbc_rejected += 1

            self._refresh_csbc_anchor(cur_frame, frame_idx, cur_var_q8=cur_raw_var_q8)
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
                self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, budget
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
                self.anchor_feat, cur_frame, self.anchor_bg, self.cur_bg_level, return_quality=True
            )
            self._frame_csbc_scan_evals += total_lags

        obs00 = int(obs[L, L])
        b00 = max(1, int(self.static_bias_table_q8[L, L]))
        if (not is_clean_peak_sym) or obs00 < (b00 >> 1) or obs00 > ((b00 * 3) >> 1):
            self.csbc_rejected += 1
        else:
            lim = max(256, b00 >> 3)
            diff = np.clip(obs - self.static_bias_table_q8, -lim, lim)
            self.static_bias_table_q8[:] = self.static_bias_table_q8 + rrshift_arr(diff, self.csbc_adapt_shift)
            self._check_bs_s24_overflow()
            self.base_bs00_q8 = max(1, int(self.static_bias_table_q8[L, L]))
            if self.ae_scalar_mode == 'none':
                self._update_csbc_thresholds(self.base_bs00_q8)
            self.csbc_updates += 1

        # 無論通過或拒收皆刷新錨點並清空分時緩衝區，防止永久鎖死在髒錨點
        self._refresh_csbc_anchor(cur_frame, frame_idx, cur_var_q8=cur_raw_var_q8)
        return False

    def _check_auto_surface_switch(self, raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
        """
        Stage D 多材質共存自動切換 FSM (Schmitt Trigger 遲滯雙門檻 + surface_debounce 幀防抖)
        回傳 True 表示本幀觸發材質切換並重建參考幀 (保持 global_x_q8/global_y_q8 連續)。
        """
        if self.surface_mode != 'auto':
            return False

        if self.active_surface == 'glass':
            ab = (np.abs(cur_frame) >= 16)
            fh, fw = ab.shape
            min_q = min(
                int(np.sum(ab[:fh // 2, :fw // 2])),
                int(np.sum(ab[:fh // 2, fw // 2:])),
                int(np.sum(ab[fh // 2:, :fw // 2])),
                int(np.sum(ab[fh // 2:, fw // 2:])),
            )
            want_desk = (cur_raw_var_q8 > self.desk_enter_var_q8) and (min_q >= self.desk_enter_min_quad_act)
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
                if self.online_csbc_mode == 'zero_anchor_cold':
                    if not self.bs_valid:
                        self._init_calib_ref_var_q8 = self.eval_cov_fixed_q8(new_ref, new_ref, 0, 0, apply_csbc=False)
                        self.csbc_state = 'INIT_CALIB'
                    else:
                        self.csbc_state = 'TL_ADAPT'
                elif self.online_csbc_mode != 'off':
                    self._refresh_csbc_anchor(new_ref, frame_idx)
                return True
        return False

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
        if self.ae_scalar_mode == 'raw_sum' or self.online_csbc_mode != 'off':
            self.cur_bg_level = compute_bg_level_int(raw_frame)
        sat_before = self.fp_stats['sat_pixels']
        cur_frame = self.preprocess_frame_int(raw_frame)
        frame_sat_cnt = self.fp_stats['sat_pixels'] - sat_before

        if self.ref_frame is None:
            self.ref_frame = cur_frame
            self.ref_idx = frame_idx
            self.ref_bg_level = self.cur_bg_level
            if (
                self.static_bias_table_q8 is not None
                and self.online_csbc_mode not in ('cold', 'zero_anchor_cold')
                and self.bg_cal_level <= 0
                and self.cur_bg_level > 0
            ):
                self.bg_cal_level = self.cur_bg_level
            if self.online_csbc_mode == 'zero_anchor_cold':
                if not self.bs_valid:
                    self._init_calib_ref_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            elif self.online_csbc_mode != 'off':
                self._refresh_csbc_anchor(cur_frame, frame_idx)
            return {
                'frame': frame_idx,
                'est_x': self.out_global_x_q8 / 256.0,
                'est_y': self.out_global_y_q8 / 256.0,
                'est_dx': 0.0,
                'est_dy': 0.0,
                'pred_x': self.global_x_q8 / 256.0,
                'pred_y': self.global_y_q8 / 256.0,
                'score': 0,
                'squal': 0.0,
                'ref_idx': self.ref_idx,
                'int_peak': None,
                'kf_updated': False,
            }

        # 方案 B (zero_anchor_cold) 階段一：在玻璃模式且 bs_valid == False 時借用 ref_frame 建初始表
        if (
            self.online_csbc_mode == 'zero_anchor_cold'
            and self.static_bias_table_q8 is not None
            and (not self.bs_valid)
        ):
            cur_raw_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            # 先檢核 Stage D 表面切換：若放在滑鼠墊上開機，立即切入 desk 模式 0 延遲追蹤
            if not self._check_auto_surface_switch(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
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

        # 方案 A (cold) 第 1 筆暖機空窗 (B_S == 0 且 K > 0)：跳過無效的 B_S=0 主搜尋，將完整 14 點/幀預算給第 1 筆分時掃描 (6 幀完成)
        if (
            self.online_csbc_mode == 'cold'
            and self.static_bias_table_q8 is not None
            and self.csbc_updates == 0
            and self.csbc_scan_lags_per_frame > 0
        ):
            cur_raw_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False)
            kf_upd = False
            if not self._check_auto_surface_switch(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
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

        # AE 純量連動：每幀僅算 1 次 (0 通用除法，複用 xdivision2_round)，不再塞進 eval_cov_fixed_q8 迴圈
        if self.ae_scalar_mode == 'raw_sum' and self.bg_cal_level > 0 and self.base_bs00_q8 > 0 and self.cur_bg_level > 0:
            rc = compute_ratio_q8_fixed(self.cur_bg_level, self.bg_cal_level)
            sc_self_q8 = max(64, min(1024, rrshift(rc * rc, 8)))
            self._update_csbc_thresholds(rrshift(self.base_bs00_q8 * sc_self_q8, 8))
            if self.ref_bg_level > 0:
                rr = compute_ratio_q8_fixed(self.ref_bg_level, self.bg_cal_level)
                ae_scale_q8 = max(64, min(1024, rrshift(rr * rc, 8)))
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
        px = rrshift(pred_x_q8, 8)
        py = rrshift(pred_y_q8, 8)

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
                    sharp_margin = 9 * b_sc - sum9
                    sharp_req = (b_sc * self.coast_sharp_thd_q8) >> 5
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

            dist2_q16 = self.last_dx_q8 * self.last_dx_q8 + self.last_dy_q8 * self.last_dy_q8
            if (dist2_q16 >= self.kf_d2_q16 and cur_var_q8 >= self.th_kf_var_q8) or (dist2_q16 >= self.max_d2_q16):
                self.ref_frame = cur_frame
                self.ref_idx = frame_idx
                self.ref_bg_level = self.cur_bg_level
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.stats['keyframe_updates'] += 1
                kf_updated = True

            # Stage D 多材質切換檢核; 若未切換再執行 Stage C 線上 CSBC 更新 (含單幀總運算 <= 14 Backpressure)
            rem_scan_budget = max(0, 14 - (side * side + self._frame_recenter_evals))
            if self._check_auto_surface_switch(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
                kf_updated = True
            elif self._update_online_csbc_fsm(
                cur_frame, frame_idx, fdx_q8, fdy_q8, is_coasting,
                raw_energy_ok=raw_energy_ok, tl_ref_frame=tl_ref_frame, tl_ref_bg=tl_ref_bg, tl_ref_idx=tl_ref_idx,
                cur_raw_var_q8=cur_raw_var_q8, max_scan_budget=rem_scan_budget
            ):
                kf_updated = True
        else:
            # 非 CSBC 路徑 (如 4-bit Corner3x3 滑鼠墊): 0 乘法/0 除法協方差匹配
            squal_q8, sq_ovf = compute_squal_laplacian_int(cur_frame, return_ovf=True)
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

            dist2_q16 = self.last_dx_q8 * self.last_dx_q8 + self.last_dy_q8 * self.last_dy_q8
            # 4-bit feat_shift=2 下 SQUAL 以等價尺度換算後常遠高於 5，仍保留低紋理保護
            if (dist2_q16 >= self.kf_d2_q16 and squal_int >= 1) or (dist2_q16 >= self.max_d2_q16):
                self.ref_frame = cur_frame
                self.ref_idx = frame_idx
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.stats['keyframe_updates'] += 1
                kf_updated = True

            if self._check_auto_surface_switch(raw_frame, cur_frame, frame_idx, cur_raw_var_q8, frame_sat_cnt):
                kf_updated = True

        # 統計單幀相關引擎峰值負載 (主搜尋 (2r+1)^2 點 + Recenter 實算 3~5 點 + 線上 CSBC 掃描 lag 數；
        # 註：cur_raw_var_q8 於 RTL 採濾波寫回 On-the-fly 累加，不佔相關引擎週期)
        frame_corr_evals = (side * side) + self._frame_recenter_evals + self._frame_csbc_scan_evals
        if frame_corr_evals > self.max_corr_evals_per_frame:
            self.max_corr_evals_per_frame = frame_corr_evals
        if frame_corr_evals > self.max_steady_corr_evals_per_frame:
            self.max_steady_corr_evals_per_frame = frame_corr_evals

        # 輸出後處理 (OptNavi Jitter Suppression + Hysteresis; 預設關閉時 out==raw 完全位元相等)
        out_dx_q8, out_dy_q8 = self.post_proc.process(fdx_q8, fdy_q8, self.vx_q8, self.vy_q8)
        self.out_global_x_q8 += out_dx_q8
        self.out_global_y_q8 += out_dy_q8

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
            'max_mul_acc': self.fp_stats['max_mul_acc'],
            'max_subpel_det': self.fp_stats['max_subpel_det'],
            'subpel_fallback_1d_count': self.fp_stats['subpel_fallback_1d_count'],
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
        }
