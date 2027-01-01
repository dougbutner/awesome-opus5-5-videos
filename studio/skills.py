"""The skills: every full Opus 5.5 prompt in data/videos.json.

Each video the studio makes is written from one skill picked at random. A
skill is a creator's original prompt plus its category and tech tags.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "data" / "videos.json"

# Prompts that lean on generated images cannot be rebuilt from code alone.
SKIP_TAGS = {"ai-image"}
MIN_PROMPT_CHARS = 40


@dataclass(frozen=True)
class Skill:
    slug: str
    author: str
    category: str
    tags: tuple[str, ...]
    prompt: str
    post_url: str
    skillry_url: str

    @property
    def prompt_file(self) -> Path:
        return ROOT / "prompts" / f"{self.slug}.md"

    def summary(self) -> str:
        tags = ", ".join(self.tags) or "no tags"
        return f"{self.slug} (@{self.author}, {self.category}, {tags})"


def load(path: Path = CATALOG) -> list[Skill]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    out: list[Skill] = []
    for row in rows:
        prompt = (row.get("prompt") or "").strip()
        tags = tuple(row.get("tech_tags") or ())
        if row.get("prompt_partial") or len(prompt) < MIN_PROMPT_CHARS:
            continue
        if SKIP_TAGS & set(tags):
            continue
        out.append(
            Skill(
                slug=row["slug"],
                author=row.get("author") or "",
                category=row.get("category") or "",
                tags=tags,
                prompt=prompt,
                post_url=row.get("post_url") or "",
                skillry_url=row.get("skillry_url") or "",
            )
        )
    return out


def pick(
    rng: random.Random,
    pool: list[Skill],
    avoid: set[str] | None = None,
    categories: list[str] | None = None,
) -> Skill:
    """One skill at random. Skips slugs already used in this run when it can."""
    choices = [s for s in pool if not categories or s.category in categories]
    if not choices:
        raise ValueError(f"no skills in categories {categories}")
    fresh = [s for s in choices if s.slug not in (avoid or set())]
    return rng.choice(fresh or choices)


def by_slug(pool: list[Skill], slug: str) -> Skill:
    for s in pool:
        if s.slug == slug:
            return s
    raise KeyError(f"no usable skill named {slug} (partial prompts and ai-image prompts are skipped)")
