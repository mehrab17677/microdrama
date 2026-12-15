"""The production page lists paid submissions whose outcome is unknown ('ambiguous'); only the admin resends or fails them."""
from test_phase5 import client, env, start  # noqa: F401 (fixtures)

from app import db
from app.jobs import ledger
from app.models.enums import JobKind


def test_the_production_page_lists_an_ambiguous_job_and_only_the_admin_resolves_it(env):
    owner = client()
    sid = start(owner)
    j = ledger.enqueue(JobKind.video_clip, series_id=sid, vendor="vosu", request={"n": 1})
    db.execute("update jobs set status = 'running' where id = %s", (j["id"],))
    ledger.park_ambiguous(j["id"], "VOSU: ReadTimeout after sending")
    page = owner.get(f"/productions/{sid}")
    assert "unknown outcome" in page.text and "VOSU: ReadTimeout after sending" in page.text and "The admin decides" in page.text
    assert owner.post(f"/productions/{sid}/jobs/{j['id']}/resolve", data={"action": "fail"}).status_code == 403
    admin = client("admin@x.io")
    assert "Send it again (may charge twice)" in admin.get(f"/productions/{sid}").text
    assert admin.post(f"/productions/{sid}/jobs/{j['id']}/resolve", data={"action": "maybe"}).status_code == 400
    assert admin.post(f"/productions/{sid}/jobs/{j['id']}/resolve", data={"action": "fail"}).status_code == 303
    assert ledger.get_job(j["id"])["status"] == "failed"
    assert admin.post(f"/productions/{sid}/jobs/{j['id']}/resolve", data={"action": "fail"}).status_code == 409
