"""Which vendor renders which video model, and at which quality (config rows video_vendors, video_failover, pilot_quality, pilot_draft_resolution).

The model keys (happy_wan, magi_2, seedance_2_0_i2v, seedance_2_0_ref) name the MODEL, whatever host runs it, so learned rules and camera
counters carry over when a model moves between Higgsfield and fal. The vendor is a separate setting.
"""
from __future__ import annotations

from app.config import get_config

FAL, HIGGSFIELD, VOSU = "fal", "higgsfield", "vosu"
NO_DRAFT_MODEL_KEYS = {"magi_2", "seedance_2_0_ref"}   # no cheaper tier on Higgsfield: also in app/vendors/higgsfield.py
NO_DRAFT_BY_VENDOR = {HIGGSFIELD: NO_DRAFT_MODEL_KEYS, FAL: NO_DRAFT_MODEL_KEYS, VOSU: set()}   # MAGI-2 has 720p on VOSU (model_options, 15 Dec 2026)
SUCCEEDS = {"happy_wan": "kling_v4", "magi_2": "kling_v3_pro"}   # the model each one replaced on 10 Dec 2026 (see video_vendor)


def setting(key: str):
    """A config row, or the shipped default when this database was seeded before the row existed."""
    try:
        return get_config(key)
    except KeyError:
        from app.config_defaults import CONFIG_DEFAULTS

        return CONFIG_DEFAULTS[key][0]


def video_vendor(model_key: str) -> str:
    """'vosu', 'higgsfield' or 'fal' for a video model key. Models not listed (the avatar and both lip-sync engines) are fal only."""
    row = setting("video_vendors") or {}
    vendor = row.get(model_key)
    if vendor is None and model_key in SUCCEEDS:   # a row saved before Happy Wan and MAGI-2: the operator's choice for the Kling model they replaced still applies
        vendor = row.get(SUCCEEDS[model_key])
    vendor = vendor or FAL
    if vendor == HIGGSFIELD:
        from app.vendors import higgsfield

        if model_key not in higgsfield.ENDPOINT_BY_MODEL_KEY:   # a model Higgsfield does not offer cannot be routed there
            return FAL
    if vendor == VOSU and model_key not in (setting("vosu_models") or {}):   # nor a model with no VOSU id
        return FAL
    return vendor if vendor in (FAL, HIGGSFIELD, VOSU) else FAL


def failover_enabled() -> bool:
    return bool(setting("video_failover"))


def pilot_quality() -> str:
    return "draft" if str(setting("pilot_quality")) == "draft" else "final"


def draft_resolution() -> str:
    return str(setting("pilot_draft_resolution"))


def clip_quality(batch: str, spec: dict | None, model_key: str | None = None) -> str:
    """'draft' for a pilot clip while pilot_quality is draft, else 'final'. A brand placement shot is always final: the pilot approval is where the
    client checks the real product, so the picture must be at full quality. A shot marked quality=final (re-rendered after approval) is final.
    A model with no cheaper tier on its vendor (MAGI-2 on Higgsfield: 1080p only) is always final, so the pilot is not rendered a second time at the same quality."""
    spec = spec or {}
    if batch != "pilot" or pilot_quality() != "draft" or spec.get("brand") or spec.get("quality") == "final":
        return "final"
    if model_key is not None and model_key in NO_DRAFT_BY_VENDOR.get(video_vendor(model_key), NO_DRAFT_MODEL_KEYS):
        return "final"
    return "draft"
