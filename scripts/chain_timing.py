"""How long clips and lip-syncs really take, per model and vendor, and what that means for chained shots. Reads the job ledger only (free).

    python -m scripts.chain_timing [--days 14]

Prints the median and 90th percentile minutes from submission to the vendor's answer for each (kind, vendor, model), and the serial time of one chain link
(clip + lip-sync) times handoff_max_chain, so the chain length can be chosen from measured numbers (docs/CHAINED_SHOTS.md).
"""
from __future__ import annotations

import argparse
import statistics


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args(argv)

    from app import db
    from app.media.providers import setting

    rows = db.fetch_all(
        "select kind, coalesce(vendor, '') vendor, coalesce(request ->> 'model_key', endpoint, '') model,"
        " extract(epoch from (finished_at - submitted_at)) / 60.0 minutes from jobs"
        " where kind in ('video_clip', 'lipsync') and status = 'succeeded' and submitted_at is not null and finished_at is not null"
        " and created_at > now() - make_interval(days => %s) and request ->> 'arguments' is not null", (args.days,))
    groups: dict[tuple, list[float]] = {}
    for r in rows:
        if not str(r["model"]).startswith("dry"):
            groups.setdefault((r["kind"], r["vendor"], r["model"]), []).append(float(r["minutes"]))
    if not groups:
        print("no finished clip or lip-sync jobs in that period")
        return 0
    print(f"{'kind':10} {'vendor':10} {'model':45} {'n':>4} {'median':>8} {'p90':>8}  (minutes, submit to answer)")
    medians: dict[str, float] = {}
    for (kind, vendor, model), xs in sorted(groups.items()):
        med = statistics.median(xs)
        medians[kind] = max(medians.get(kind, 0.0), med)
        print(f"{kind:10} {vendor:10} {model[:45]:45} {len(xs):>4} {med:>8.1f} {_pct(xs, 0.9):>8.1f}")
    link = medians.get("video_clip", 0.0) + medians.get("lipsync", 0.0)
    n = int(setting("handoff_max_chain"))
    print(f"\none chain link (slowest median clip + lip-sync): about {link:.1f} min; a chain of {n} shots: about {link * n:.1f} min of serial time")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
