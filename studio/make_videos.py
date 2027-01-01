#!/usr/bin/env python3
"""Make 9:16 videos from long talks, each one written from a random skill.

This is the video half of the Gudasol-AI-Clone pipeline (pull a talk, transcribe
it, cut it on finished thoughts, render a short per window), rebuilt so that
every short is drawn by Claude from one of this repo's Opus 5.5 prompts picked
at random. Nothing here posts anywhere.

  python3 studio/make_videos.py                      first link in studio/pending_videos.txt
  python3 studio/make_videos.py talk.mp4             a local file
  python3 studio/make_videos.py "https://youtu.be/…" a link
  python3 studio/make_videos.py --plan               windows and skills only, no Claude, no render
  python3 studio/make_videos.py --standalone 3       three videos from random skills, no talk
  python3 studio/make_videos.py --skill ror-fly-880547 --max 1 talk.mp4

Every file this writes stays inside studio/ in this repo: sources/, out/ and a
scratch .work/ folder that is emptied after each video.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

STUDIO = Path(__file__).resolve().parent
sys.path.insert(0, str(STUDIO))

import segment  # noqa: E402
import skills  # noqa: E402
from author import DEFAULT_MODEL, Author, brief  # noqa: E402

ROOT = STUDIO.parent
SOURCES = STUDIO / "sources"
OUT = STUDIO / "out"
WORK = STUDIO / ".work"
FONTS = STUDIO / "assets" / "fonts"
RENDERER = STUDIO / "render_html.mjs"
CONFIG = STUDIO / "config.json"
PENDING = STUDIO / "pending_videos.txt"

W, H = 1080, 1920
WHISPER_MODEL = "base.en"

DEFAULTS = {
    "layout": "split",
    "fps": 30,
    "words": 3,
    "caption_case": "upper",
    "logo": "assets/logos/EASY.png",
    "logo_width": 168,
    "max_per_source": 3,
    "max_seconds": 90,
    "categories": [],
    "llm": "auto",
    "model": DEFAULT_MODEL,
    "fix_attempts": 2,
    "standalone_seconds": 20,
}


# ---------------------------------------------------------------- guard rails

def inside(path: Path) -> Path:
    """Refuse any write outside studio/. The repo's parent folder is off limits."""
    resolved = path.resolve()
    if resolved != STUDIO and STUDIO not in resolved.parents:
        raise SystemExit(f"refusing to write outside {STUDIO}: {resolved}")
    return resolved


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kw)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def load_env() -> None:
    """studio/.env holds keys such as ANTHROPIC_API_KEY for --llm api."""
    env = STUDIO / ".env"
    if not env.is_file():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG.is_file():
        cfg.update({k: v for k, v in json.loads(CONFIG.read_text(encoding="utf-8")).items() if not k.startswith("_")})
    return cfg


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    return {
        "duration": float(data.get("format", {}).get("duration") or 0),
        "video": bool(video),
        "w": int(video.get("width") or 0) if video else 0,
        "h": int(video.get("height") or 0) if video else 0,
        "audio": any(s.get("codec_type") == "audio" for s in data.get("streams", [])),
    }


# ---------------------------------------------------------------- sources

YOUTUBE = re.compile(
    r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?[^\s<>\"']+|shorts/[^\s<>\"']+|live/[^\s<>\"']+|embed/[^\s<>\"']+)|youtu\.be/[^\s<>\"']+)",
    re.I,
)


def first_link(text: str) -> tuple[str, int] | None:
    found = YOUTUBE.search(text)
    if not found:
        return None
    url = found.group(0).rstrip(").,;]}")
    return url, found.start() + len(url)


def download(url: str) -> tuple[Path, str]:
    """Pull a link into studio/sources/. Returns (file, title)."""
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        raise SystemExit("yt-dlp not found. pip install -r studio/requirements.txt")
    vid = re.search(r"(?:v=|/shorts/|/live/|/embed/|youtu\.be/)([\w-]{11})", url)
    name = vid.group(1) if vid else slug(url)
    SOURCES.mkdir(parents=True, exist_ok=True)
    dest = inside(SOURCES / f"{name}.mp4")
    if not dest.is_file():
        print(f"pull {url}")
        run([
            ytdlp, "--no-playlist",
            "-f", "bv*[vcodec^=avc1][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "--merge-output-format", "mp4",
            "--write-info-json",
            "-o", str(dest),
            url,
        ])
    title = name
    for info in (dest.with_suffix(".info.json"), Path(str(dest) + ".info.json")):
        if info.is_file():
            try:
                title = json.loads(info.read_text(encoding="utf-8")).get("title") or title
            except json.JSONDecodeError:
                pass
            break
    return dest, title


def transcribe(video: Path) -> dict:
    """faster-whisper on CPU, cached next to the source inside studio/sources/."""
    cache = inside(SOURCES / f"{video.stem}.transcript.json")
    if cache.is_file():
        print(f"  using cached transcript {cache.name}")
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise SystemExit("faster-whisper is missing. pip install -r studio/requirements.txt") from exc
    WORK.mkdir(parents=True, exist_ok=True)
    wav = inside(WORK / f"{video.stem}.wav")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    print(f"  transcribing with faster-whisper {WHISPER_MODEL}...")
    model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    segs, info = model.transcribe(str(wav), language="en", word_timestamps=True, vad_filter=True, beam_size=1)
    words, segments = [], []
    for seg in segs:
        text = (seg.text or "").strip()
        segments.append({"start": float(seg.start), "end": float(seg.end), "text": text})
        print(f"    [{seg.start:7.1f}-{seg.end:7.1f}] {text[:80]}")
        for w in seg.words or []:
            token = (w.word or "").strip()
            if token:
                words.append({"start": float(w.start), "end": float(w.end), "text": token})
    wav.unlink(missing_ok=True)
    payload = {"source": video.name, "model": f"faster-whisper/{WHISPER_MODEL}",
               "language": getattr(info, "language", "en"), "words": words, "segments": segments}
    SOURCES.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return payload


# ---------------------------------------------------------------- one video

@dataclass
class Job:
    name: str
    skill: skills.Skill
    layout: str
    start: float
    end: float
    words: list[dict]
    cues: list[dict]
    source: Path | None

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def subject(self) -> str:
        return " ".join(w["text"].strip() for w in self.words)


def anim_size(layout: str) -> tuple[int, int]:
    return (W, H // 2) if layout == "split" else (W, H)


def ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def write_captions(job: Job, dest: Path, cfg: dict) -> bool:
    """Yellow-chip captions like the Gudasol shorts, as an ASS file for libass."""
    if not job.cues:
        return False
    if job.layout == "split":
        align, margin = 5, 0  # on the seam between the animation and the talk
    else:
        align, margin = 2, 380  # bottom safe zone
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: Chip,Montserrat,82,&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,1,0,0,0,100,100,0,0,3,18,0,"
        f"{align},60,60,{margin},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for c in job.cues:
        text = str(c["text"]).strip()
        if cfg.get("caption_case") == "upper":
            text = text.upper()
        elif cfg.get("caption_case") == "lower":
            text = text.lower()
        text = text.replace("\\", "").replace("{", "(").replace("}", ")")
        a, b = float(c["start"]) - job.start, float(c["end"]) - job.start
        if b <= 0 or a >= job.duration:
            continue
        lines.append(f"Dialogue: 0,{ass_time(a)},{ass_time(min(b, job.duration))},Chip,,0,0,0,,{text}")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def film(html: Path, out: Path, w: int, h: int, fps: int, duration: float) -> tuple[bool, str]:
    proc = subprocess.run(
        ["node", str(RENDERER), str(html), str(out),
         "--width", str(w), "--height", str(h), "--fps", str(fps), "--duration", f"{duration:.3f}"],
        capture_output=True, text=True, timeout=max(600, int(duration * 40)),
    )
    if proc.returncode != 0 or not out.is_file():
        return False, (proc.stderr or proc.stdout or "render failed")[-3000:]
    return True, ""


def composite(job: Job, anim: Path, work: Path, dest: Path, cfg: dict) -> None:
    dur = f"{job.duration:.3f}"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", anim.name]
    has_src = job.source is not None
    if has_src:
        cmd += ["-ss", f"{job.start:.3f}", "-t", dur, "-i", str(job.source)]
    logo = (STUDIO / cfg["logo"]).resolve() if cfg.get("logo") else None
    if logo and logo.is_file():
        cmd += ["-i", str(logo)]
    filters = []
    if job.layout == "split":
        # Talk on the bottom half, cover-cropped to the center.
        filters.append(f"[1:v]scale={W}:{H // 2}:force_original_aspect_ratio=increase,crop={W}:{H // 2},setsar=1[talk]")
        filters.append("[0:v][talk]vstack=inputs=2[base]")
    else:
        filters.append("[0:v]setsar=1[base]")
    last = "base"
    captions = work / "captions.ass"
    if write_captions(job, captions, cfg):
        fontsdir = str(FONTS).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
        filters.append(f"[{last}]subtitles=captions.ass:fontsdir='{fontsdir}'[cap]")
        last = "cap"
    if logo and logo.is_file():
        li = 2 if has_src else 1
        lw = int(cfg.get("logo_width") or 168)
        filters.append(f"[{li}:v]scale={lw}:-1[logo]")
        filters.append(f"[{last}][logo]overlay=W-w-48:48[lg]")
        last = "lg"
    cmd += ["-filter_complex", ";".join(filters), "-map", f"[{last}]"]
    if has_src and probe(job.source)["audio"]:
        cmd += ["-map", "1:a:0", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", "48000"]
    cmd += ["-t", dur, "-r", str(cfg["fps"]), "-c:v", "libx264", "-preset", "medium", "-crf", "19",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest)]
    run(cmd, cwd=str(work))


def make_one(job: Job, out_dir: Path, cfg: dict, given_page: Path | None = None) -> Path | None:
    out_dir = inside(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    work = inside(WORK / job.name)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    w, h = anim_size(job.layout)
    dest = inside(out_dir / f"{job.name}.mp4")
    page = inside(out_dir / f"{job.name}.html")
    print(f"  {job.name}: skill {job.skill.summary()} layout={job.layout} {job.duration:.1f}s")
    author = Author(cfg["llm"], cfg["model"])
    request = brief(job.skill, job.subject, [
        {**x, "start": float(x["start"]) - job.start} for x in job.words
    ], job.duration, w, h, caption_band=(job.layout != "split"))
    started = time.time()
    try:
        html = given_page.read_text(encoding="utf-8") if given_page else author.write(request)
        anim = work / "anim.mp4"
        for attempt in range(int(cfg["fix_attempts"]) + 1):
            page.write_text(html, encoding="utf-8")
            print(f"    filming {w}x{h} at {cfg['fps']}fps (attempt {attempt + 1})")
            ok, err = film(page, anim, w, h, int(cfg["fps"]), job.duration)
            if ok:
                break
            print(f"    render failed: {err.strip().splitlines()[-1] if err.strip() else 'unknown'}")
            if given_page or attempt >= int(cfg["fix_attempts"]):
                print("    giving up on this video", file=sys.stderr)
                return None
            html = author.fix(err)
        composite(job, anim, work, dest, cfg)
    except (RuntimeError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        print(f"    failed: {str(detail)[-800:]}", file=sys.stderr)
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    meta = {
        "video": dest.name,
        "page": page.name,
        "skill": {"slug": job.skill.slug, "author": job.skill.author, "category": job.skill.category,
                  "tags": list(job.skill.tags), "prompt_file": str(job.skill.prompt_file.relative_to(ROOT)),
                  "post_url": job.skill.post_url, "skillry_url": job.skill.skillry_url},
        "layout": job.layout,
        "source": job.source.name if job.source else None,
        "start": round(job.start, 3),
        "end": round(job.end, 3),
        "transcript": job.subject,
        "model": cfg["model"],
        "llm": "page given" if given_page else author.llm,
        "seconds_to_make": round(time.time() - started, 1),
    }
    inside(out_dir / f"{job.name}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"    wrote {dest.relative_to(ROOT)}")
    return dest


# ---------------------------------------------------------------- runs

def choose_layout(cfg: dict, rng: random.Random, has_picture: bool, forced: str | None) -> str:
    layout = forced or cfg.get("layout") or "split"
    if layout == "random":
        layout = rng.choice(["split", "full"])
    if layout == "split" and not has_picture:
        layout = "full"
    return layout


def plan_source(video: Path, title: str, cfg: dict, args, rng: random.Random, pool: list[skills.Skill]) -> list[Job]:
    info = probe(video)
    print(f"\n{video.name} ({info['duration']:.1f}s {info['w']}x{info['h']})")
    payload = transcribe(video)
    words = payload.get("words") or []
    windows = segment.windows_from_transcript(payload, info["duration"])
    cues = segment.group_words(words, max_words=int(cfg.get("words") or 3))
    cap = float(cfg.get("max_seconds") or segment.MAX_SHORT)
    limit = args.max if args.max is not None else int(cfg.get("max_per_source") or 3)
    print(f"  {len(words)} words, {len(windows)} windows, making up to {limit}")
    jobs: list[Job] = []
    used: set[str] = set()
    base = slug(title) or video.stem
    for n, (a, b) in enumerate(windows, start=1):
        if len(jobs) >= limit:
            break
        if b - a > cap:
            # Keep the opening of a long window, ending on the last finished cue that fits.
            ends = [c["end"] for c in cues if a < c["end"] <= a + cap and segment.thought_complete(c["text"])]
            b = max(ends) if ends else a + cap
        skill = skills.by_slug(pool, args.skill) if args.skill else skills.pick(rng, pool, used, cfg.get("categories"))
        used.add(skill.slug)
        jobs.append(Job(
            name=f"{base}-s{n:02d}-{skill.slug}",
            skill=skill,
            layout=choose_layout(cfg, rng, info["video"], args.layout),
            start=a, end=b,
            words=[w for w in words if float(w["start"]) >= a - 0.05 and float(w["end"]) <= b + 0.05],
            cues=[c for c in cues if c["end"] > a and c["start"] < b],
            source=video,
        ))
    return jobs


def standalone_jobs(count: int, cfg: dict, args, rng: random.Random, pool: list[skills.Skill]) -> list[Job]:
    seconds = float(args.seconds or cfg.get("standalone_seconds") or 20)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    jobs, used = [], set()
    for n in range(1, count + 1):
        skill = skills.by_slug(pool, args.skill) if args.skill else skills.pick(rng, pool, used, cfg.get("categories"))
        used.add(skill.slug)
        jobs.append(Job(f"standalone-{stamp}-{n:02d}-{skill.slug}", skill, "full", 0.0, seconds, [], [], None))
    return jobs


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("inputs", nargs="*", help="local video files or YouTube links (default: first link in pending_videos.txt)")
    ap.add_argument("--plan", action="store_true", help="print windows and picked skills, then stop")
    ap.add_argument("--max", type=int, help="most videos per source (config max_per_source)")
    ap.add_argument("--skill", help="use this skill slug for every video instead of a random one")
    ap.add_argument("--layout", choices=["split", "full", "random"], help="override config layout")
    ap.add_argument("--seed", help="random seed, for a repeatable pick of skills")
    ap.add_argument("--standalone", type=int, metavar="N", help="make N videos from random skills with no talk")
    ap.add_argument("--seconds", type=float, help="length of each standalone video")
    ap.add_argument("--page", type=Path, help="film this HTML page instead of asking Claude (re-render an edited page)")
    ap.add_argument("--llm", choices=["auto", "cli", "api"], help="how to reach Claude (config llm)")
    ap.add_argument("--model", help=f"Claude model (default {DEFAULT_MODEL})")
    args = ap.parse_args()

    load_env()
    cfg = load_config()
    if args.llm:
        cfg["llm"] = args.llm
    if args.model:
        cfg["model"] = args.model
    rng = random.Random(args.seed) if args.seed else random.Random()
    pool = skills.load()
    print(f"{len(pool)} skills in the pool")

    batches: list[tuple[list[Job], Path]] = []
    consumed: str | None = None
    if args.standalone:
        batches.append((standalone_jobs(args.standalone, cfg, args, rng, pool), OUT / "standalone"))
    else:
        inputs = list(args.inputs)
        if not inputs:
            found = first_link(PENDING.read_text(encoding="utf-8")) if PENDING.is_file() else None
            if not found:
                print(f"no link in {PENDING.relative_to(ROOT)} and no input given")
                return 0
            consumed = found[0]
            inputs = [consumed]
        for item in inputs:
            if YOUTUBE.match(item):
                video, title = download(item)
            else:
                video = Path(item).expanduser().resolve()
                if not video.is_file():
                    print(f"skip missing {item}", file=sys.stderr)
                    continue
                title = video.stem
            jobs = plan_source(video, title, cfg, args, rng, pool)
            batches.append((jobs, OUT / (slug(title) or video.stem)))

    made: list[Path] = []
    for jobs, out_dir in batches:
        for job in jobs:
            if args.plan:
                print(f"  plan {job.name} {job.start:.1f}-{job.end:.1f}s ({job.duration:.1f}s) layout={job.layout}"
                      f" skill={job.skill.summary()}")
                continue
            got = make_one(job, out_dir, cfg, args.page.resolve() if args.page else None)
            if got:
                made.append(got)
    shutil.rmtree(WORK, ignore_errors=True)
    if args.plan:
        return 0
    if consumed and made:
        text = PENDING.read_text(encoding="utf-8")
        again = first_link(text)
        if again and again[0] == consumed:
            PENDING.write_text(text[again[1]:].lstrip("\n"), encoding="utf-8")
            print(f"removed the first link from {PENDING.name}")
    print("\nDone:" if made else "\nNo videos made.")
    for p in made:
        print(" ", p.relative_to(ROOT))
    return 0 if made else 1


if __name__ == "__main__":
    sys.exit(main())
