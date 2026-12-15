"""Worker process: claims jobs and runs their handlers (guide 7.3)."""
from __future__ import annotations

import logging
import os
import socket
import threading
import time

from app.config import get_settings
from app.jobs import ledger, queue
from app.jobs.errors import AmbiguousSubmit, PermanentError, TransientError
from app.jobs.handlers import get_handler, is_async

log = logging.getLogger("worker")
BACKOFF_SECONDS = (2, 4, 8, 16, 32)  # retry in place, at most 5 times, attempt unchanged
_sleep = time.sleep  # replaced in tests


def _call_with_retry(fn, job: dict):
    for i in range(len(BACKOFF_SECONDS) + 1):
        try:
            return fn(job)
        except TransientError as exc:
            if i == len(BACKOFF_SECONDS):
                raise PermanentError(f"gave up after {len(BACKOFF_SECONDS)} retries: {exc}") from exc
            log.warning("job %s transient error (%s); retry %d in %ds", job["id"], exc, i + 1, BACKOFF_SECONDS[i])
            _sleep(BACKOFF_SECONDS[i])


def process(job: dict) -> None:
    """Run one claimed job to its next state."""
    handler = None
    ctx = {"series_id": job.get("series_id"), "job_id": job["id"], "kind": job["kind"], "vendor": job.get("vendor")}
    started = time.monotonic()
    log.info("job started", extra=ctx)
    try:
        handler = get_handler(job["kind"])
        if job["phase"] == "finalize":
            ledger.succeed(job["id"], _call_with_retry(handler.finalize, job))
        elif is_async(handler):
            _record_submitted(job, _call_with_retry(handler.submit, job))
        else:
            ledger.succeed(job["id"], _call_with_retry(handler.run, job))
        log.info("job finished", extra={**ctx, "duration_ms": round((time.monotonic() - started) * 1000)})
    except AmbiguousSubmit as exc:
        if ledger.guard_on():
            log.error("job parked as ambiguous: %s", exc, extra=ctx)
            ledger.park_ambiguous(job["id"], str(exc))
        else:
            log.warning("job failed: %s", exc, extra=ctx)
            _failed(job, handler, str(exc))
    except PermanentError as exc:
        log.warning("job failed: %s", exc, extra=ctx)
        _failed(job, handler, str(exc))
    except Exception as exc:  # noqa: BLE001 - a bug in a handler must not leave the job stuck
        log.exception("job crashed", extra=ctx)
        _failed(job, handler, f"{type(exc).__name__}: {exc}")


def _record_submitted(job: dict, vendor_request_id: str) -> None:
    """The vendor accepted the request: record its id. A database error here would otherwise lose the id of a paid job, so it is retried; if it still
    fails, the job is parked as ambiguous with the id in its error text (requeue_stale_running would park it anyway, without the id)."""
    for wait in (0, 1, 2, 4):
        _sleep(wait)
        try:
            ledger.mark_submitted(job["id"], vendor_request_id)
            return
        except Exception:  # noqa: BLE001
            log.exception("could not record vendor request %s for job %s", vendor_request_id, job["id"])
    ledger.park_ambiguous(job["id"], f"the vendor accepted this request as {vendor_request_id}, but the id could not be recorded")


def _failed(job: dict, handler, message: str) -> None:
    """Fail the job, then let the handler update its own rows (optional on_failure(job, error))."""
    if ledger.fail(job["id"], message) and handler is not None and hasattr(handler, "on_failure"):
        try:
            handler.on_failure(job, message)
        except Exception:  # noqa: BLE001
            log.exception("on_failure hook failed for job %s", job["id"])


def run_one(worker_id: str) -> bool:
    """Claim and process one job. Returns False when nothing was claimable."""
    job = queue.claim(worker_id)
    if job is None:
        return False
    process(job)
    return True


def _loop(worker_id: str) -> None:
    while True:
        try:
            if not run_one(worker_id):
                time.sleep(1.0)
        except Exception:  # noqa: BLE001
            log.exception("worker loop error")
            time.sleep(2.0)


def main() -> None:
    from app import logging_setup

    logging_setup.setup()
    from app.jobs.handlers import load_builtin

    load_builtin()
    n = get_settings().worker_concurrency
    base = f"{socket.gethostname()}:{os.getpid()}"
    log.info("worker %s starting %d thread(s)", base, n)
    threads = [threading.Thread(target=_loop, args=(f"{base}:{i}",), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
