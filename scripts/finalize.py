# -*- coding: utf-8 -*-
"""
finalize.py — 鼓点并入 manifest、写 SRT/LRC、生成分段清单、打包 zip（通用收尾）。

替代每首手写的 finalizeXX.py 与硬编码路径的 merge_drum_manifest.py：
- 把 drum_events.json 并入 cuts_manifest（全局 drum_events + drum_detection，段内 local 视图）；
- 校验归属数量一致；
- 由原始 SRT 重写歌词时间轴 .srt / .lrc；
- 生成人读分段清单 md（段表 + 切点 dB 核验表 + --notes 说明）；
- 打包 mp3 + manifest 为 zip。

用法：
  python finalize.py --manifest out/cuts_manifest.json --drum drum_events.json \
      --srt song.srt --out-dir out --title "歌名" --notes notes.md \
      --zip "歌名_H3分段_N段_不切歌词.zip"
"""
import argparse, json, os, zipfile, sys
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cut_by_lyrics import parse_srt, hms


def ts(t):
    t = max(0.0, t)
    h = int(t // 3600); m = int((t % 3600) // 60); sec = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    if ms == 1000:
        ms = 0; sec += 1
    return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--drum", required=True)
    ap.add_argument("--srt", required=True)
    ap.add_argument("--out-dir", required=True, help="分段 mp3/manifest 所在目录")
    ap.add_argument("--title", default="")
    ap.add_argument("--notes", default="", help="清单说明 md 文件（原样追加）")
    ap.add_argument("--zip", dest="zip_path", default="")
    ap.add_argument("--srt-out", default="")
    ap.add_argument("--lrc-out", default="")
    args = ap.parse_args()

    man = json.load(open(args.manifest, encoding="utf-8"))
    drum = json.load(open(args.drum, encoding="utf-8"))
    dmeta, events = drum["detection_meta"], drum["drum_events"]
    man["drum_detection"] = dmeta
    man["drum_events"] = events

    segs = man["segments"]
    assigned = 0
    for i, seg in enumerate(segs):
        s0, s1 = float(seg["start"]), float(seg["end"])
        last = i == len(segs) - 1
        loc = []
        for e in events:
            if (s0 <= e["time"] < s1) or (last and e["time"] == s1):
                ee = dict(e); ee["local"] = round(e["time"] - s0, 4)
                loc.append(ee)
        seg["drum_events"] = loc
        assigned += len(loc)
    assert assigned == len(events), "鼓点归属 %d/%d 不一致" % (assigned, len(events))

    json.dump(man, open(args.manifest, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    # SRT / LRC（原文不改字）
    ly = parse_srt(args.srt)
    srt_out = args.srt_out or str(Path(args.out_dir) / "歌词时间轴.srt")
    lrc_out = args.lrc_out or str(Path(args.out_dir) / "歌词时间轴.lrc")
    Path(srt_out).write_text(
        "\n".join("%d\n%s --> %s\n%s\n" % (i + 1, ts(r[0]), ts(r[1]), r[2])
                  for i, r in enumerate(ly)), encoding="utf-8")
    lrc = ["[ti:%s]" % args.title, "[la:zh]",
           "[length:%02d:%05.2f]" % (int(man["meta"]["total_duration"] // 60),
                                     man["meta"]["total_duration"] % 60)]
    for s, e, tx in ly:
        lrc.append("[%02d:%05.2f]%s" % (int(s // 60), s - 60 * int(s // 60), tx))
    Path(lrc_out).write_text("\n".join(lrc) + "\n", encoding="utf-8")

    # 清单
    mn = man["meta"]
    lens = [s["length"] for s in segs]
    lines = ["# %s · H3 分段清单" % args.title, "",
             "总长 %.3fs｜%d 段｜%.2f–%.2fs｜切词 0｜%d 句全部完整｜BPM %.2f（beat %.4f，首拍 %.4f）"
             % (mn["total_duration"], len(segs), min(lens), max(lens), len(ly),
                mn["bpm"], mn["beat_sec"], mn["first_downbeat_sec"]),
             "",
             "| 段 | 区间(原曲) | 时长 | 拍点 | 鼓点 | 段内唱句 |",
             "|---:|---|---:|---:|---:|---|"]
    for s in segs:
        st, en = s["start"], s["end"]
        rng = "%d:%05.2f–%d:%05.2f" % (int(st // 60), st - 60 * int(st // 60),
                                      int(en // 60), en - 60 * int(en // 60))
        txt = " ／ ".join(s["lyrics"]) if s["lyrics"] else "（无唱句）"
        lines.append("| %d | %s | %.2fs | %d | %d | %s |" % (
            s["seg"], rng, s["length"], len(s["beats"]), len(s["drum_events"]), txt))

    audit = mn.get("cut_audit", [])
    if audit:
        lines += ["", "## 切点核验（人声轨 ±0.05s 实测）", "",
                  "| 切点(原曲s) | 人声 dB | 判定 |", "|---:|---:|:---:|"]
        for c in audit:
            tag = "浅(持续)" if c["shallow"] else "气口"
            lines.append("| %.3f | %.1f | %s |" % (c["cut"], c["db"], tag))

    if args.notes and os.path.exists(args.notes):
        lines += ["", "## 说明", ""] + Path(args.notes).read_text(encoding="utf-8").splitlines()

    md_out = str(Path(args.out_dir) / "分段清单.md")
    Path(md_out).write_text("\n".join(lines) + "\n", encoding="utf-8")

    # zip
    if args.zip_path:
        files = sorted([p for p in Path(args.out_dir).iterdir()
                        if p.suffix.lower() == ".mp3" or p.name == "cuts_manifest.json"])
        with zipfile.ZipFile(args.zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for p in files:
                z.write(p, p.name)
        print("zip:", args.zip_path, "%.0f KB" % (Path(args.zip_path).stat().st_size / 1024),
              len(files), "文件")
    print("鼓点 %d/%d 归属一致；SRT/LRC/清单已写" % (assigned, len(events)))


if __name__ == "__main__":
    main()
