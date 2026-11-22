# -*- coding: utf-8 -*-
"""
separate_voice.py — 封装 mediakit-cli audio separate-voice：提交→轮询→下载→16k mono。

替代每首手写的 dl_voice.py：提交云端人声分离任务，轮询至终态，下载 voice_audio_url，
ffmpeg 转 16k mono wav，并写 sep_result.json（task_id/url/duration/status）。

用法：
  python separate_voice.py --audio song.mp3 --scene Music --out-wav voice_16k.wav
  # --scene: Music(音乐)/Audio(通用)/Drama(短剧三轨)/Narrate(口播三轨)
  # --cli  显式指定 mediakit-cli 路径；缺省在 PATH 与常见 dlcs 目录中自动查找
"""
import argparse, json, os, subprocess, time, urllib.request
from shutil import which

CANDIDATE_CLI_DIRS = [
    r"C:\Users\Administrator\AppData\Local\Doubao\User Data\Default\sandbox_envs_dir\envs",
]


def find_cli(explicit=None):
    if explicit and os.path.exists(explicit):
        return explicit
    p = which("mediakit-cli")
    if p:
        return p
    for root in CANDIDATE_CLI_DIRS:
        if not os.path.isdir(root):
            continue
        for dirpath, _, files in os.walk(root):
            for f in files:
                if f.lower() == "mediakit-cli.exe":
                    return os.path.join(dirpath, f)
    raise SystemExit("未找到 mediakit-cli，请用 --cli 指定路径")


def run_cli(cli, args, timeout=120):
    r = subprocess.run([cli] + args, capture_output=True, text=True,
                        encoding="utf-8", timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("mediakit-cli 失败: " + (r.stderr or r.stdout)[-600:])
    return json.loads(r.stdout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--scene", default="Music", choices=["Audio", "Music", "Drama", "Narrate"])
    ap.add_argument("--out-wav", required=True, help="16k mono 输出 wav 路径")
    ap.add_argument("--cli", default="")
    ap.add_argument("--poll-interval", type=int, default=5)
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()

    cli = find_cli(args.cli or None)
    audio_abs = os.path.abspath(args.audio)
    print("提交人声分离 scene=%s ..." % args.scene)
    sub = run_cli(cli, ["audio", "separate-voice", "--audio-url", audio_abs,
                        "--scene", args.scene, "--output-format", "wav"])
    task_id = sub.get("task_id")
    if not task_id:
        raise RuntimeError("提交未返回 task_id: " + json.dumps(sub, ensure_ascii=False))
    print("task_id", task_id)

    deadline = time.time() + args.timeout
    res = None
    fails = 0
    while time.time() < deadline:
        try:
            q = run_cli(cli, ["shared", "query-task", "--task-id", task_id])
        except RuntimeError as e:
            # 瞬时网关超时/接口抖动：任务已提交，继续轮询，不重提
            fails += 1
            if fails >= 8:
                raise RuntimeError("轮询连续失败 %d 次: %s" % (fails, e))
            print("轮询瞬时失败(%d/8)，继续等待: %s" % (fails, str(e)[:120]))
            time.sleep(args.poll_interval)
            continue
        fails = 0
        # 云端 body 内带 error/success:false（如 Gateway Timeout）也按瞬时处理
        if isinstance(q, dict) and (q.get("error") or q.get("success") is False):
            print("轮询返回瞬时错误，继续等待: " + json.dumps(q.get("error") or q, ensure_ascii=False)[:160])
            time.sleep(args.poll_interval)
            continue
        st = q.get("status")
        if st == "completed":
            res = q
            break
        if st in ("failed", "error", "cancelled"):
            raise RuntimeError("分离任务终态异常: " + json.dumps(q, ensure_ascii=False))
        time.sleep(args.poll_interval)
    if res is None:
        raise SystemExit("轮询超时 %ds" % args.timeout)

    voice_url = res.get("voice_audio_url")
    if not voice_url:
        raise RuntimeError("完成但无 voice_audio_url: " + json.dumps(res, ensure_ascii=False))

    raw = args.out_wav + ".raw.wav"
    urllib.request.urlretrieve(voice_url, raw)
    ff = which("ffmpeg") or r"C:\Users\Administrator\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe"
    subprocess.run([ff, "-y", "-v", "error", "-i", raw, "-ac", "1", "-ar", "16000",
                    args.out_wav], check=True)
    os.remove(raw)

    sep = {k: res.get(k) for k in ("background_audio_url", "duration", "request_id",
                                   "status", "task_id", "task_type", "usage")}
    sep["voice_audio_url"] = voice_url
    out_dir = os.path.dirname(args.out_wav) or "."
    json.dump(sep, open(os.path.join(out_dir, "sep_result.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print("已下载并转 16k mono:", args.out_wav)


if __name__ == "__main__":
    main()
