"""Chained shots (config last_frame_handoff): which shots start from the real last frame of the shot before them. Pure functions.

The director marks a shot `continues_previous` when it starts the very next instant after the previous shot, with no cut. Code then checks that
the hand-off makes sense: the same scene, set and time of day, at least one character present in both shots in the same outfit, no insert, no
brand or placement shot, no hook shot, a tier that animates a start frame (config handoff_tiers: not the B1 avatar), and at most
`handoff_max_chain` shots per chain. A flag that fails a check is dropped and the shot is rendered the ordinary way from its own keyframe.
"""
from __future__ import annotations

BRAND_KINDS = ("product_in_use", "product_shown", "product_ambient", "logo_in_scene")


def _outfits(spec: dict) -> set[tuple[str, str]]:
    return {(c.get("code"), c.get("outfit_code")) for c in spec.get("characters") or []}


def can_follow(prev: dict, prev_tier: str, spec: dict, tier: str, tiers_allowed) -> str | None:
    """None when `spec` may start from the last frame of `prev`; otherwise the reason it may not."""
    if not spec.get("continues_previous"):
        return "not marked as continuing"
    if spec.get("idx", 0) == 0 or spec.get("is_hook"):
        return "the hook shot opens the episode"
    if "INSERT" in (tier, prev_tier):
        return "an insert has no performance to continue"
    if tier not in tiers_allowed:
        return f"tier {tier} does not start from a frame"
    if spec.get("placement_kind") or prev.get("placement_kind") or spec.get("brand") or prev.get("brand"):
        return "a brand or placement shot is drawn from the real product pictures"
    for key in ("scene_index", "set_code", "time_of_day"):
        if spec.get(key) != prev.get(key):
            return f"the {key.replace('_', ' ')} changes"
    if not _outfits(spec) & _outfits(prev):
        return "no character continues in the same outfit"
    return None


def link(specs: list[dict], tiers: list[str], max_chain: int, tiers_allowed) -> tuple[dict[int, int], list[str]]:
    """{successor idx: predecessor idx} for the shots of one episode in order, and notes on the flags that were dropped."""
    links: dict[int, int] = {}
    notes: list[str] = []
    run = 1
    for i in range(1, len(specs)):
        reason = can_follow(specs[i - 1], tiers[i - 1], specs[i], tiers[i], tiers_allowed)
        if reason is None and run >= max(1, int(max_chain)):
            reason = f"the chain already has {run} shots (handoff_max_chain)"
        if reason is None:
            links[i] = i - 1
            run += 1
        else:
            if specs[i].get("continues_previous"):
                notes.append(f"shot {i}: not chained ({reason})")
            run = 1
    return links, notes


def annotate(specs: list[dict], links: dict[int, int]) -> list[dict]:
    """Copies of the specs with `chain` = {pred, next, rest}: the neighbours in the chain and how many shots follow this one (its priority)."""
    nxt = {p: s for s, p in links.items()}
    out = []
    for i, spec in enumerate(specs):
        if i not in links and i not in nxt:
            out.append({k: v for k, v in spec.items() if k != "chain"})
            continue
        rest, j = 0, i
        while j in nxt:
            rest, j = rest + 1, nxt[j]
        out.append({**spec, "chain": {"pred": links.get(i), "next": nxt.get(i), "rest": rest}})
    return out


def frame_time(planned: float, clip_seconds: float, fps: float | None) -> float:
    """Where the next shot starts: the last frame the viewer sees. The compile trims each clip to its planned length, so that is the frame just before
    min(planned, clip length)."""
    step = 1.0 / (fps or 24.0)
    return max(0.0, min(float(planned), float(clip_seconds)) - step)
