"""In-process simulation of the four processes for graph tests: workers, poller, runner."""
from __future__ import annotations

from app import db
from app.graphs.runner import resume_finished_groups
from app.jobs import poller, worker


def run_jobs(limit: int = 100000) -> int:
    n = 0
    while n < limit and worker.run_one("sim"):
        n += 1
    return n


def snapshot(series_id) -> str:
    s = db.fetch_one("select status, current_stage, batch, waiting_group from series where id = %s", (series_id,))
    jobs = db.fetch_all("select status, count(*) n from jobs where series_id = %s group by status order by status", (series_id,))
    cmds = db.fetch_all("select kind, status from graph_commands where series_id = %s order by created_at", (series_id,))
    return f"series={dict(s)} jobs={[(j['status'], j['n']) for j in jobs]} commands={[(c['kind'], c['status']) for c in cmds][-6:]}"


def step(runner) -> int:
    """One turn of everything. Returns how much happened."""
    moved = run_jobs()
    db.execute("update jobs set submitted_at = now() - interval '5 seconds' where status = 'submitted'")  # fal 'finished' a while ago
    moved += poller.tick()["completed"]
    moved += resume_finished_groups()
    moved += runner.process_commands()
    return moved


def _approve_open_story_section(s) -> bool:
    """For tests that only want the finished story: approve the summary and cast sections when they open."""
    if s["status"] == "waiting_gate" and s["current_stage"] in ("gate2_summary", "gate2_cast"):
        from app import decisions

        with db.transaction() as conn:
            decisions.decide_gate(conn, s["id"], s["owner_id"], 2, "approve")
        return True
    return False


def drive(runner, series_id, until, max_turns: int = 600, story: bool = False):
    """Advance until `until(series_row)` is true. Fails with a snapshot if it stalls. `at_gate(2)` means the whole story review is ready
    (the last section is open): the earlier sections are approved on the way."""
    auto = story or getattr(until, "auto_approve_story", False)
    for _ in range(max_turns):
        s = db.fetch_one("select * from series where id = %s", (series_id,))
        if until(s):
            return s
        if auto and _approve_open_story_section(s):
            continue
        if step(runner) == 0:
            s = db.fetch_one("select * from series where id = %s", (series_id,))
            if until(s):
                return s
            if auto and _approve_open_story_section(s):
                continue
            raise AssertionError("stalled: " + snapshot(series_id))
    raise AssertionError("too many turns: " + snapshot(series_id))


STORY_GATES = {"2a": "gate2_summary", "2b": "gate2_cast", "2c": "gate2_script", 2: "gate2_script"}


def at_gate(n):
    """A gate is open. 2a, 2b and 2c are the story-review sections; plain 2 is the last one (the story is complete), approving the earlier ones on the way."""
    stage = STORY_GATES.get(n, f"gate{n}")

    def predicate(s):
        return s["status"] == "waiting_gate" and s["current_stage"] == stage
    predicate.auto_approve_story = n == 2
    return predicate


def is_status(*names):
    return lambda s: s["status"] in names


# ---------------------------------------------------------------- brand assets for ad placement tests

def screen(seed: int, size=(540, 1170)) -> bytes:
    """A made-up picture with a gradient, bars and strokes, so a copy that was redrawn or distorted cannot match it by accident."""
    import io

    import numpy as np
    from PIL import Image, ImageDraw

    rng = np.random.default_rng(seed)
    w, h = size
    px = np.zeros((h, w, 3), dtype=np.uint8)
    px[:] = (rng.integers(40, 200), rng.integers(40, 200), rng.integers(40, 200))
    px += (np.linspace(0, 55, h)[:, None, None]).astype(np.uint8)
    img = Image.fromarray(px)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w, 90), fill=(20, 20, 30))
    for i in range(9):
        y = 140 + i * (h // 14)
        d.rounded_rectangle((30, y, w - 30, y + h // 20), 12, fill=(250, 250, 250))
        d.line((50, y + 20, 50 + int(rng.integers(100, w - 120)), y + 20), fill=(30, 30, 30), width=6)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()
