"""Ask Claude to write one animation page from a skill.

Two ways to reach Claude, chosen with --llm:
  cli  the `claude` command (Claude Code), signed in on this machine. No API key.
  api  the Anthropic API through the `anthropic` package and ANTHROPIC_API_KEY.
  auto cli when `claude` is on PATH, otherwise api.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from skills import Skill

DEFAULT_MODEL = "claude-opus-5-5"
MAX_SKILL_CHARS = 6000

SYSTEM = (
    "You write self-contained HTML animation pages that are filmed frame by frame "
    "into a video. You answer with one complete HTML document in a single ```html "
    "code block and nothing else."
)

BRIEF = """Below is a creator's prompt that produced a viral video made with Claude Opus 5.5.
Treat it as a style and technique brief, the "skill" for this video. Keep its look,
motion language and technique, but make it about the talk excerpt that follows.

=== SKILL: {slug} by @{author} ({category}; {tags}) ===
{prompt}
=== END SKILL ===

=== TALK EXCERPT ({duration:.1f}s, spoken over the video) ===
{subject}
=== END TALK EXCERPT ===

Spoken words with their times in seconds (from 0), for syncing beats:
{beats}

Write the page under these rules. They win over anything in the skill:
1. The page is exactly {width}x{height} CSS pixels: html and body have no margin, no
   scrollbars, overflow hidden, and an opaque background. Nothing is interactive and
   there is no audio. Nothing waits for a click.
2. The animation runs for {duration:.2f} seconds and must look finished and good on
   every frame from 0 to the end, with a clear visual hook in the first second.
3. It must be deterministic. Define `window.__seek = function (t) {{ ... }}` that draws
   the exact frame for time t seconds, synchronously. Derive all motion from t, use a
   seeded random generator rather than Math.random, and do not depend on wall-clock
   time. The filming harness calls __seek with increasing t, one call per frame.
   requestAnimationFrame, timers and CSS animations are also stepped on a virtual clock,
   but __seek is what the harness relies on.
4. Do not draw subtitles or a transcript; captions are burned on afterwards.{caption_zone}
   Short keyword titles or labels that fit the skill's style are welcome.
5. Prefer vanilla Canvas 2D, SVG, CSS or WebGL. If you truly need a library, load it
   from https://cdn.jsdelivr.net with a pinned version. No other network requests, no
   external images, fonts from system stacks only.
6. Set `window.__ready = true` once everything is loaded and __seek can be called.
"""

FIX = """The page you wrote failed when it was filmed:
{error}

Answer with the whole corrected HTML document in a single ```html code block."""


def _beats(words: list[dict], limit: int = 260) -> str:
    rows = [f"{float(w['start']):.2f} {str(w['text']).strip()}" for w in words[:limit]]
    if len(words) > limit:
        rows.append(f"... {len(words) - limit} more words")
    return "\n".join(rows) or "(no words)"


def brief(
    skill: Skill,
    subject: str,
    words: list[dict],
    duration: float,
    width: int,
    height: int,
    caption_band: bool,
) -> str:
    prompt = skill.prompt
    if len(prompt) > MAX_SKILL_CHARS:
        prompt = prompt[:MAX_SKILL_CHARS] + "\n[... skill prompt trimmed ...]"
    zone = (
        " Keep the bottom 22% of the frame calmer and free of key detail, because the"
        " captions sit there."
        if caption_band
        else ""
    )
    return BRIEF.format(
        slug=skill.slug,
        author=skill.author,
        category=skill.category,
        tags=", ".join(skill.tags) or "no tags",
        prompt=prompt,
        subject=subject or "(no speech in this excerpt)",
        duration=duration,
        beats=_beats(words),
        width=width,
        height=height,
        caption_zone=zone,
    )


def extract_html(text: str) -> str:
    found = re.findall(r"```(?:html)?\s*\n(.*?)```", text, re.S | re.I)
    if found:
        return max(found, key=len).strip()
    start = text.lower().find("<!doctype")
    if start < 0:
        start = text.lower().find("<html")
    if start >= 0:
        return text[start:].strip()
    raise ValueError("Claude's answer had no HTML document")


def backend(name: str) -> str:
    if name == "auto":
        return "cli" if shutil.which("claude") else "api"
    if name not in {"cli", "api"}:
        raise ValueError(f"unknown --llm {name}")
    return name


class Author:
    """One conversation per video, so a failed render can be sent back for a fix."""

    def __init__(self, llm: str = "auto", model: str = DEFAULT_MODEL, timeout: int = 900):
        self.llm = backend(llm)
        self.model = model
        self.timeout = timeout
        self.turns: list[dict] = []

    def write(self, request: str) -> str:
        self.turns = [{"role": "user", "content": request}]
        return self._ask()

    def fix(self, error: str) -> str:
        self.turns.append({"role": "user", "content": FIX.format(error=error[-3000:])})
        return self._ask()

    def _ask(self) -> str:
        text = self._cli() if self.llm == "cli" else self._api()
        self.turns.append({"role": "assistant", "content": text})
        return extract_html(text)

    def _cli(self) -> str:
        claude = shutil.which("claude")
        if not claude:
            raise RuntimeError("the claude command is not on PATH; install Claude Code or use --llm api")
        # The CLI has no message list, so earlier turns ride along as a transcript.
        if len(self.turns) == 1:
            prompt = self.turns[0]["content"]
        else:
            parts = []
            for t in self.turns:
                who = "YOU WROTE" if t["role"] == "assistant" else "REQUEST"
                parts.append(f"=== {who} ===\n{t['content']}")
            prompt = "\n\n".join(parts)
        proc = subprocess.run(
            [
                claude, "-p",
                "--model", self.model,
                "--output-format", "text",
                "--tools", "",
                "--system-prompt", SYSTEM,
            ],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"claude -p failed: {(proc.stderr or proc.stdout)[-600:]}")
        return proc.stdout

    def _api(self) -> str:
        try:
            import anthropic
        except ImportError as exc:
            raise RuntimeError("pip install anthropic, or use --llm cli") from exc
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY is not set (put it in studio/.env)")
        client = anthropic.Anthropic()
        # Streaming keeps a long page under HTTP timeouts. Server-side fallbacks
        # re-run a declined request on another model inside the same call.
        with client.beta.messages.stream(
            model=self.model,
            max_tokens=64000,
            system=SYSTEM,
            messages=self.turns,
            output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            message = stream.get_final_message()
        if message.stop_reason == "refusal":
            raise RuntimeError("Claude declined this skill; pick another")
        if message.stop_reason == "max_tokens":
            raise RuntimeError("the page ran past max_tokens")
        return "".join(b.text for b in message.content if b.type == "text")
