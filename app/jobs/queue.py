"""Claim one job at a time, fairly across series (guide 7.2)."""
from __future__ import annotations

from app import budget, db
from app.config import get_config
from app.jobs import ledger

CLAIM_LOCK = 7_364_002  # serialises claims so vendor limits are exact
CANDIDATES = 50

_CANDIDATE_SQL = """
select j.* from jobs j
left join series s on s.id = j.series_id
where j.status = 'queued'
  and coalesce(j.vendor, 'local') <> all(%(blocked)s::text[])
  and not (j.kind = 'video_clip' and j.phase = 'submit'
           and coalesce(j.vendor, '') || ':' || coalesce(j.request ->> 'model_key', '') = any(%(blocked_models)s::text[]))
  and not (j.budget_class = 'video' and j.phase = 'submit' and s.status = 'held_budget')
order by (select count(*) from jobs a
          where a.series_id is not distinct from j.series_id and a.status in ('running','submitted')),
         j.priority desc,
         j.created_at
limit %(limit)s
for update of j skip locked
"""


def _blocked_models(c) -> list[str]:
    """'vendor:model_key' pairs whose clip jobs may not be submitted now: the pair already has `model_concurrency` clips running or submitted (MAGI-2 runs one
    generation at a time per Higgsfield account; a clip waiting in Higgsfield's own queue would only age towards the submitted-job timeout). The same model on
    another vendor (MAGI-2 on VOSU) is not limited. A bare model key, as saved before 15 Dec 2026, means Higgsfield. Finalizing a finished clip is never held."""
    try:
        limits = get_config("model_concurrency", c)
    except KeyError:    # a database seeded before this row existed
        from app.config_defaults import CONFIG_DEFAULTS

        limits = CONFIG_DEFAULTS["model_concurrency"][0]
    if not limits:
        return []
    limits = {(k if ":" in k else f"higgsfield:{k}"): v for k, v in limits.items()}
    busy = {r["pair"]: r["n"] for r in c.execute(
        "select coalesce(vendor, '') || ':' || coalesce(request ->> 'model_key', '') pair, count(*) n from jobs"
        " where kind = 'video_clip' and status in ('running','submitted') group by 1").fetchall()}
    return [m for m, limit in limits.items() if busy.get(m, 0) >= limit]


def claim(worker_id: str, conn=None) -> dict | None:
    """Returns the claimed job (now 'running') or None."""
    with ledger._use(conn) as c:
        c.execute("select pg_advisory_xact_lock(%s)", (CLAIM_LOCK,))
        limits = get_config("vendor_concurrency", c)
        busy = {r["vendor"]: r["n"] for r in c.execute(
            "select coalesce(vendor, 'local') vendor, count(*) n from jobs where status in ('running','submitted') group by 1"
        ).fetchall()}
        blocked = [v for v, limit in limits.items() if busy.get(v, 0) >= limit]  # a limit of 0 pauses the vendor
        for job in c.execute(_CANDIDATE_SQL, {"blocked": blocked, "blocked_models": _blocked_models(c), "limit": CANDIDATES}).fetchall():
            if job["budget_class"] == "video" and job["phase"] == "submit" and not budget.charge_at_claim(c, job):
                continue  # leave it queued and select another
            claimed = c.execute(
                "update jobs set status = 'running', locked_by = %s, locked_at = now() where id = %s returning *",
                (worker_id, job["id"]),
            ).fetchone()
            ledger.touch_series(c, claimed["series_id"])
            return claimed
        return None
