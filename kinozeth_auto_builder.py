#!/usr/bin/env python3
"""
Kinozeth Auto Video Builder (v1.0)
100% Automated Sentence-Synced Anime & Film Breakdown Engine.

Features:
- Sentence-by-sentence edge-tts narration (en-US-AndrewMultilingualNeural, +4% rate)
  with automatic phonetic pronunciation ("Kinozeth" -> "Kee-no-zeth") and silence trimming.
- Exact clip-to-voice duration sync from video sources OR still images (comic/manga panels).
- Variable hooks (cold open with original audio), per-clip effects (zoom_in, zoom_out,
  ken_burns_left, ken_burns_right), and transitions (cut, 2-frame white flash, fade).
- Automatic 0-18s burned-in pop-in captions (.ass) with customizable theme accent color.
- Full-video YouTube-ready .srt subtitle export.
- Automatic -24 dB BGM mixing, 45% opacity Kinozeth watermark, optional progress bar,
  and seamless Kinozeth_End_Screen.mp4 appending.

Requirements:
    pip install edge-tts
    FFmpeg & FFprobe in system PATH

Usage:
    python kinozeth_auto_builder.py storyboard.json
"""

import asyncio
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import edge_tts
except ImportError:
    print("ERROR: 'edge-tts' is not installed. Run: pip install edge-tts")
    sys.exit(1)

W, H = 1920, 1080
FPS = 30
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
SCRIPT_DIR = Path(__file__).resolve().parent
FONTS_DIR = SCRIPT_DIR / "assets" / "fonts"


def prepare_cookies_file(tmp_dir: Path, base_dir: Path) -> str | None:
    """Resolve YouTube cookies from YOUTUBE_COOKIES env var (GitHub Secret) or local cookies.txt."""
    env_cookies = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if env_cookies:
        cpath = tmp_dir / "yt_cookies.txt"
        cpath.write_text(env_cookies + "\n", encoding="utf-8")
        return str(cpath)
    for cand in (base_dir / "cookies.txt", SCRIPT_DIR / "cookies.txt"):
        if cand.is_file() and cand.stat().st_size > 50:
            return str(cand)
    return None


def download_url_source(url: str, tmp_dir: Path, cookies_file: str | None) -> str:
    """Auto-download a YouTube/web trailer URL in 1080p MP4 via yt-dlp (cached per URL)."""
    h = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
    out_mp4 = tmp_dir / f"yt_src_{h}.mp4"
    if out_mp4.is_file() and out_mp4.stat().st_size > 100_000:
        return str(out_mp4)

    yt_dlp_bin = shutil.which("yt-dlp")
    if not yt_dlp_bin:
        print("ERROR: 'yt-dlp' not found in PATH (required for YouTube URL sources). Run: pip install yt-dlp")
        sys.exit(1)

    cmd = [
        yt_dlp_bin,
        "--no-playlist",
        "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
        "--merge-output-format", "mp4",
        "-o", str(out_mp4),
    ]
    if cookies_file:
        cmd += ["--cookies", cookies_file]
    cmd.append(url)
    print(f"  [YT-DLP] Downloading 1080p source: {url}")
    run_cmd(cmd, desc=f"yt-dlp download ({url})")
    return str(out_mp4)


def fetch_ncs_bgm(mood: str, tmp_dir: Path) -> str | None:
    """Auto-download a free copyright-safe mood-matched BGM track from ncs.io."""
    q_map = {"hype": "epic", "dark": "dark", "emotional": "chill"}
    q = q_map.get((mood or "hype").lower(), "energetic")
    try:
        req = urllib.request.Request(
            f"https://ncs.io/music-search?q={urllib.parse.quote(q)}",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        mp3s = list(dict.fromkeys(re.findall(r"https://audio\.ncs\.io/[^\s\"']+\.mp3", html)))
        if not mp3s:
            return None
        pool = mp3s[6:] if len(mp3s) > 10 else mp3s
        chosen = random.choice(pool[:24])
        out_mp3 = tmp_dir / f"ncs_bgm_{q}.mp3"
        dl_req = urllib.request.Request(chosen, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(dl_req, timeout=25) as resp, open(out_mp3, "wb") as f:
            f.write(resp.read())
        if out_mp3.is_file() and out_mp3.stat().st_size > 80_000:
            print(f"  [BGM] Auto-downloaded NCS track ({q}): {chosen.split('/')[-2]}")
            return str(out_mp3)
    except Exception as exc:
        print(f"  [BGM] NCS.io fetch skipped: {exc}")
    return None


def run_cmd(cmd, desc=""):
    """Run an external command and fail cleanly with stderr on error."""
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        print(f"\n[ERROR] Failed during: {desc}")
        print("Command:", " ".join(str(c) for c in cmd))
        print("STDERR:\n", res.stderr[-1500:])
        sys.exit(1)
    return res.stdout.strip()


def check_ffmpeg():
    for bin_name in ("ffmpeg", "ffprobe"):
        if shutil.which(bin_name) is None:
            print(f"ERROR: '{bin_name}' not found in PATH. Please install FFmpeg.")
            sys.exit(1)


def parse_timestamp(ts) -> float:
    """Parse float/int seconds or 'MM:SS.ms' / 'HH:MM:SS.ms' string to seconds."""
    if ts is None:
        return 0.0
    if isinstance(ts, (int, float)):
        return float(ts)
    parts = [float(p) for p in str(ts).strip().split(":")]
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return parts[0] * 60.0 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]
    raise ValueError(f"Invalid timestamp: {ts}")


def get_duration(path: str) -> float:
    out = run_cmd(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        desc=f"ffprobe duration ({path})",
    )
    return float(out)


def has_audio_stream(path: str) -> bool:
    out = run_cmd(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "a",
            "-show_entries", "stream=index",
            "-of", "csv=p=0",
            path,
        ],
        desc=f"ffprobe audio check ({path})",
    )
    return bool(out.strip())


def format_srt_time(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    hrs, rem = divmod(ms, 3600000)
    mins, rem = divmod(rem, 60000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def format_ass_time(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    hrs, rem = divmod(cs, 360000)
    mins, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hrs:d}:{mins:02d}:{secs:02d}.{cs:02d}"


def hex_to_ass_bgr(hex_color: str) -> str:
    """Convert #RRGGBB to ASS &H00BBGGRR format."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return "&H00481DE1"  # default Kinozeth Crimson #E11D48
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def prepare_tts_text(text: str) -> str:
    """Apply phonetic pronunciation fixes for edge-tts without altering captions."""
    return re.sub(r"\bKinozeth\b", "Kee-no-zeth", text, flags=re.IGNORECASE)


async def generate_tts_file(text: str, voice: str, rate: str, out_mp3: str, retries: int = 5):
    tts_text = prepare_tts_text(text)
    for attempt in range(1, retries + 1):
        try:
            communicate = edge_tts.Communicate(tts_text, voice=voice, rate=rate)
            await communicate.save(out_mp3)
            await asyncio.sleep(0.7)  # gentle pacing to avoid edge-tts rate limits
            return
        except Exception as exc:
            if attempt == retries:
                raise
            wait_s = min(10.0, 1.5 * attempt)
            print(f"    [TTS retry {attempt}/{retries}] waiting {wait_s:.1f}s ({type(exc).__name__})...")
            await asyncio.sleep(wait_s)


def trim_and_pad_audio(in_mp3: str, out_wav: str, pad_sec: float = 0.08):
    """Trim leading/trailing silence (>0.16s) and add a crisp breath pad."""
    af = (
        "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-42dB,"
        "areverse,"
        "silenceremove=start_periods=1:start_duration=0.16:start_threshold=-42dB,"
        "areverse,"
        f"apad=pad_dur={pad_sec:.3f}"
    )
    run_cmd(
        [
            "ffmpeg", "-y", "-i", in_mp3,
            "-af", af,
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            out_wav,
        ],
        desc=f"trim audio ({in_mp3})",
    )


def chunk_words(text: str, max_words: int = 5):
    words = text.strip().split()
    if not words:
        return []
    chunks = []
    for i in range(0, len(words), max_words):
        chunks.append(" ".join(words[i : i + max_words]))
    return chunks


def build_video_filter(effect: str, transition: str, duration: float, is_image: bool) -> str:
    """Build FFmpeg video filter chain for 1920x1080 30fps with dynamic motion."""
    n_frames = max(1, int(math.ceil(duration * FPS)))

    if is_image or effect in ("zoom_in", "zoom_out", "ken_burns_left", "ken_burns_right"):
        if is_image:
            # Smooth Ken Burns zoompan for still images (comic/manga panels)
            if effect == "zoom_out":
                z_expr = f"max(1.0,1.14-0.14*on/{n_frames})"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = "ih/2-(ih/zoom/2)"
            elif effect == "ken_burns_left":
                z_expr = "1.12"
                x_expr = f"(iw-iw/zoom)*(1-on/{n_frames})"
                y_expr = "ih/2-(ih/zoom/2)"
            elif effect == "ken_burns_right":
                z_expr = "1.12"
                x_expr = f"(iw-iw/zoom)*(on/{n_frames})"
                y_expr = "ih/2-(ih/zoom/2)"
            else:  # default zoom_in
                z_expr = f"min(1.15,1.0+0.15*on/{n_frames})"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = "ih/2-(ih/zoom/2)"

            vf = (
                f"scale=2560:1440:force_original_aspect_ratio=increase,"
                f"crop=2560:1440,"
                f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={n_frames}:s={W}x{H}:fps={FPS}"
            )
        else:
            # Video clip with live frame-evaluated scale+crop zoom
            d_safe = max(duration, 0.1)
            if effect == "zoom_in":
                vf = (
                    f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                    f"scale=w='max({W},trunc({W}*(1+0.12*min(1,t/{d_safe:.3f}))/2)*2)':"
                    f"h='max({H},trunc({H}*(1+0.12*min(1,t/{d_safe:.3f}))/2)*2)':eval=frame,"
                    f"crop={W}:{H}:(iw-{W})/2:(ih-{H})/2,fps={FPS}"
                )
            elif effect == "zoom_out":
                vf = (
                    f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                    f"scale=w='max({W},trunc({W}*(1.12-0.12*min(1,t/{d_safe:.3f}))/2)*2)':"
                    f"h='max({H},trunc({H}*(1.12-0.12*min(1,t/{d_safe:.3f}))/2)*2)':eval=frame,"
                    f"crop={W}:{H}:(iw-{W})/2:(ih-{H})/2,fps={FPS}"
                )
            else:
                vf = (
                    f"scale={W}:{H}:force_original_aspect_ratio=increase,"
                    f"crop={W}:{H},fps={FPS}"
                )
    else:
        vf = (
            f"scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},fps={FPS}"
        )

    # Transitions
    if transition == "flash":
        # Crisp 2-frame white flash (0.07s)
        vf += ",fade=t=in:st=0:d=0.07:color=white"
    elif transition == "fade":
        vf += ",fade=t=in:st=0:d=0.22:color=black"

    vf += ",setsar=1,format=yuv420p"
    return vf


def render_scene_clip(
    src_path: str,
    start_sec: float,
    duration: float,
    effect: str,
    transition: str,
    keep_source_audio: bool,
    narration_wav: str,
    out_mp4: str,
):
    """Render a single synchronized 1080p 30fps scene segment."""
    ext = Path(src_path).suffix.lower()
    is_image = ext in IMAGE_EXTS
    vf = build_video_filter(effect, transition, duration, is_image)

    if is_image:
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-t", f"{duration:.3f}", "-i", src_path,
            "-i", narration_wav,
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", vf,
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "fast", "-crf", "17",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            out_mp4,
        ]
    elif keep_source_audio:
        # Cold-open style clip keeping original trailer audio
        if has_audio_stream(src_path):
            cmd = [
                "ffmpeg", "-y",
                "-ss", f"{start_sec:.3f}", "-t", f"{duration:.3f}", "-i", src_path,
                "-vf", vf,
                "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
                "-c:v", "libx264", "-preset", "fast", "-crf", "17",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                out_mp4,
            ]
        else:
            cmd = [
                "ffmpeg", "-y",
                "-ss", f"{start_sec:.3f}", "-t", f"{duration:.3f}", "-i", src_path,
                "-f", "lavfi", "-t", f"{duration:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-map", "0:v:0", "-map", "1:a:0",
                "-vf", vf,
                "-c:v", "libx264", "-preset", "fast", "-crf", "17",
                "-c:a", "aac", "-b:a", "192k",
                out_mp4,
            ]
    else:
        # Standard muted video clip synced to TTS narration
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{start_sec:.3f}", "-t", f"{duration + 0.5:.3f}", "-i", src_path,
            "-i", narration_wav,
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", vf,
            "-t", f"{duration:.3f}",
            "-c:v", "libx264", "-preset", "fast", "-crf", "17",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            out_mp4,
        ]

    run_cmd(cmd, desc=f"render scene ({out_mp4})")


def write_subtitles(timeline_entries, srt_path: str, ass_path: str, caption_until_sec: float, theme_color: str):
    """Write full .srt file and 0-18s styled .ass file for burned-in pop-in captions."""
    srt_lines = []
    srt_idx = 1

    accent_bgr = hex_to_ass_bgr(theme_color)
    font_name = "Montserrat" if (FONTS_DIR / "Montserrat-ExtraBold.ttf").is_file() else "Arial Black"
    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: HookCaption,{font_name},62,&H00FFFFFF,{accent_bgr},&H15000000,&HB0000000,-1,0,0,0,100,100,1.2,0,1,4.0,2.5,2,120,120,105,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ass_events = []

    for entry in timeline_entries:
        text = entry["text"].strip()
        if not text:
            continue
        t0 = entry["start"]
        t1 = entry["end"]
        dur = max(0.2, t1 - t0)

        # Split into readable chunks for both SRT and pop-in ASS
        chunks = chunk_words(text, max_words=6)
        total_chars = max(1, sum(len(c) for c in chunks))
        cur = t0
        for ch in chunks:
            ch_dur = dur * (len(ch) / total_chars)
            nxt = min(t1, cur + ch_dur)

            # Full SRT
            srt_lines.append(f"{srt_idx}\n{format_srt_time(cur)} --> {format_srt_time(nxt)}\n{ch}\n")
            srt_idx += 1

            # Burned-in ASS only within 0..caption_until_sec
            if cur < caption_until_sec:
                ass_end = min(nxt, caption_until_sec)
                # Subtle pop-in scale animation (92% -> 100% over 90ms)
                styled = r"{\fscx92\fscy92\t(0,90,\fscx100\fscy100)}" + ch.upper()
                ass_events.append(
                    f"Dialogue: 0,{format_ass_time(cur)},{format_ass_time(ass_end)},HookCaption,,0,0,0,,{styled}"
                )
            cur = nxt

    with open(srt_path, "w", encoding="utf-8") as f:
        f.write("\n".join(srt_lines))

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_header + "\n".join(ass_events) + "\n")


async def build_video(storyboard_path: str):
    check_ffmpeg()
    sb_path = Path(storyboard_path).resolve()
    base_dir = sb_path.parent

    with open(sb_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    def resolve_path(p):
        if not p:
            return None
        path = Path(p)
        return str(path if path.is_absolute() else (base_dir / path).resolve())

    voice = cfg.get("voice", "en-US-AndrewMultilingualNeural")
    rate = cfg.get("rate", "+4%")
    bgm_path = resolve_path(cfg.get("bgm_path"))
    bgm_db = float(cfg.get("bgm_db", -24.0))
    logo_path = resolve_path(cfg.get("logo_path"))
    logo_opacity = float(cfg.get("logo_opacity", 0.45))
    logo_width = int(cfg.get("logo_width", 130))
    end_screen_path = resolve_path(cfg.get("end_screen_path"))
    caption_until_sec = float(cfg.get("caption_until_sec", 18.0))
    theme_color = cfg.get("theme_color", "#E11D48")
    show_progress_bar = bool(cfg.get("show_progress_bar", True))

    out_mp4 = resolve_path(cfg.get("output_mp4", "Kinozeth_Final.mp4"))
    out_srt = resolve_path(cfg.get("output_srt", "Kinozeth_Subtitles.srt"))

    raw_sources = cfg.get("sources", {})
    scenes = cfg.get("scenes", [])
    if not scenes:
        print("ERROR: No scenes found in storyboard.json")
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix="kinozeth_build_") as tmp:
        tmp_dir = Path(tmp)
        cookies_file = prepare_cookies_file(tmp_dir, base_dir)
        sources = {}
        for k, v in raw_sources.items():
            vs = str(v or "").strip()
            if vs.startswith(("http://", "https://")):
                sources[k] = download_url_source(vs, tmp_dir, cookies_file)
            else:
                sources[k] = resolve_path(vs)

        bgm_raw = str(cfg.get("bgm_path") or "").strip()
        if bgm_raw.lower() == "auto" or bgm_raw.lower().startswith("ncs:"):
            mood_arg = bgm_raw.split(":", 1)[1] if ":" in bgm_raw else "hype"
            bgm_path = fetch_ncs_bgm(mood_arg, tmp_dir) or bgm_path

        segment_files = []
        timeline_entries = []
        cursor = 0.0

        print(f"[1/4] Generating narration & synced clips for {len(scenes)} scenes...")
        for idx, sc in enumerate(scenes, start=1):
            src_key = sc["source"]
            if src_key in sources:
                src_file = sources[src_key]
            elif str(src_key).startswith(("http://", "https://")):
                src_file = download_url_source(str(src_key), tmp_dir, cookies_file)
                sources[src_key] = src_file
            else:
                src_file = resolve_path(src_key)
            if not src_file or not os.path.exists(src_file):
                print(f"ERROR: Scene {idx} source file not found: {src_key} ({src_file})")
                sys.exit(1)

            text = sc.get("text", "").strip()
            start_sec = parse_timestamp(sc.get("start", 0))
            effect = sc.get("effect", "none")
            transition = sc.get("transition", "cut")
            keep_audio = bool(sc.get("keep_source_audio", False))
            seg_mp4 = str(tmp_dir / f"seg_{idx:03d}.mp4")

            if keep_audio:
                dur = float(sc.get("duration", 2.5))
                nar_wav = ""
                print(f"  Scene {idx:02d} [COLD OPEN {dur:.2f}s]: {src_key} @ {start_sec:.2f}s")
            else:
                raw_mp3 = str(tmp_dir / f"tts_{idx:03d}.mp3")
                nar_wav = str(tmp_dir / f"tts_{idx:03d}.wav")
                await generate_tts_file(text, voice, rate, raw_mp3)
                trim_and_pad_audio(raw_mp3, nar_wav, pad_sec=float(sc.get("pad_sec", 0.08)))
                dur = get_duration(nar_wav)
                print(f"  Scene {idx:02d} [{dur:.2f}s | {effect} | {transition}]: {text[:55]}...")

            render_scene_clip(
                src_path=src_file,
                start_sec=start_sec,
                duration=dur,
                effect=effect,
                transition=transition,
                keep_source_audio=keep_audio,
                narration_wav=nar_wav,
                out_mp4=seg_mp4,
            )

            actual_dur = get_duration(seg_mp4)
            if text and not keep_audio:
                timeline_entries.append({"start": cursor, "end": cursor + actual_dur, "text": text})
            cursor += actual_dur
            segment_files.append(seg_mp4)

        main_duration = cursor
        print(f"[2/4] Writing full .srt ({out_srt}) & 0-{caption_until_sec:.0f}s hook captions...")
        ass_path = str(tmp_dir / "hook_captions.ass")
        write_subtitles(timeline_entries, out_srt, ass_path, caption_until_sec, theme_color)

        # Concatenate all main scenes
        concat_txt = str(tmp_dir / "concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as f:
            for seg in segment_files:
                safe_seg = seg.replace("\\", "/").replace("'", "'\\''")
                f.write(f"file '{safe_seg}'\n")

        raw_main_mp4 = str(tmp_dir / "raw_main.mp4")
        run_cmd(
            [
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt,
                "-c", "copy", raw_main_mp4,
            ],
            desc="concatenate main scenes",
        )

        # Apply 0-18s captions, watermark, progress bar, and BGM onto main video
        print("[3/4] Applying captions, watermark, progress bar & BGM mix...")
        polished_main_mp4 = str(tmp_dir / "polished_main.mp4")

        inputs = ["-i", raw_main_mp4]
        input_idx = 1
        logo_idx = None
        bgm_idx = None

        if logo_path and os.path.exists(logo_path):
            inputs += ["-i", logo_path]
            logo_idx = input_idx
            input_idx += 1

        if bgm_path and os.path.exists(bgm_path):
            inputs += ["-stream_loop", "-1", "-i", bgm_path]
            bgm_idx = input_idx
            input_idx += 1

        # Build filter_complex cleanly (run with cwd=tmp_dir so ass=hook_captions.ass needs no Windows drive escaping!)
        if FONTS_DIR.is_dir() and any(FONTS_DIR.glob("*.ttf")):
            fdir_esc = str(FONTS_DIR).replace("\\", "/").replace(":", "\\:")
            v_chain = f"[0:v]ass=hook_captions.ass:fontsdir='{fdir_esc}'"
        else:
            v_chain = "[0:v]ass=hook_captions.ass"
        if show_progress_bar:
            bar_col = theme_color.lstrip("#")
            v_chain += f",drawbox=x=0:y=ih-6:w='iw*(t/{max(main_duration,0.1):.3f})':h=6:color=0x{bar_col}@0.92:t=fill"
        v_chain += "[v1]"

        filter_parts = [v_chain]
        last_v = "[v1]"

        if logo_idx is not None:
            filter_parts.append(
                f"[{logo_idx}:v]scale={logo_width}:-1,format=rgba,colorchannelmixer=aa={logo_opacity:.2f}[wm]"
            )
            filter_parts.append(f"{last_v}[wm]overlay=W-w-44:H-h-40[v2]")
            last_v = "[v2]"

        if bgm_idx is not None:
            fade_st = max(0.0, main_duration - 1.5)
            filter_parts.append(
                f"[0:a]highpass=f=80,equalizer=f=180:t=q:w=1.2:g=1.8,equalizer=f=3500:t=q:w=1.4:g=1.6,"
                f"acompressor=threshold=-18dB:ratio=2.5:attack=15:release=160,asplit=2[vo_clean][vo_sc];"
                f"[{bgm_idx}:a]atrim=0:{main_duration:.3f},asetpts=PTS-STARTPTS,"
                f"volume={bgm_db + 6.0:.1f}dB,afade=t=in:st=0:d=1.0,afade=t=out:st={fade_st:.3f}:d=1.5[bgm_raw];"
                f"[bgm_raw][vo_sc]sidechaincompress=threshold=0.035:ratio=5.0:attack=25:release=320[bgm];"
                f"[vo_clean][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
                f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
            )
            audio_map = "[aout]"
        else:
            filter_parts.append(
                "[0:a]highpass=f=80,equalizer=f=180:t=q:w=1.2:g=1.8,equalizer=f=3500:t=q:w=1.4:g=1.6,"
                "loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
            )
            audio_map = "[aout]"

        cmd_polish = (
            ["ffmpeg", "-y"]
            + inputs
            + [
                "-filter_complex", ";".join(filter_parts),
                "-map", last_v, "-map", audio_map,
                "-t", f"{main_duration:.3f}",
                "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart",
                polished_main_mp4,
            ]
        )

        res = subprocess.run(cmd_polish, cwd=str(tmp_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            print("\n[ERROR] Failed during polish/overlay pass:\n", res.stderr[-1500:])
            sys.exit(1)

        # Append End Screen if provided
        if end_screen_path and os.path.exists(end_screen_path):
            print("[4/4] Appending Kinozeth End Screen...")
            norm_end = str(tmp_dir / "end_norm.mp4")
            end_has_a = has_audio_stream(end_screen_path)
            if end_has_a:
                run_cmd(
                    [
                        "ffmpeg", "-y", "-i", end_screen_path,
                        "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1,format=yuv420p",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "17",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                        norm_end,
                    ],
                    desc="normalize end screen",
                )
            else:
                end_dur = get_duration(end_screen_path)
                run_cmd(
                    [
                        "ffmpeg", "-y", "-i", end_screen_path,
                        "-f", "lavfi", "-t", f"{end_dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                        "-map", "0:v:0", "-map", "1:a:0",
                        "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},setsar=1,format=yuv420p",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "17",
                        "-c:a", "aac", "-b:a", "192k",
                        norm_end,
                    ],
                    desc="normalize silent end screen",
                )

            final_concat = str(tmp_dir / "final_concat.txt")
            with open(final_concat, "w", encoding="utf-8") as f:
                for p in (polished_main_mp4, norm_end):
                    safe_p = p.replace("\\", "/").replace("'", "'\\''")
                    f.write(f"file '{safe_p}'\n")

            run_cmd(
                [
                    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", final_concat,
                    "-c", "copy", "-movflags", "+faststart", out_mp4,
                ],
                desc="append end screen",
            )
        else:
            print("[4/4] No End Screen configured — finalizing main video...")
            shutil.copy2(polished_main_mp4, out_mp4)

    total_dur = get_duration(out_mp4)
    print(f"\nDONE! Created: {out_mp4} ({total_dur:.2f}s)")
    print(f"Subtitles:     {out_srt}")


if __name__ == "__main__":
    sb = sys.argv[1] if len(sys.argv) > 1 else "storyboard.json"
    if not os.path.exists(sb):
        print(f"ERROR: Storyboard file not found: {sb}")
        print("Usage: python kinozeth_auto_builder.py storyboard.json")
        sys.exit(1)
    asyncio.run(build_video(sb))