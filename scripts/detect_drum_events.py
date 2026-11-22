# -*- coding: utf-8 -*-
"""
detect_drum_events.py — 基于真实音频反推鼓组/起音事件（不编造，全部可复现）。

管线：
  1) 输入 demucs(htdemucs) 分离出的鼓轨 drums.wav（真实鼓来源，去除人声/旋律乐器）；
  2) librosa 计算 onset 强度包络并做离散峰值检测（onset_detect, delta）；
  3) 以 ~161.5 BPM 倍速网格做节奏门限，只保留贴合网格（容差内）的事件；
  4) 对每个事件取频谱特征[低频占比/中频占比/高频占比/质心/平坦度]，KMeans 4 类，
     按特征物理含义映射 kick / snare / hihat / other；
  5) 置信度 = onset 强度分位 + 网格贴合 + 类型典型性 的综合，附方法与局限。

说明：这是数据驱动的启发式反推，不是分轨鼓转录的逐音真值；other 为不满足三类
典型频谱的打击（可能含 tom/打击乐/弱奏/分离残留），不强行归类。
"""
import argparse, json
import numpy as np, librosa
from sklearn.preprocessing import StandardScaler
from sklearn.cluster import KMeans

def detect(drum_path, delta=0.3, grid_tol=0.09, sr=22050, hop=512,
           lock_bpm=None, lock_first=None):
    y, sr = librosa.load(drum_path, sr=sr, mono=True)
    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    # 节拍网格：给 --bpm/--first 用锁定网格；否则 librosa 自动 beat_track（原行为）
    if lock_bpm:
        beat = 60.0 / lock_bpm
        bt = np.arange(lock_first or 0.0, len(y) / sr, beat)
        grid = np.sort(np.concatenate([bt, (bt[:-1] + bt[1:]) / 2]))
        tempo = lock_bpm
    else:
        _, bf = librosa.beat.beat_track(y=y, sr=sr, hop_length=hop)
        bt = librosa.frames_to_time(bf, sr=sr, hop_length=hop)
        grid = np.sort(np.concatenate([bt, (bt[:-1] + bt[1:]) / 2]))
        tempo = float(librosa.feature.tempo(y=y, sr=sr)[0])
    # 离散 onset
    fr = librosa.onset.onset_detect(y=y, sr=sr, onset_envelope=oenv,
                                    hop_length=hop, delta=delta)
    tt = librosa.frames_to_time(fr, sr=sr, hop_length=hop)
    # 网格门限
    gidx = np.array([int(np.argmin(np.abs(grid - t))) for t in tt])
    goff = np.array([tt[i] - grid[gidx[i]] for i in range(len(tt))])
    keep = np.abs(goff) <= grid_tol
    fr, tt, gidx, goff = fr[keep], tt[keep], gidx[keep], goff[keep]
    # 频谱特征
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
    fq = librosa.fft_frequencies(sr=sr, n_fft=1024)
    bm = lambda lo, hi: (fq >= lo) & (fq < hi)
    mk, ms, mh = bm(20, 110), bm(120, 400), bm(6000, 16000)
    cent = librosa.feature.spectral_centroid(S=S, sr=sr)[0]
    flat = librosa.feature.spectral_flatness(S=S)[0]
    X, dists = [], []
    for f in fr:
        a, b = max(0, f - 1), min(S.shape[1], f + 3)
        seg = S[:, a:b].mean(1) + 1e-9; tot = seg.sum()
        X.append([seg[mk].sum() / tot, seg[ms].sum() / tot, seg[mh].sum() / tot,
                  cent[a:b].mean() / sr, flat[a:b].mean()])
    X = np.array(X)
    Xs = StandardScaler().fit_transform(X)
    n_cl = min(4, len(Xs))
    if n_cl >= 2:
        km = KMeans(n_cl, n_init=10, random_state=0).fit(Xs)
        lab = km.labels_
        cdist = np.min(np.abs(
            Xs[:, None, :] - km.cluster_centers_[None, :, :]).sum(2), axis=1)
        mean = {c: X[lab == c].mean(0) for c in range(n_cl)}
        hi_c = max(mean, key=lambda c: mean[c][4])
        kick_c = max((c for c in mean if c != hi_c), key=lambda c: mean[c][0])
        sn_c = max((c for c in mean if c not in (hi_c, kick_c)), key=lambda c: mean[c][3])
        rest = [c for c in mean if c not in (hi_c, kick_c, sn_c)]
        ot_c = rest[0] if rest else next(c for c in mean if c not in (hi_c, kick_c, sn_c))
        name = {kick_c: "kick", sn_c: "snare", hi_c: "hihat", ot_c: "other"}
    else:
        # 样本极少：按频谱带能量逐条归类，不做聚类
        lab = np.zeros(len(Xs), dtype=int)
        cdist = np.zeros(len(Xs))
        name = {}
        for i, row in enumerate(X):
            low, mid, hi = row[0], row[1], row[2]
            if hi >= max(low, mid) and hi > 0.35:
                name[i] = "hihat"
            elif low >= mid and low > 0.35:
                name[i] = "kick"
            elif mid >= low and mid > 0.3:
                name[i] = "snare"
            else:
                name[i] = "other"
        # 兼容下方按 lab 取 c 的写法：逐条直接给类型
        def _type_of(i): return name[i]
    # 置信度
    s_rank = oenv[fr] / (np.percentile(oenv, 99) or 1)
    typ_pen = {c: (0.0 if c == ot_c else 0.08) for c in range(4)}
    events = []
    for i in range(len(tt)):
        c = lab[i]
        etype = name[c] if n_cl >= 2 else _type_of(i)
        gpart = 0.1 * (1 - abs(goff[i]) / grid_tol)
        conf = 0.45 + 0.27 * min(s_rank[i], 1) + gpart + (0.0 if etype == "other" else 0.08) - 0.05 * min(cdist[i], 2)
        events.append({
            "time": round(float(tt[i]), 4),
            "type": etype,
            "confidence": round(float(min(conf, 0.97)), 2),
            "strength": round(float(oenv[fr[i]]), 3),
            "beat_index": int(gidx[i]),
            "grid_offset": round(float(goff[i]), 4),
        })
    events.sort(key=lambda e: e["time"])
    from collections import Counter
    meta = {
        "method": "demucs(htdemucs) drum stem + librosa onset_detect + spectral-feature KMeans(4)",
        "source_track": "drums.wav",
        "detected_tempo_bpm": round(tempo * 2 if tempo < 100 else tempo, 2),
        "onset_delta": delta, "grid_tolerance_sec": grid_tol,
        "event_count": len(events),
        "type_counts": dict(Counter(e["type"] for e in events)),
        "confidence_model": "0.45 base + onset-strength rank + grid alignment + type typicality",
        "limitations": "启发式反推非逐音真值；other 含 tom/打击乐/弱奏/分离残留；可能漏弱音；"
                       "实测 tempo 见 detected_tempo_bpm，若与节拍分析不一致以本检测为准。",
    }
    return events, meta

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--drum", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--delta", type=float, default=0.3)
    ap.add_argument("--grid-tol", type=float, default=0.09)
    ap.add_argument("--bpm", type=float, default=None, help="锁定 BPM（配合 --first）；缺省 librosa 自动")
    ap.add_argument("--first", type=float, default=None, help="锁定首拍/下拍秒")
    args = ap.parse_args()
    events, meta = detect(args.drum, args.delta, args.grid_tol,
                          lock_bpm=args.bpm, lock_first=args.first)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    print("前 10 事件:")
    for e in events[:10]:
        print("  %.3f %-6s conf %.2f off %+.3f" %
              (e["time"], e["type"], e["confidence"], e["grid_offset"]))
    if args.out:
        json.dump({"detection_meta": meta, "drum_events": events},
                  open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print("已写", args.out)
