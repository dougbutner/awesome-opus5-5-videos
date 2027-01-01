# Studio: talks into shorts, each drawn from a random skill

This folder rebuilds the video half of the Gudasol-AI-Clone pipeline inside this
repo. It pulls a long talk, transcribes it, cuts it where a thought finishes,
and renders a 9:16 short for each cut. The difference: every short is drawn by
Claude from one of this repo's Opus 5.5 prompts (the "skills"), picked at random.
Nothing here posts or uploads anything.

## How one video is made

1. **Source.** The first YouTube link in `pending_videos.txt`, or a file or link
   you pass. Downloads go to `studio/sources/`.
2. **Transcript.** faster-whisper `base.en` on the CPU, cached as
   `studio/sources/<id>.transcript.json`.
3. **Windows.** `segment.py` is the Gudasol thought-unit cutter (pauses, finished
   sentences, topic shifts; 15 s to 3 min). Windows longer than `max_seconds` keep
   their opening, ending on a finished cue.
4. **Skill.** `skills.py` picks one prompt at random from `data/videos.json`
   (483 usable: partial prompts and AI-image prompts are skipped). One run never
   repeats a skill while unused ones remain.
5. **Page.** Claude gets the skill prompt, the excerpt and its word timings, and
   writes one self-contained HTML animation with a `window.__seek(t)` contract.
6. **Filming.** `render_html.mjs` opens the page in headless Chromium on a
   virtual clock and films it frame by frame. If the page throws, the error goes
   back to Claude for a fix (`fix_attempts`, default 2).
7. **Composite.** ffmpeg puts it together with the talk's audio (loudness
   normalised), yellow-chip captions (3 words, upper case, like the Gudasol
   shorts) and the logo in a corner.

Layouts (`layout` in `config.json`, or `--layout`):

- `split`: the skill's animation on top, the talk cover-cropped below, captions on the seam.
- `full`: the animation fills the frame and the talk is heard, not seen.
- `random`: either, per video.

Each video lands in `studio/out/<talk-title>/` with three files: the `.mp4`, the
`.html` page Claude wrote, and a `.json` that names the skill, its prompt file,
the window and the transcript.

## Setup (once)

```bash
pip install -r studio/requirements.txt
cd studio && npm install && npx playwright install chromium && cd ..
```

ffmpeg must be on PATH (with libass, which Homebrew's ffmpeg has).

Claude is reached through the `claude` command (Claude Code) by default, so no
API key is needed if you are signed in there. To use the API instead, put
`ANTHROPIC_API_KEY=...` in `studio/.env` and pass `--llm api`.

## Run

```bash
python3 studio/make_videos.py                        # first link in pending_videos.txt
python3 studio/make_videos.py ~/talks/talk.mp4       # a local file
python3 studio/make_videos.py "https://youtu.be/…"   # a link
python3 studio/make_videos.py --plan                 # windows and skills only
python3 studio/make_videos.py --standalone 3         # 3 videos from random skills, no talk
python3 studio/make_videos.py --skill ror-fly-880547 --max 1 talk.mp4
python3 studio/make_videos.py --page studio/out/x/x.html --max 1 talk.mp4   # re-film an edited page
```

`--seed` makes the skill picks repeatable. `--max` caps videos per source.
When a run from `pending_videos.txt` makes at least one video, that link is
removed from the file, as in Gudasol.

## Where files go

Everything the studio writes stays inside `studio/`: `sources/`, `out/` and a
scratch `.work/` folder that is deleted after each video. `make_videos.py`
refuses any write that resolves outside `studio/`, so nothing lands in the
folder that holds this repo. All three folders are gitignored.

## What was left out from Gudasol

- Posting, scheduling, approvals, the CEO loop, analytics and the strategy sheet.
- Face-following crops: Gudasol uses a macOS Vision helper (`detect_faces.swift`).
  Here the talk is center-cropped.
- Effects, hooks and end cards. The skill's animation takes their place.

## Logo

`assets/logos/EASY.png` comes from Gudasol-AI-Clone. Its license asks that any
video using Gudasol's likeness show one of its logos, unaltered, in a corner,
so the default config keeps it on. Set `"logo": null` for talks that are not
Gudasol's. The font is Montserrat (SIL Open Font License, `assets/fonts/OFL.txt`).
