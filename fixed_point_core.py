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

import numpy as np


# OptNavi::xCreateCorNorRatioTable 概念改良：Rounded Q16 1D 面積倒數 LUT
# 對 36x36 影像，只需 i=1..36 共 36 個項目 (i>=8 最大值為 8192，14-bit unsigned 可存於 72B ROM)
INV_Q16 = [0] + [((1 << 16) + (i >> 1)) // i for i in range(1, 65)]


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


def corner3x3_int(raw_frame, shift_bits=2, feat_bits=4, flat_bias=2):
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
    # S16 檢查 [-32768, +32767]
    ovf_cnt = int(np.sum((out > 32767) | (out < -32768)))

    q = rrshift_arr(out, shift_bits)
    lim = (1 << (feat_bits - 1)) - 1
    sat_cnt = int(np.sum((q > lim) | (q < -lim)))
    q_clip = np.clip(q, -lim, lim).astype(np.int32)
    return q_clip, sat_cnt, int(q_clip.size), max_acc, ovf_cnt


def compute_squal_laplacian_int(feat_int):
    """純整數 3x3 Laplacian 變異數計算 (用於非 CSBC 模式 SQUAL，不依賴浮點數)"""
    x = np.asarray(feat_int, dtype=np.int32)
    h, w = x.shape
    if h < 4 or w < 4:
        return 0
    lap = (x[1:h - 1, 1:w - 1] << 2) - x[0:h - 2, 1:w - 1] - x[2:h, 1:w - 1] - x[1:h - 1, 0:w - 2] - x[1:h - 1, 2:w]
    lh, lw = lap.shape
    iw, ih = INV_Q16[lw], INV_Q16[lh]
    sum_l = int(np.sum(lap))
    sum_l2 = int(np.sum(lap * lap))
    avg_l2 = rrshift(rrshift(sum_l2 * iw, 12) * ih, 12)
    avg_l = rrshift(rrshift(sum_l * iw, 12) * ih, 12)
    return max(0, avg_l2 - rrshift(avg_l * avg_l, 8))  # Q.8 format


def subpel_parabolic_2d_fixed(patch_int, subpel_bit=5):
    """
    全整數 2D 橢圓拋物面最小平方法次像素峰值求解 (0 通用除法器, S40 中間乘積 -> xDivision2 3 cycles):
      z(x,y) coeff 全部同乘 12 以免除以 6/4，對稱比值不變：
        a1 = 2 * sum(z[:,2] - z[:,0])
        a2 = 2 * sum(z[2,:] - z[0,:])
        a3 = 2 * sum(z[:,2] + z[:,0] - 2*z[:,1])
        a4 = 2 * sum(z[2,:] + z[0,:] - 2*z[1,:])
        a5 = 3 * (z[2,2] - z[2,0] - z[0,2] + z[0,0])
    回傳: (dx_q, dy_q, used_fallback_1d)  單位為 Q.subpel_bit (subpel_bit=5 即 1/32 px)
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

    det = 4 * a3 * a4 - a5 * a5
    lim = 1 << (subpel_bit - 1)  # ±0.5 px in Q.subpel_bit

    if det <= 0 or a3 >= 0 or a4 >= 0:
        # 單軸平坦或鞍點時，安全退回具凹向保護的 1D 拋物線 (使用 xdivision2_round)
        def _p1d(s1, s2, s3):
            den = 2 * (2 * int(s2) - int(s1) - int(s3))
            if den <= 0:
                return 0
            num = int(s3) - int(s1)
            v = xdivision2_round(num, den, out_frac_bit=subpel_bit)
            return max(-lim, min(lim, v))

        return _p1d(z[1, 0], z[1, 1], z[1, 2]), _p1d(z[0, 1], z[1, 1], z[2, 1]), True

    num_x = -2 * a4 * a1 + a5 * a2
    num_y = -2 * a3 * a2 + a5 * a1
    dx_q = xdivision2_round(num_x, det, out_frac_bit=subpel_bit)
    dy_q = xdivision2_round(num_y, det, out_frac_bit=subpel_bit)
    return max(-lim, min(lim, dx_q)), max(-lim, min(lim, dy_q)), False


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
                 static_bias_table_q8=None):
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

        self.static_bias_table_q8 = static_bias_table_q8
        if static_bias_table_q8 is not None:
            self.csbc_max_lag = (static_bias_table_q8.shape[0] - 1) // 2
            self.csbc_bs00_q8 = max(1, int(static_bias_table_q8[self.csbc_max_lag, self.csbc_max_lag]))
        else:
            self.csbc_max_lag = 0
            self.csbc_bs00_q8 = 0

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
        self.th_coast_sc_q8 = (self.csbc_bs00_q8 * 13) >> 8   # ~ 0.05 * bs00
        self.th_coast_var_q8 = (self.csbc_bs00_q8 * 8) >> 8   # ~ 0.03 * bs00
        self.th_kf_var_q8 = (self.csbc_bs00_q8 * 20) >> 8     # ~ 0.08 * bs00
        self.squal_th_int = int(round(float(squal_th)))

        self.ref_frame = None
        self.ref_idx = -1
        self.last_dx_q8 = 0
        self.last_dy_q8 = 0
        self.global_x_q8 = 0
        self.global_y_q8 = 0
        self.vx_q8 = 0
        self.vy_q8 = 0
        self.consec_coast = 0

        self.stats = {
            'frames': 0,
            'coast_frames': 0,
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
            'subpel_fallback_1d_count': 0,
        }

    def preprocess_frame_int(self, raw_frame):
        """純整數前處理 (CSD 3x7 或 Corner 3x3)，並統計飽和點數與峰值累加位寬"""
        if self.use_corner_filter and not self.use_bandpass_filter:
            feat, sat_c, tot_p, m_acc, ovf = corner3x3_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits, flat_bias=self.corner_flat_bias
            )
        elif self.use_bandpass_filter and self.bandpass_type in ('bandpass3x7', 'none'):
            feat, sat_c, tot_p, m_acc, ovf = csd_bandpass3x7_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
            )
        else:
            # fallback 3x7 CSD if unknown bandpass passed in fixed mode
            feat, sat_c, tot_p, m_acc, ovf = csd_bandpass3x7_int(
                raw_frame, shift_bits=self.feat_shift, feat_bits=self.feat_bits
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
                cov_q8 -= int(self.static_bias_table_q8[uy + L, ux + L])
        return cov_q8

    @staticmethod
    def calibrate_csbc_table_fixed(raw_loader_fn, total_frames, preprocess_int_fn,
                                   max_lag=4, zero_mean_cov=True):
        """
        純整數線上/跨幀 CSBC 靜態偏置表校準 (輸出 int32 中心對稱 Q.8 表，共 41 個對稱純量)
        """
        lag_f = max(60, total_frames // 10)
        if total_frames <= lag_f + 5:
            lag_f = max(1, total_frames // 3)
        step = max(1, (total_frames - lag_f) // 100)

        def _collect(min_sad):
            samp = {(dy, dx): [] for dy in range(-max_lag, max_lag + 1) for dx in range(-max_lag, max_lag + 1)}
            cnt = 0
            for idx in range(0, max(1, total_frames - lag_f), step):
                fa = raw_loader_fn(idx)
                fb = raw_loader_fn(idx + lag_f)
                if fa is None or fb is None:
                    continue
                if int(np.mean(np.abs(fa.astype(np.int32) - fb.astype(np.int32)))) < min_sad:
                    continue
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
            return samp, cnt

        samples, pair_cnt = _collect(min_sad=1)
        if pair_cnt < 10:
            samples, pair_cnt = _collect(min_sad=0)

        bs_q8 = np.zeros((2 * max_lag + 1, 2 * max_lag + 1), dtype=np.int32)
        for dy in range(-max_lag, max_lag + 1):
            for dx in range(-max_lag, max_lag + 1):
                vals = samples[(dy, dx)]
                if vals:
                    vals_sorted = sorted(vals)
                    mid = len(vals_sorted) // 2
                    bs_q8[dy + max_lag, dx + max_lag] = int(vals_sorted[mid])
        bs_q8 = rrshift_arr(bs_q8 + bs_q8[::-1, ::-1], 1).astype(np.int32)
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

    def _compute_subpixel(self, patch_int):
        if self.subpixel_mode == 'optnavi_3x3':
            dx_q, dy_q, _ = subpel_optnavi_3x3_fixed(patch_int, subpel_bit=self.subpel_bit)
            return dx_q, dy_q
        dx_q, dy_q, fb1d = subpel_parabolic_2d_fixed(patch_int, subpel_bit=self.subpel_bit)
        if fb1d:
            self.fp_stats['subpel_fallback_1d_count'] += 1
        return dx_q, dy_q

    def step(self, raw_frame, frame_idx):
        """單幀 Bit-True 純定點數追蹤主迴圈 (內部無任何浮點運算)"""
        self.stats['frames'] += 1
        cur_frame = self.preprocess_frame_int(raw_frame)

        if self.ref_frame is None:
            self.ref_frame = cur_frame
            self.ref_idx = frame_idx
            return {
                'frame': frame_idx,
                'est_x': 0.0,
                'est_y': 0.0,
                'est_dx': 0.0,
                'est_dy': 0.0,
                'pred_x': 0.0,
                'pred_y': 0.0,
                'score': 0,
                'squal': 0.0,
                'ref_idx': self.ref_idx,
                'int_peak': None,
                'kf_updated': False,
            }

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

        if self.static_bias_table_q8 is not None:
            cur_var_q8 = self.eval_cov_fixed_q8(cur_frame, cur_frame, 0, 0, apply_csbc=False) - self.csbc_bs00_q8
            squal_int = max(0, (cur_var_q8 * 25) >> 8)

            if best_score < self.th_coast_sc_q8 or cur_var_q8 < self.th_coast_var_q8:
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
                            patch[dy2 + 1, dx2 + 1] = self.eval_cov_fixed_q8(
                                self.ref_frame, cur_frame, dx_int + dx2, dy_int + dy2, apply_csbc=True
                            )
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

            dist2_q16 = self.last_dx_q8 * self.last_dx_q8 + self.last_dy_q8 * self.last_dy_q8
            if (dist2_q16 >= self.kf_d2_q16 and cur_var_q8 >= self.th_kf_var_q8) or (dist2_q16 >= self.max_d2_q16):
                self.ref_frame = cur_frame
                self.ref_idx = frame_idx
                self.last_dx_q8 = 0
                self.last_dy_q8 = 0
                self.stats['keyframe_updates'] += 1
                kf_updated = True
        else:
            # 非 CSBC 路徑 (如 4-bit Corner3x3 滑鼠墊): 0 乘法/0 除法協方差匹配
            squal_q8 = compute_squal_laplacian_int(cur_frame)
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
                sx_q5, sy_q5 = self._compute_subpixel(patch)
            else:
                sx_q5, sy_q5 = 0, 0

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

        # 僅於輸出界面轉回浮點 (Q.8 / 256.0)，內部狀態與次一步計算完全不受浮點數影響
        inv256 = 1.0 / 256.0
        return {
            'frame': frame_idx,
            'est_x': self.global_x_q8 * inv256,
            'est_y': self.global_y_q8 * inv256,
            'est_dx': fdx_q8 * inv256,
            'est_dy': fdy_q8 * inv256,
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
            'subpel_fallback_1d_count': self.fp_stats['subpel_fallback_1d_count'],
        }
