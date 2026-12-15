"""Visible character states (config character_states): prompts, validation, persistence and lookup. Idea from StateWeaver (CC BY-NC 4.0: the idea only).

A state is something a camera can see that changes over the story: an injury, dirt, wet or torn clothes, a prop a character carries, a changed hairstyle.
It holds from a start scene to an end scene (both inclusive; no end = to the end of the series). Mood, knowledge and relationships are NOT states: they stay
in the script. Shots get the states active in their scene (`spec.states`), and keyframes, video prompts and the shot list carry them.
"""
from __future__ import annotations

from app import db
from app.models.story import CharacterStatePlan, EpisodeScript

KINDS = ("injury", "dirt", "wet", "damage", "prop", "hair", "other")
MAX_PER_CHARACTER = 6
MAX_WORDS = 25

STATE_INSTRUCTIONS = """You are the Script Supervisor for continuity of appearance. Read every episode script and list the VISIBLE changes to characters that a
camera must keep showing once they happen: an injury or a bruise, dirt or blood, wet or torn clothes, a prop a character keeps carrying, a changed hairstyle.
Return states: character_code, code (S01, S02 ... per character), kind (injury, dirt, wet, damage, prop, hair or other), description (what the camera sees,
at most 25 words, physical only, no names of other people, no on-screen text), affects_face (true only when the face itself looks different), start
{episode, scene} (the scene where it first shows) and end {episode, scene} (the last scene where it still shows; null if it lasts to the end).
Only list states the scripts make happen. Moods, knowledge, relationships and outfits are NOT states. Return an empty list when nothing visible changes."""


def scene_index(scripts: dict[int, EpisodeScript]) -> set[tuple[int, int]]:
    return {(n, sc.index) for n, s in scripts.items() for sc in s.scenes}


def validate(plan: CharacterStatePlan, character_codes: set[str], scripts: dict[int, EpisodeScript]) -> list[str]:
    problems: list[str] = []
    scenes = scene_index(scripts)
    seen: dict[str, set[str]] = {}
    for st in plan.states:
        tag = f"{st.character_code} {st.code}"
        if st.character_code not in character_codes:
            problems.append(f"{tag}: unknown character")
        if st.kind not in KINDS:
            problems.append(f"{tag}: kind must be one of {', '.join(KINDS)}")
        words = len(st.description.split())
        if not st.description.strip() or words > MAX_WORDS:
            problems.append(f"{tag}: the description needs 1 to {MAX_WORDS} words, not {words}")
        if '"' in st.description:
            problems.append(f"{tag}: no quoted text in a description")
        if (st.start.episode, st.start.scene) not in scenes:
            problems.append(f"{tag}: episode {st.start.episode} scene {st.start.scene} does not exist")
        if st.end is not None:
            if (st.end.episode, st.end.scene) not in scenes:
                problems.append(f"{tag}: episode {st.end.episode} scene {st.end.scene} does not exist")
            elif (st.end.episode, st.end.scene) < (st.start.episode, st.start.scene):
                problems.append(f"{tag}: it ends before it starts")
        codes = seen.setdefault(st.character_code, set())
        if st.code in codes:
            problems.append(f"{tag}: the code is used twice")
        codes.add(st.code)
    for code, codes in seen.items():
        if len(codes) > MAX_PER_CHARACTER:
            problems.append(f"{code} has {len(codes)} states; at most {MAX_PER_CHARACTER}")
    return problems


def persist(series_id, plan: CharacterStatePlan) -> int:
    """Replace the series' states (shots keep their own copy in spec.states, so nothing points at these rows)."""
    chars = {r["code"]: r["id"] for r in db.fetch_all("select id, code from characters where series_id = %s", (series_id,))}
    with db.transaction() as conn:
        conn.execute("delete from character_states where series_id = %s", (series_id,))
        for st in plan.states:
            conn.execute(
                "insert into character_states (series_id, character_id, code, kind, description, affects_face, start_episode, start_scene, end_episode, end_scene)"
                " values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (series_id, chars[st.character_code], st.code, st.kind, st.description.strip(), st.affects_face, st.start.episode, st.start.scene,
                 st.end.episode if st.end else None, st.end.scene if st.end else None))
    return len(plan.states)


def all_states(series_id) -> list[dict]:
    return db.fetch_all("select c.code character_code, c.name, s.code, s.kind, s.description, s.affects_face, s.start_episode, s.start_scene, s.end_episode, s.end_scene"
                        " from character_states s join characters c on c.id = s.character_id where s.series_id = %s order by c.code, s.start_episode, s.start_scene, s.code",
                        (series_id,))


def active(series_id, episode: int, scene: int) -> dict[str, list[dict]]:
    """{character code: [{code, kind, description, affects_face}]} for the states visible in that scene."""
    out: dict[str, list[dict]] = {}
    for s in all_states(series_id):
        start = (s["start_episode"], s["start_scene"])
        end = (s["end_episode"], s["end_scene"]) if s["end_episode"] is not None else None
        if start <= (episode, scene) and (end is None or (episode, scene) <= end):
            out.setdefault(s["character_code"], []).append({"code": s["code"], "kind": s["kind"], "description": s["description"], "affects_face": s["affects_face"]})
    return out


def text_for(states: dict | None, code: str) -> str:
    return "; ".join(x["description"] for x in (states or {}).get(code, []))


def affects_face(states: dict | None) -> bool:
    return any(x.get("affects_face") for xs in (states or {}).values() for x in xs)


def codes(states: dict | None) -> str:
    return ",".join(f"{c}:{x['code']}" for c in sorted(states or {}) for x in states[c])
