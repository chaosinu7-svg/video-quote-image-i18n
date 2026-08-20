#!/usr/bin/env python3
"""把任意视频（外挂字幕 / 无字幕）取帧并绘制译文，拼成社交平台 3:4 长图。

与 native-subtitle-quote-image 的区别：那个保留原生烧录字幕、不翻译；
这个把字幕当数据取出来，交给 Agent 翻成任意语言，再由本脚本重绘。

取帧与拼版逻辑派生自 chengyi-ai/native-subtitle-quote-image (MIT, (c) 2026 程意)。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except ImportError:
    FFMPEG = shutil.which("ffmpeg")
    if not FFMPEG:
        sys.exit("找不到 ffmpeg；请安装 ffmpeg 或 imageio-ffmpeg")

# 按语言族排序的候选字体。第一个存在且能加载的胜出。
FONT_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/msyh.ttc",
]


def ffmpeg(args):
    return subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
    )


def grab_frame(path, seconds):
    """先快速跳转，再精确解码 3 秒，避免长 GOP 视频错帧。"""
    preseek = max(0.0, float(seconds) - 3.0)
    offset = float(seconds) - preseek
    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        ffmpeg([
            "-ss", f"{preseek:.3f}", "-i", str(path),
            "-ss", f"{offset:.3f}", "-frames:v", "1", tmp,
        ])
        if not os.path.exists(tmp) or os.path.getsize(tmp) == 0:
            raise SystemExit(f"取帧失败 @ {seconds:.2f}s")
        image = Image.open(tmp).convert("RGB")
        image.load()
        return image
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def parse_aspect(value):
    try:
        width, height = (float(x) for x in value.split(":"))
    except Exception as exc:
        raise argparse.ArgumentTypeError("比例必须写成 3:4 这样的格式") from exc
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("比例必须为正数")
    return width, height


def safe_title(value):
    cleaned = re.sub(r"[\\/:*?\"<>|\n\r]+", "_", str(value)).strip(" ._")
    return cleaned or "未命名"


def fit(image, size, vertical=0.5):
    return ImageOps.fit(
        image, size, method=Image.Resampling.LANCZOS, centering=(0.5, vertical)
    )


# ---------------------------------------------------------------- 字幕解析

TIMECODE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})"
)
TAG = re.compile(r"<[^>]+>")


def _seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_subtitles(path):
    """解析 VTT / SRT，返回 [{start, end, text}]，已去标签、去重、合并空白。"""
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    blocks, current = [], None
    for line in raw.splitlines():
        match = TIMECODE.search(line)
        if match:
            if current and current["text"]:
                blocks.append(current)
            current = {
                "start": _seconds(*match.group(1, 2, 3, 4)),
                "end": _seconds(*match.group(5, 6, 7, 8)),
                "text": "",
            }
            continue
        if current is None:
            continue
        text = TAG.sub("", line).strip()
        if not text or text.isdigit() or text.upper().startswith("WEBVTT"):
            continue
        current["text"] = (current["text"] + " " + text).strip()
    if current and current["text"]:
        blocks.append(current)

    return deroll(blocks)


def _strip_overlap(prev_text, cur_text):
    """YouTube 滚动字幕：后一条常以前一条的尾部原样开头，去掉这段重复前缀。

    按词比较而不是按字符，避免在单词中间误切。
    """
    prev_words, cur_words = prev_text.split(), cur_text.split()
    for k in range(min(len(prev_words), len(cur_words)), 0, -1):
        if prev_words[-k:] == cur_words[:k]:
            return " ".join(cur_words[k:])
    return cur_text


def deroll(blocks):
    """把滚动式字幕压成互不重复的连续文本。"""
    merged = []
    for block in blocks:
        block["text"] = re.sub(r"\s+", " ", block["text"]).strip()
        if not merged:
            merged.append(block)
            continue
        prev = merged[-1]
        if block["text"] == prev["text"] or block["text"] in prev["text"]:
            prev["end"] = block["end"]
            continue
        stripped = _strip_overlap(prev["text"], block["text"])
        if not stripped:
            prev["end"] = block["end"]
            continue
        block["text"] = stripped
        merged.append(block)
    return merged


# ---------------------------------------------------------------- 文字绘制

def load_font(size, path=None):
    candidates = [path] if path else []
    candidates += FONT_CANDIDATES
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except Exception:
                continue
    raise SystemExit(
        "找不到可用字体，请用 --font 指定一个 .ttf/.ttc 路径"
    )


def wrap_text(text, font, max_width, draw):
    """按像素宽换行。有空格优先断在空格（拉丁语），否则逐字断（CJK）。"""
    def width_of(s):
        return draw.textlength(s, font=font)

    lines, line = [], ""
    for char in text:
        trial = line + char
        if width_of(trial) <= max_width or not line:
            line = trial
            continue
        cut = line.rfind(" ")
        # 只有当空格靠后（不至于把整行切碎）时才按空格断
        if cut > len(line) * 0.5:
            lines.append(line[:cut])
            line = line[cut + 1:] + char
        else:
            lines.append(line)
            line = char
    if line:
        lines.append(line)
    return [l for l in (x.strip() for x in lines) if l]


def draw_caption(panel, text, *, font_path=None, max_lines=3,
                 align_bottom=True, scrim=0.55):
    """在面板底部画一段带压暗背景的文字，字号自适应收缩。"""
    if not text:
        return panel

    width, height = panel.size
    margin = int(width * 0.06)
    max_width = width - margin * 2
    size = int(height * 0.20)
    floor = max(14, int(height * 0.085))

    draw = ImageDraw.Draw(panel)
    while size >= floor:
        font = load_font(size, font_path)
        lines = wrap_text(text, font, max_width, draw)
        line_height = int(size * 1.34)
        if len(lines) <= max_lines and line_height * len(lines) <= height * 0.82:
            break
        size = int(size * 0.9)
    else:
        font = load_font(floor, font_path)
        lines = wrap_text(text, font, max_width, draw)[:max_lines]
        line_height = int(floor * 1.34)

    block_height = line_height * len(lines)
    pad = int(size * 0.55)
    if align_bottom:
        top = height - block_height - pad
    else:
        top = (height - block_height) // 2
    top = max(0, top)

    # 渐变压暗，保证任何画面上文字都可读
    if scrim > 0:
        band_top = max(0, top - pad)
        overlay = Image.new("RGBA", (width, height - band_top), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        span = overlay.height
        for y in range(span):
            alpha = int(255 * scrim * (y / max(1, span - 1)) ** 0.6)
            odraw.line((0, y, width, y), fill=(0, 0, 0, alpha))
        panel.paste(
            Image.alpha_composite(
                panel.crop((0, band_top, width, height)).convert("RGBA"), overlay
            ).convert("RGB"),
            (0, band_top),
        )

    draw = ImageDraw.Draw(panel)
    stroke = max(1, size // 22)
    y = top
    for line in lines:
        x = (width - draw.textlength(line, font=font)) / 2
        draw.text((x, y), line, font=font, fill="white",
                  stroke_width=stroke, stroke_fill=(0, 0, 0))
        y += line_height
    return panel


# ---------------------------------------------------------------- 渲染

def normalize_frames(item):
    """兼容两种 manifest：新版 frames[{time,text}] 与原版 times[..]（不画字）。"""
    if isinstance(item.get("frames"), list) and item["frames"]:
        out = []
        for f in item["frames"]:
            if isinstance(f, dict):
                out.append({"time": float(f["time"]), "text": f.get("text") or ""})
            else:
                out.append({"time": float(f), "text": ""})
        return out
    if isinstance(item.get("times"), list) and item["times"]:
        return [{"time": float(t), "text": ""} for t in item["times"]]
    raise SystemExit("每项必须有 frames 或 times")


def render_one(video, frames, out_path, aspect, out_width, hero_fraction,
               font_path, hero_text_mode):
    if len(frames) < 2:
        raise SystemExit("每张图至少需要 2 个时间点")
    times = [f["time"] for f in frames]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise SystemExit(f"时间点必须严格递增: {times}")

    aw, ah = aspect
    out_height = round(out_width * ah / aw)
    hero_height = round(out_height * hero_fraction)
    remaining = out_height - hero_height
    strip_count = len(frames) - 1
    base = remaining // strip_count
    strip_heights = [base] * strip_count
    strip_heights[-1] += remaining - sum(strip_heights)

    hero = fit(grab_frame(video, frames[0]["time"]),
               (out_width, hero_height), vertical=0.42)
    if hero_text_mode != "none" and frames[0]["text"]:
        draw_caption(hero, frames[0]["text"], font_path=font_path,
                     max_lines=3, align_bottom=True)

    panels = []
    for frame_spec, height in zip(frames[1:], strip_heights):
        panel = fit(grab_frame(video, frame_spec["time"]),
                    (out_width, height), vertical=0.45)
        draw_caption(panel, frame_spec["text"], font_path=font_path,
                     max_lines=2, align_bottom=True)
        panels.append(panel)

    canvas = Image.new("RGB", (out_width, out_height), "black")
    canvas.paste(hero, (0, 0))
    y = hero_height
    for panel in panels:
        canvas.paste(panel, (0, y))
        y += panel.height
    canvas.save(out_path, quality=93, subsampling=0)
    print(f"完成: {out_path} ({out_width}x{out_height})")


def contact_sheet(paths, out_path, columns=4):
    if not paths:
        return
    columns = min(columns, len(paths))
    thumb_w, thumb_h = 360, 480
    rows = (len(paths) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * thumb_w, rows * thumb_h), "#111111")
    for index, path in enumerate(paths):
        image = Image.open(path).convert("RGB")
        thumb = ImageOps.fit(image, (thumb_w, thumb_h), Image.Resampling.LANCZOS)
        sheet.paste(thumb, ((index % columns) * thumb_w,
                            (index // columns) * thumb_h))
    sheet.save(out_path, quality=92, subsampling=0)


# ---------------------------------------------------------------- 子命令

def command_fetch(args):
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    template = str(out_dir / "source.%(ext)s")

    cmd = [
        "yt-dlp", "--no-playlist",
        "-f", args.format,
        "--write-subs", "--write-auto-subs",
        "--sub-langs", args.sub_langs, "--sub-format", "vtt",
        "--convert-subs", "vtt",
        "-o", template, args.url,
    ]
    print("$ " + " ".join(cmd))
    # 不用 check=True：只要一条字幕轨 429，yt-dlp 就整体非零退出，
    # 但视频和源语言字幕往往已经拿到了。按产物判断成败，不按退出码。
    result = subprocess.run(cmd)

    videos = [p for p in out_dir.glob("source.*")
              if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}]
    subs = sorted(out_dir.glob("source*.vtt"))
    if not videos:
        raise SystemExit(
            f"没下到视频文件（yt-dlp 退出码 {result.returncode}）"
        )
    if result.returncode != 0:
        print(f"注意：yt-dlp 退出码 {result.returncode}，但需要的产物已拿到，继续。")
    print(f"视频: {videos[0]}")
    if not subs:
        print("⚠️  没有字幕轨。要么换有 CC 的源，要么先自己转写。")
        return
    segments = parse_subtitles(subs[0])
    target = out_dir / "segments.json"
    target.write_text(
        json.dumps({"source": str(videos[0]), "subtitle": str(subs[0]),
                    "segments": segments}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"字幕: {subs[0]}  片段 {len(segments)} 条")
    print(f"已写出: {target}")


def command_segments(args):
    segments = parse_subtitles(args.subtitle)
    data = {"segments": segments}
    if args.out:
        Path(args.out).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写出: {args.out}  片段 {len(segments)} 条")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def command_probe(args):
    """在一帧上试排一段文字，用来确认字体和可读性。"""
    frame = grab_frame(args.video, args.time)
    panel = fit(frame, (args.width, round(args.width * 0.42)), vertical=0.45)
    draw_caption(panel, args.text, font_path=args.font, max_lines=2)
    panel.save(args.out, quality=93)
    print(f"排版预览: {args.out}")


def command_render(args):
    manifest_path = Path(args.manifest).resolve()
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = data.get("images")
    if not isinstance(items, list) or not items:
        raise SystemExit("manifest 必须包含非空 images 数组")
    font_path = args.font or data.get("font")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs = []
    for index, item in enumerate(items, 1):
        title = safe_title(item.get("title", f"图片{index}"))
        out_path = out_dir / f"{index:02d}_{title}.jpg"
        render_one(args.video, normalize_frames(item), out_path, args.aspect,
                   args.width, args.hero_fraction, font_path, args.hero_text)
        outputs.append(out_path)

    shutil.copyfile(manifest_path, out_dir / "manifest.json")
    contact_sheet(outputs, out_dir / "final_contact_sheet.jpg")
    print(f"总览图: {out_dir / 'final_contact_sheet.jpg'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="下载视频与字幕，导出 segments.json")
    fetch.add_argument("url")
    fetch.add_argument("--out-dir", required=True)
    # 只要源语言字幕就够——译文由 Agent 产出，不从平台要翻译轨。
    # 多要一种语言就多一次请求，YouTube 很容易回 429。
    fetch.add_argument("--sub-langs", default="en,en-US")
    fetch.add_argument("--format", default="bv*[height<=1080]+ba/b[height<=1080]/b")
    fetch.set_defaults(func=command_fetch)

    seg = sub.add_parser("segments", help="把本地字幕文件解析成 segments.json")
    seg.add_argument("subtitle")
    seg.add_argument("--out")
    seg.set_defaults(func=command_segments)

    probe = sub.add_parser("probe", help="单帧排版预览，确认字体和可读性")
    probe.add_argument("video")
    probe.add_argument("-t", "--time", type=float, required=True)
    probe.add_argument("--text", required=True)
    probe.add_argument("--width", type=int, default=1440)
    probe.add_argument("--font")
    probe.add_argument("--out", default="probe.jpg")
    probe.set_defaults(func=command_probe)

    render = sub.add_parser("render", help="按 manifest 渲染整套长图")
    render.add_argument("video")
    render.add_argument("--manifest", required=True)
    render.add_argument("--out-dir", required=True)
    render.add_argument("--aspect", type=parse_aspect, default=parse_aspect("3:4"))
    render.add_argument("--width", type=int, default=1440)
    render.add_argument("--hero-fraction", type=float, default=0.42)
    render.add_argument("--hero-text", choices=["auto", "none"], default="auto")
    render.add_argument("--font")
    render.set_defaults(func=command_render)

    args = parser.parse_args()
    if getattr(args, "width", 1) <= 0:
        raise SystemExit("--width 必须为正数")
    if hasattr(args, "hero_fraction") and not 0.25 <= args.hero_fraction <= 0.75:
        raise SystemExit("--hero-fraction 必须在 0.25–0.75 之间")
    args.func(args)


if __name__ == "__main__":
    main()
