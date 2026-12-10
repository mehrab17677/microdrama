"""Natural speech elements in scripts: sighs, breaths, silences, hesitations.

The script writer writes each line as it should be PERFORMED: inline [tags] from a canonical vocabulary (the ElevenLabs
v3 tag names), ellipses, dashes and written fillers. The clean spoken words (tags removed) stay in dialogue_lines.text,
so captions, word counts, the language check, originality and shot prompts are unaffected; the performed line is kept in
dialogue_lines.tts_text and converted for the TTS model at speech time (the dialect table), so a change of voice model
is a config change. Everything here is off until config `speech_elements.enabled` is true.
"""
from __future__ import annotations

import re

from app.media.providers import setting
from app.text import TAG_RE, strip_tags, tags_in

PAUSE_TAGS = ("pause", "short pause", "long pause")
GAPS = ("none", "short", "medium", "long")


def config() -> dict:
    return setting("speech_elements")


def enabled() -> bool:
    return bool(config().get("enabled"))


def tag_table() -> dict[str, tuple[str, float]]:
    """tag -> (category, extra seconds the performance takes), without the tags switched off in config."""
    cfg = config()
    off = {t.lower() for t in cfg.get("disabled", [])}
    return {tag: (cat, float(sec)) for cat, tags in cfg["tags"].items() for tag, sec in tags.items() if tag not in off}


def validate_text(text: str) -> list[str]:
    """Problems with the tags in one line (not its words: those are checked on the clean text)."""
    found = tags_in(text)
    if not found:
        return ["a line has stray square brackets"] if re.search(r"[\[\]]", text) else []
    if not enabled():
        return ["square-bracket speech tags are switched off (config speech_elements.enabled)"]
    problems: list[str] = []
    table = tag_table()
    unknown = sorted({t for t in found if t not in table})
    if unknown:
        problems.append("unknown or switched-off speech tags: " + ", ".join(f"[{t}]" for t in unknown))
    limit = int(config()["max_tags_per_line"])
    if len(found) > limit:
        problems.append(f"{len(found)} speech tags in one line; the limit is {limit}")
    if not strip_tags(text):
        problems.append("a line cannot be only speech tags")
    if re.search(r"[\[\]]", TAG_RE.sub(" ", text)):
        problems.append("a line has stray square brackets")
    return problems


def validate_density(texts: list[str]) -> list[str]:
    """Tags per 100 spoken words across an episode."""
    words = sum(len(strip_tags(t).split()) for t in texts)
    n = sum(len(tags_in(t)) for t in texts)
    cap = float(config()["max_per_100_words"])
    if words and n * 100 / words > cap:
        return [f"{n} speech tags in {words} words is too many; the limit is {cap:g} per 100 words"]
    return []


def extra_seconds(text: str, gap: str = "none", timing: dict | None = None) -> float:
    """Seconds the performance adds on top of the words: tags, ellipses and dashes, and the silence before the line."""
    if not enabled():
        return 0.0
    cfg = config()
    table = tag_table()
    sec = sum(table[t][1] for t in tags_in(text) if t in table)
    clean = strip_tags(text)
    for mark, s in cfg["punctuation_seconds"].items():
        sec += clean.count(mark) * float(s)
    if gap != "none":
        sec += max(0.0, gap_seconds(gap, timing or {"line_gap": 0.3}) - (timing or {"line_gap": 0.3})["line_gap"])
    return sec


def gap_seconds(gap: str, timing: dict) -> float:
    """The silence before a line: `none` is the ordinary line gap from config `timing`."""
    if gap in (None, "", "none"):
        return float(timing["line_gap"])
    return float(config()["gap_seconds"].get(gap, timing["line_gap"]))


def speech_instructions() -> str:
    """The block added to the writer's rules when speech elements are on."""
    table = tag_table()
    cfg = config()
    by_cat: dict[str, list[str]] = {}
    for tag, (cat, _) in table.items():
        by_cat.setdefault(cat, []).append(f"[{tag}]")
    listing = "\n".join(f"  {cat}: {', '.join(tags)}" for cat, tags in by_cat.items())
    return f"""SPEECH ELEMENTS (make the dialogue sound like people, not a read script)
People rarely speak in clean, complete sentences. Write each line as it should be PERFORMED:
- You may put square-bracket speech tags inside `text`, from this list only:
{listing}
- A tag goes BEFORE the words it colours. At most {cfg['max_tags_per_line']} tags in a line (one delivery or emotion tag at the start plus one reaction such as [sighs] or [pause] where it happens). Never write a line that is only tags.
- Use them sparingly, where the emotion calls for them: no more than {cfg['max_per_100_words']:g} tags per 100 spoken words in the episode. Most lines need none.
- Prefer plain writing for rhythm: an ellipsis (...) for hesitation or trailing off, an em dash (—) for a cut-off or interruption (the next line may start mid-thought), capitals for one stressed word, short written fillers and back-channels that suit the language and the character
  (English: uh, um, you know, I mean, hmm; Bangla: মানে, ইয়ে, আসলে, হুম, আচ্ছা), false starts and repeats ("I— I didn't"), a stammer ("w-what").
- Natural silence between lines: set `gap` on a line to short, medium or long when the beat needs a silence before it (a held look, a reply that takes time). Leave it as none otherwise.
- Match each character's speech_style and the line's emotion. A character who clears their throat before bad news should do it every time, not randomly.
- Tags are English words in brackets even when the dialogue is Bangla; the dialogue itself stays in the series language. Never put a tag inside a name or a brand.
- Do NOT use sound effects or accents as tags (no [gunshot], [applause], [strong accent]); those are handled elsewhere."""


# ------------------------------------------------------------------ per-TTS-model syntax

def dialect_for(backend: str) -> dict:
    table = setting("speech_dialects")
    return table.get(backend) or {"mode": "bracket"}


def render_for_backend(text: str, backend: str) -> str:
    """The performed line in the syntax of the voice model: bracket tags as written, stripped, or mapped to the model's own marks.
    A pause the model has no mark for becomes an ellipsis; a tag it cannot perform is dropped."""
    d = dialect_for(backend)
    mode = d.get("mode", "bracket")
    if mode == "bracket":
        return text
    if mode == "strip":
        return strip_tags(text)
    mapping = {k.lower(): v for k, v in d.get("map", {}).items()}

    def sub(m):
        tag = m.group(1).strip().lower()
        if tag in mapping:
            return f" {mapping[tag]} "
        if tag in PAUSE_TAGS:
            return " ... "
        return " "

    out = re.sub(r"\[([^\[\]]{1,40})\]", sub, text)
    return " ".join(out.split())
