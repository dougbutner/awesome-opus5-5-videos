"""Find where each video starts and ends: transcript words to finished-thought windows.

Ported from Gudasol-AI-Clone tools/make_shorts.py so the windows land in the
same places. Clip length and pause rules live here for every run.
"""

from __future__ import annotations

import re

BREATH_PAUSE = 0.70
IDEA_PAUSE = 2.15
SCENE_PAUSE = 8.50
MIN_SHORT = 15.0
MIN_WORDS = 5
MAX_SHORT = 180.0
PREFER_LONG = 85.0

INCOMPLETE_TAILS = {
    "a", "an", "the", "and", "or", "but", "so", "because", "if", "when", "while",
    "to", "of", "in", "on", "for", "with", "as", "at", "from", "by", "into",
    "that", "which", "who", "whom", "whose", "my", "our", "your", "their",
    "it's", "its", "we're", "i've", "i'm", "that's", "there's", "just", "very",
    "this", "these", "those", "also", "then", "than", "like", "about",
}
STOPWORDS = INCOMPLETE_TAILS | {
    "i", "we", "you", "he", "she", "it", "they", "me", "us", "them", "be", "is",
    "are", "was", "were", "been", "being", "have", "has", "had", "do", "did",
    "does", "not", "no", "yes", "can", "could", "would", "should", "will",
    "what", "how", "where", "why", "who", "all", "each", "more", "some", "any",
    "out", "up", "down", "over", "really", "kind", "get", "got", "go", "going",
}
TOPIC_START = re.compile(
    r"^\s*("
    r"anyway |another |meanwhile |"
    r"i'?ve been |right now "
    r")",
    re.I,
)
CONTINUE_START = re.compile(
    r"^\s*(that's |that is |and |our ability |because |which |"
    r"so that |to be |to choose |i choose |connecting |we need )",
    re.I,
)


def group_words(segments: list[dict], max_words: int = 3, max_secs: float = 1.35) -> list[dict]:
    cues, buf = [], []
    for seg in segments:
        word = str(seg.get("text", "")).strip()
        if not word:
            continue
        buf.append(seg)
        dur = float(buf[-1]["end"]) - float(buf[0]["start"])
        if len(buf) >= max_words or dur >= max_secs or word[-1:] in ".!?":
            cues.append(
                {
                    "start": float(buf[0]["start"]),
                    "end": float(buf[-1]["end"]),
                    "text": " ".join(s["text"].strip() for s in buf),
                }
            )
            buf = []
    if buf:
        cues.append(
            {
                "start": float(buf[0]["start"]),
                "end": float(buf[-1]["end"]),
                "text": " ".join(s["text"].strip() for s in buf),
            }
        )
    for i, c in enumerate(cues):
        if c["end"] <= c["start"]:
            c["end"] = c["start"] + 0.45
        if i + 1 < len(cues):
            c["end"] = min(cues[i + 1]["start"], max(c["end"], c["start"] + 0.35))
    return cues


def _norm_token(text: str) -> str:
    return re.sub(r"[^a-z0-9']+", "", text.lower())


def _content_tokens(text: str) -> set[str]:
    return {t for t in (_norm_token(w) for w in text.split()) if t and t not in STOPWORDS and len(t) > 2}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def thought_complete(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    if stripped[-1] in ".?!":
        return True
    last = _norm_token(stripped.split()[-1])
    return last not in INCOMPLETE_TAILS and len(stripped.split()) >= 6


def topic_shift_score(prev_text: str, next_text: str, gap: float) -> float:
    score = 0.0
    if gap >= IDEA_PAUSE:
        score += 2.2
    if gap >= SCENE_PAUSE:
        score += 2.5
    if TOPIC_START.search(next_text or ""):
        score += 2.4
    if CONTINUE_START.search(next_text or ""):
        score -= 2.2
    prev_c = _content_tokens(prev_text)
    next_c = _content_tokens(next_text)
    sim = _jaccard(prev_c, next_c)
    if sim < 0.08 and (prev_c and next_c):
        score += 2.0
    elif sim < 0.16:
        score += 1.0
    if thought_complete(prev_text):
        score += 0.6
    else:
        score -= 2.8
    return score


def _split_internal_topic_starts(units: list[dict]) -> list[dict]:
    """Break a run-on unit when a new subject starts mid-thought."""
    out: list[dict] = []
    for unit in units:
        ws = unit.get("words") or []
        if len(ws) < 12:
            out.append(unit)
            continue
        cuts = [0]
        for i in range(5, len(ws) - 3):
            snippet = " ".join(w["text"] for w in ws[i : i + 8])
            prev = " ".join(w["text"] for w in ws[:i])
            if TOPIC_START.search(snippet) and thought_complete(prev) and i - cuts[-1] >= 8:
                cuts.append(i)
        cuts.append(len(ws))
        if len(cuts) == 2:
            out.append(unit)
            continue
        for a, b in zip(cuts, cuts[1:]):
            part = ws[a:b]
            if len(part) < MIN_WORDS:
                continue
            out.append(
                {
                    "start": float(part[0]["start"]),
                    "end": float(part[-1]["end"]),
                    "text": " ".join(w["text"].strip() for w in part),
                    "gap_after": unit.get("gap_after", 0.0) if b == len(ws) else 0.45,
                    "words": part,
                }
            )
    return out


def thought_units(words: list[dict]) -> list[dict]:
    """Group words into finished thoughts using pauses and trailing grammar."""
    if not words:
        return []
    units: list[dict] = []
    buf = [words[0]]
    for prev, cur in zip(words, words[1:]):
        gap = float(cur["start"]) - float(prev["end"])
        text = " ".join(w["text"].strip() for w in buf)
        complete = thought_complete(text)
        idea_break = gap >= IDEA_PAUSE or (complete and gap >= BREATH_PAUSE)
        if idea_break and not (not complete and gap < SCENE_PAUSE):
            units.append(
                {
                    "start": float(buf[0]["start"]),
                    "end": float(buf[-1]["end"]),
                    "text": text,
                    "gap_after": gap,
                    "words": list(buf),
                }
            )
            buf = [cur]
        else:
            buf.append(cur)
    if buf:
        units.append(
            {
                "start": float(buf[0]["start"]),
                "end": float(buf[-1]["end"]),
                "text": " ".join(w["text"].strip() for w in buf),
                "gap_after": 0.0,
                "words": list(buf),
            }
        )
    units = [u for u in units if len(u["text"].split()) >= MIN_WORDS]
    return _split_internal_topic_starts(units)


def windows_from_words(words: list[dict], duration: float) -> list[tuple[float, float]]:
    return windows_from_transcript({"words": words}, duration)


def windows_from_transcript(payload: dict, duration: float) -> list[tuple[float, float]]:
    """Cut on finished ideas. Long pauses and topic shifts split; otherwise keep going (longer is better)."""
    words = payload.get("words") or []
    units = thought_units(words)
    if not units:
        return []

    windows: list[tuple[float, float]] = []
    start_i = 0
    while start_i < len(units):
        end_i = start_i
        while end_i + 1 < len(units):
            nxt = units[end_i + 1]
            a = max(0.0, float(units[start_i]["start"]) - 0.08)
            b_now = min(duration, float(units[end_i]["end"]) + 0.12)
            b_next = min(duration, float(nxt["end"]) + 0.12)
            cur_len = b_now - a
            next_len = b_next - a
            gap = float(units[end_i].get("gap_after") or (nxt["start"] - units[end_i]["end"]))
            shift = topic_shift_score(units[end_i]["text"], nxt["text"], gap)
            complete = thought_complete(units[end_i]["text"])

            if next_len > MAX_SHORT:
                break
            if cur_len < MIN_SHORT:
                end_i += 1
                continue
            strong = (
                gap >= SCENE_PAUSE
                or (complete and gap >= 3.2 and shift >= 2.8)
                or (complete and bool(TOPIC_START.search(nxt["text"] or "")) and cur_len >= PREFER_LONG)
            )
            very_strong = gap >= SCENE_PAUSE or (
                bool(TOPIC_START.search(nxt["text"] or "")) and complete
            )
            if cur_len < PREFER_LONG:
                if very_strong:
                    break
                end_i += 1
                continue
            if strong:
                break
            if cur_len >= 120 and complete and gap >= IDEA_PAUSE:
                break
            if cur_len >= 155 and complete:
                break
            end_i += 1

        a = max(0.0, float(units[start_i]["start"]) - 0.08)
        b = min(duration, float(units[end_i]["end"]) + 0.12)
        if b - a > MAX_SHORT:
            # Walk back to the last complete thought that still fits.
            fit = end_i
            while fit > start_i:
                bb = min(duration, float(units[fit]["end"]) + 0.12)
                if bb - a <= MAX_SHORT and thought_complete(units[fit]["text"]):
                    b = bb
                    end_i = fit
                    break
                fit -= 1
            else:
                b = min(a + MAX_SHORT, duration)
        if b - a >= MIN_SHORT:
            windows.append((a, b))
        start_i = end_i + 1

    # Fold a leftover tail under 15s into the previous short when it fits.
    if len(windows) >= 2:
        a, b = windows[-1]
        if b - a < MIN_SHORT:
            pa, _ = windows[-2]
            if b - pa <= MAX_SHORT:
                windows[-2] = (pa, b)
                windows.pop()
    return [(a, b) for a, b in windows if MIN_SHORT <= (b - a) <= MAX_SHORT]


