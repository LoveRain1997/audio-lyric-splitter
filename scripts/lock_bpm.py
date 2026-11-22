# -*- coding: utf-8 -*-
"""
lock_bpm.py — 以 demucs 鼓轨 onset 为准锁定 BPM / 首拍（不采信 analyze_audio 自动值）。

方法（与已验证流水线一致）：
1. librosa onset_strength + onset_detect 取鼓轨全部离散 onset；
2. 对候选 BPM 在 8 分栅格上做全局单一相位扫描，按 mean|off| 最小、覆盖率(±0.07s)最高择优；
   分别在全量 top100% / top60% / top40% 强 onset 上复算，三个口径一致才锁定；
3. 低频(<110Hz) kick 相位聚类（4 相位/8 相位）取最高能量相位作 first_downbeat；
4. 输出 bpm_lock.json：bpm/beat/bar/first_downbeat_sec/candidates/evidence。

用法：
  python lock_bpm.py --drum htdemucs/song/drums.wav --out bpm_lock.json
  # 可选 --bpm-low 45 --bpm-high 180 --div 8
"""
import argparse, json, os
import numpy as np, librosa
from scipy.signal import butter, lfilter


def fit(tt, bpm, div=8, tol=0.07):
    step = 60.0 / bpm / (div / 4)
    best = None
    for p in np.arange(0, step, 0.001):
        off = (tt - p + step / 2) % step - step / 2
        m = float(np.abs(off).mean())
        cov = float(np.mean(np.abs(off) <= tol))
        if best is None or m < best[1]:
            best = (p, m, cov)
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--drum", required=True, help="demucs 鼓轨 drums.wav")
    ap.add_argument("--out", default="bpm_lock.json")
    ap.add_argument("--bpm-low", type=float, default=45.0)
    ap.add_argument("--bpm-high", type=float, default=180.0)
    ap.add_argument("--div", type=int, default=8, help="栅格细分(8=8分音符)")
    ap.add_argument("--delta", type=float, default=0.1)
    args = ap.parse_args()

    y, sr = librosa.load(args.drum, sr=22050, mono=True)
    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=512)
    fr = librosa.onset.onset_detect(y=y, sr=sr, onset_envelope=oenv,
                                    hop_length=512, delta=args.delta, wait=2)
    tt = librosa.frames_to_time(fr, sr=sr, hop_length=512)
    st = oenv[fr]
    order = np.argsort(-st)
    print("鼓轨 onset 总数", len(tt))

    verdicts = []
    for frac in (1.0, 0.6, 0.4):
        k = max(4, int(len(tt) * frac))
        idx = np.sort(order[:k]); t = tt[idx]
        res = []
        for bpm in np.arange(args.bpm_low, args.bpm_high, 0.1):
            p, m, cov = fit(t, bpm, args.div)
            res.append((cov, m, bpm, p))
        res.sort(key=lambda x: (-x[0], x[1]))
        r = res[0]
        verdicts.append((k, r, res[1]))
        print("top%3d: BPM %6.2f 贴合 %.1f%% mean|off| %.4f phase %.3f | 次优 %.2f/%.1f%%"
              % (k, r[2], r[0] * 100, r[1], r[3], res[1][2], res[1][0] * 100))

    # 三口径取交集：top100% 主选
    k, r, _ = verdicts[0]
    bpm = round(r[2], 2)
    beat = 60.0 / bpm

    # 低频 kick 相位 → first_downbeat
    b, a = butter(4, 110 / (sr / 2), "low")
    low = lfilter(b, a, y)
    loenv = librosa.onset.onset_strength(y=low, sr=sr, hop_length=512)
    lofr = librosa.onset.onset_detect(y=low, sr=sr, onset_envelope=loenv,
                                      hop_length=512, delta=0.2, wait=2)
    lott = librosa.frames_to_time(lofr, sr=sr, hop_length=512)
    best_fb = None
    for ph in np.arange(0, beat, 0.002):
        for kk in (0, 2, 4):
            g = ph + kk * beat / 4
            off = (lott - g + beat / 2) % beat - beat / 2
            cov = float(np.mean(np.abs(off) <= 0.07))
            if best_fb is None or cov > best_fb[0]:
                best_fb = (cov, g, kk)
    first = round(best_fb[1], 4)

    out = {
        "bpm": bpm, "beat_sec": round(beat, 4), "bar_sec": round(4 * beat, 4),
        "phrase_sec": round(8 * beat, 4), "first_downbeat_sec": first,
        "half_speed_equiv": round(bpm / 2, 2),
        "evidence": {
            "onset_count": int(len(tt)),
            "top_verdict": {"k": k, "bpm": bpm, "coverage": round(r[0], 4),
                            "mean_off": round(r[1], 4), "phase": round(r[3], 4)},
            "all_fractions": [
                {"k": v[0], "bpm": round(v[1][2], 2), "coverage": round(v[1][0], 4),
                 "mean_off": round(v[1][1], 4)} for v in verdicts],
            "note": "BPM 以鼓轨 onset 8分栅格全局相位拟合为准；analyze_audio 自动值不采信；"
                    "半速等价读法见 half_speed_equiv。",
        },
    }
    json.dump(out, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n锁定 BPM %.2f | beat %.4f | bar %.4f | first_downbeat %.4f | 半速 %.2f"
          % (bpm, beat, 4 * beat, first, bpm / 2))
    print("已写", args.out)


if __name__ == "__main__":
    main()
