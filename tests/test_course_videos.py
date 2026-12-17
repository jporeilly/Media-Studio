"""Course videos (V5): every workshop of a course in batch - the rows, Import all, the narration over the course and
the one queue of videos, over the existing fakes (``tests/test_generate.py``'s processor, ``tests/test_vimeo.py``'s
Vimeo, ``tests/test_ai_slides.py``'s Ollama); nothing leaves the process.

What these tests hold in place:

- **The rows.** ``GET /api/courses/{course}/videos`` lists the sections in SUMMARY order; a workshop without a
  walkthrough shows the guide's own counts (parsed now, nothing cached); one with a walkthrough shows its steps,
  pictures, beats, narration and review, its video's facts, the last failure, and ``jobs`` - the narrate /
  course_videos jobs a reloaded page follows. 404 for an unknown course; another editor sees no record of the owner's.
- **Import all** imports every workshop without a walkthrough through the one path (all chapters, the default name),
  a ``walkthrough.import`` row each; idempotent: the second call imports nothing and says ``kept``.
- **The queue.** ONE ``course_videos`` job: ``render`` uploads nothing; ``publish`` runs the chain per workshop and a
  failure is that workshop's row while the queue goes on; ``place`` places again; done work is skipped unless
  ``again``; a busy project is skipped; a cancel ends the current workshop as cancelled and the rest as not run;
  ``publish`` without a token is 400 before anything starts; 409 while a run is in flight; the phases' rows plus ONE
  ``course.videos_run`` row.
- **Narrate the course.** ONE ``narrate`` job over the course's walkthroughs in order, keyed by slug, a
  ``walkthrough.narrate`` row each; 503 when Ollama is not reachable; 400 with nothing imported.
"""

from __future__ import annotations

import json
import threading

from api import store as auth_store
from core import ollama_client
from services import course_videos, jobs, narrate, processing, video_to_course, walkthroughs
from services import projects as store
from test_ai_slides import FakeOllama
from test_generate import _FakeVideoProcessor, _wait_job
from test_vimeo import HASH, MANIFEST, PLACEHOLDER_GUIDE, TOKEN, VIDEO_ID, FakeVimeo, _crlf, fake  # noqa: F401 - the fake fixture
from test_workshops import _course, _png, _workshop, rig  # noqa: F401 - the rig fixture
from utils.config import config

LINK = f"https://vimeo.com/{VIDEO_ID}/{HASH}"
SLUGS = ["01-first", "02-second", "03-third"]
TITLES = ["First", "Second", "Third"]
SUMMARY = "# Table of contents\n\n## Part one\n\n* [First](01-first/guide.md)\n* [Second](02-second/guide.md)\n\n## Part two\n\n* [Third](03-third/guide.md)\n"
URL = "/api/courses/demo/videos"


def _demo(rig) -> dict:
    """The demo course with three workshops over two sections, each with the placeholder guide (CRLF) and a manifest."""
    folder = _course(rig["courses"], "demo", summary=SUMMARY)
    for slug, title in zip(SLUGS, TITLES):
        _workshop(folder, slug, "", manifest=None, images={"authored.png": _png((40, 30), (0, 128, 0))})
        (folder / slug / "guide.md").write_bytes(_crlf(PLACEHOLDER_GUIDE).encode("utf-8"))
        (folder / slug / "manifest.json").write_bytes(_crlf(MANIFEST.replace('"title": "User Console"', f'"title": "{title}"')).encode("utf-8"))
    return {"folder": folder, "c": rig["owner"]}


def _ready(monkeypatch, *, token=True, allowed=True, processor=_FakeVideoProcessor):
    monkeypatch.setattr(processing, "VideoProcessor", processor)
    _FakeVideoProcessor.last = None
    if token:
        config._config["vimeo_token"] = TOKEN
    config._config["courses_export"] = allowed


def _rows(*actions: str) -> list[tuple]:
    return [(x["action"], x["entity"], x["entity_id"], x["detail"]) for x in reversed(auth_store.list_audit(limit=300))
            if not actions or x["action"] in actions]


def _import(c) -> dict:
    r = c.post(f"{URL}/import")
    assert r.status_code == 200, r.text
    return r.json()


def _run(c, **body) -> dict:
    r = c.post(f"{URL}/run", json={"mode": "publish", **body})
    assert r.status_code == 200, r.text
    return _wait_job(c, r.json()["job_id"], timeout=30.0)


def _workshops(c) -> dict:
    """The rows by slug, flattened."""
    body = c.get(URL).json()
    return {w["slug"]: w for s in body["sections"] for w in s["workshops"]}


def _outcomes(job: dict) -> list[tuple[str, str]]:
    return [(w["slug"], w["outcome"]) for w in job["result"]["workshops"]]


def _ollama(monkeypatch, answer, *, reachable=True) -> FakeOllama:
    config._config["ollama_model"] = "llama3.1:8b"
    monkeypatch.setattr(ollama_client, "check_connection", lambda base_url=None, timeout=None: reachable)
    monkeypatch.setattr(ollama_client, "list_models", lambda base_url=None, timeout=None: [ollama_client.OllamaModel("llama3.1:8b", 1)])
    f = FakeOllama(answer)
    monkeypatch.setattr(ollama_client, "generate", f)
    return f


def _numbered(prompt: str, n: int) -> str:
    import re

    m = re.search(r"\(([\d, ]+)\), nothing else", prompt)
    return "\n".join(f"{k}. You do step {k}." for k in (int(x) for x in m.group(1).split(",")))


# -- the rows and Import all -----------------------------------------------------------------------------------

def test_the_rows_before_and_after_import_all_which_is_idempotent(rig):
    d = _demo(rig)
    c = d["c"]
    body = c.get(URL).json()
    assert body["course"] == {"id": "demo", "title": "Demo course", "version": "1.2.3"}
    assert [s["title"] for s in body["sections"]] == ["Part one", "Part two"]
    assert [[w["slug"] for w in s["workshops"]] for s in body["sections"]] == [["01-first", "02-second"], ["03-third"]]
    first = body["sections"][0]["workshops"][0]
    # No walkthrough yet: the guide's own counts (three steps, no picture, two beats: the two chapters' cards).
    assert first == {"slug": "01-first", "title": "First", "walkthrough_id": None, "steps": 3, "pictured": 0, "beats": 2,
                     "narrated": 0, "reviewed_at": None, "video": None, "failure": None, "guide_error": None}
    assert body["jobs"] == {"narrate": None, "course_videos": None} and body["token_set"] is False and body["allowed"] is False
    assert not list((rig["tmp"] / "walkthroughs").glob("*")) if (rig["tmp"] / "walkthroughs").exists() else True, "a read writes nothing"

    before = len(_rows())
    assert _import(c) == {
        "imported": 3, "kept": 0, "errors": [],
        "walkthroughs": [{"slug": s, "walkthrough_id": w["walkthrough_id"], "name": w["title"]} for s, w in _workshops(c).items()],
    }
    added = _rows()[before:]
    assert [(a, e) for a, e, *_ in added] == [("walkthrough.import", "walkthrough")] * 3
    assert added[0][3] == "demo/01-first: 3 steps, 2 chapters, 0 pictures"
    rows = _workshops(c)
    assert [rows[s]["title"] for s in SLUGS] == ["First", "Second", "Third"]
    assert all(rows[s]["walkthrough_id"] and rows[s]["steps"] == 3 and rows[s]["beats"] == 2 and rows[s]["video"] is None for s in SLUGS)
    recs = {r["id"]: r for r in walkthroughs.list_walkthroughs()}
    assert [recs[rows[s]["walkthrough_id"]]["name"] for s in SLUGS] == ["First", "Second", "Third"], "Import workshop…'s default name"
    assert all(recs[rows[s]["walkthrough_id"]]["owner_id"] for s in SLUGS)
    # Again: nothing imported, everything kept, no row.
    assert _import(c) == {"imported": 0, "kept": 3, "errors": [], "walkthroughs": []}
    assert len(_rows()) == before + 3
    # Another editor sees none of the owner's records; an administrator sees them all; an unknown course is 404.
    assert all(w["walkthrough_id"] is None for w in _workshops(rig["other"]).values())
    assert all(w["walkthrough_id"] for w in _workshops(rig["admin"]).values())
    assert c.get("/api/courses/nope/videos").status_code == 404
    assert c.post("/api/courses/nope/videos/import").status_code == 404


def test_the_rows_say_the_narration_the_review_and_the_video(rig, monkeypatch, fake):
    d = _demo(rig)
    c = d["c"]
    _import(c)
    rows = _workshops(c)
    wid = rows["01-first"]["walkthrough_id"]
    rec = walkthroughs.get_walkthrough(wid)
    walkthroughs.set_narrations(wid, {rec["steps"][0]["id"]: "You right-click Valid rows.", rec["steps"][1]["id"]: "You select Quick Launch."})
    row = _workshops(c)["01-first"]
    assert row["narrated"] == 2 and row["reviewed_at"] is None
    walkthroughs.set_narrations(wid, {}, reviewed=True)
    assert _workshops(c)["01-first"]["reviewed_at"]
    _ready(monkeypatch)
    job = _run(c, workshops=["01-first"], mode="render")
    assert _outcomes(job) == [("01-first", "done")]
    row = _workshops(c)["01-first"]
    assert row["video"]["has_video"] is True and row["video"]["vimeo"] is None and row["video"]["placed"] is False and row["failure"] is None
    assert row["video"]["name"] == "First"


# -- the queue --------------------------------------------------------------------------------------------------

def test_render_all_renders_every_workshop_uploads_nothing_and_skips_what_is_done_unless_again(rig, monkeypatch, fake):
    d = _demo(rig)
    c = d["c"]
    _import(c)
    _ready(monkeypatch, token=False)
    before = len(_rows())
    job = _run(c, mode="render", notes=False, zoom=True, group=True)
    assert job["status"] == "done" and job["kind"] == "course_videos" and job["project_id"] is None, job
    assert _outcomes(job) == [(s, "done") for s in SLUGS]
    assert all(w["message"] == video_to_course.DONE_RENDERED and w["link"] == "" for w in job["result"]["workshops"])
    assert job["result"]["cancelled"] is False and job["result"]["mode"] == "render"
    assert job["message"] == job["result"]["summary"] == "Demo course: 3 rendered (render)"
    assert fake.requests == [], "nothing went to Vimeo"
    projects = [p for p in store.list_projects() if p.get("kind") == "walkthrough"]
    assert len(projects) == 3 and all(p.get("output_video") for p in projects) and all("vimeo" not in p for p in projects)
    snapshot = lambda p: json.loads(next((store.PROJECTS_DIR / p["id"]).glob("*.walkthrough.json")).read_text(encoding="utf-8"))  # noqa: E731
    assert all(snapshot(p)["group"] is True for p in projects)
    added = _rows()[before:]
    assert [a for a, *_ in added] == ["walkthrough.make_video"] * 3 + ["course.videos_run"]
    assert added[-1][1:] == ("course", "demo", "Demo course: 3 rendered (render)")
    assert TOKEN not in json.dumps(job)
    rows = _workshops(c)
    assert all(rows[s]["video"]["has_video"] and rows[s]["video"]["vimeo"] is None for s in SLUGS)
    # Again: every one is done already, so skipped; with ``again`` every one is refreshed and rendered anew.
    job = _run(c, mode="render")
    assert _outcomes(job) == [(s, "skipped") for s in SLUGS] and all(w["message"] == course_videos.ALREADY_DONE for w in job["result"]["workshops"])
    assert job["message"] == "Demo course: 3 skipped (render)"
    job = _run(c, mode="render", again=True, group=False)
    assert _outcomes(job) == [(s, "done") for s in SLUGS]
    assert len([p for p in store.list_projects() if p.get("kind") == "walkthrough"]) == 3, "the projects were refreshed, not multiplied"
    assert all(snapshot(p)["group"] is False for p in projects)


class _FailSecond(_FakeVideoProcessor):
    """The second render of the run fails as a missing ffmpeg would; the others go through."""

    runs = 0

    def process_files(self, files, output_dir, progress=None, preview_seconds=0):
        type(self).runs += 1
        if type(self).runs == 2:
            raise RuntimeError("ffmpeg was not found")
        return super().process_files(files, output_dir, progress=progress, preview_seconds=preview_seconds)


def test_publish_all_runs_the_chain_per_workshop_and_a_failure_is_its_row_while_the_queue_goes_on(rig, monkeypatch, fake):
    d = _demo(rig)
    c = d["c"]
    _import(c)
    _FailSecond.runs = 0
    _ready(monkeypatch, processor=_FailSecond)
    before = len(_rows())
    guides = {s: (d["folder"] / s / "guide.md").read_bytes() for s in SLUGS}
    job = _run(c, mode="publish")
    assert job["status"] == "done", job
    assert _outcomes(job) == [("01-first", "done"), ("02-second", "failed"), ("03-third", "done")]
    rows = job["result"]["workshops"]
    assert rows[1]["message"] == "Rendering the video failed: ffmpeg was not found" and "link" not in rows[1]
    assert rows[0]["link"] == LINK and rows[0]["message"] == f"Done: {LINK} placed in demo/01-first/guide.md. Review and publish it in the Content Editor."
    assert job["message"] == "Demo course: 2 placed, 1 failed (publish)"
    for slug in ("01-first", "03-third"):
        raw = (d["folder"] / slug / "guide.md").read_bytes()
        assert f"![Walkthrough]({LINK})".encode() in raw and raw.count(b"\r\n") == raw.count(b"\n")
        assert f'<figcaption class="pcm-video-caption">Watch: {dict(zip(SLUGS, TITLES))[slug]}</figcaption>'.encode() in raw
        assert b'"hasVideo": true' in (d["folder"] / slug / "manifest.json").read_bytes()
    assert (d["folder"] / "02-second" / "guide.md").read_bytes() == guides["02-second"]
    assert len(fake.requests) > 0
    # The phases' rows per workshop that got there, then the ONE course row.
    added = [a for a, *_ in _rows()[before:]]
    assert added == ["walkthrough.make_video", "project.vimeo_publish", "walkthrough.place_video", "walkthrough.make_video",
                     "walkthrough.make_video", "project.vimeo_publish", "walkthrough.place_video", "course.videos_run"]
    assert _rows()[-1][3] == "Demo course: 2 placed, 1 failed (publish)"
    # The page: placed for two, the failure's words for the second (from the run's own rows; no project job failed).
    rows = _workshops(c)
    assert rows["01-first"]["video"]["placed"] is True and rows["01-first"]["video"]["vimeo"]["link"] == LINK and rows["01-first"]["failure"] is None
    assert rows["02-second"]["video"]["has_video"] is False and rows["02-second"]["failure"] == "Rendering the video failed: ffmpeg was not found"
    assert rows["03-third"]["video"]["placed"] is True
    # Publish again: the two placed are skipped, the failed one is run (and succeeds now).
    job = _run(c, mode="publish")
    assert _outcomes(job) == [("01-first", "skipped"), ("02-second", "done"), ("03-third", "skipped")]
    assert _workshops(c)["02-second"]["failure"] is None and _workshops(c)["02-second"]["video"]["placed"] is True
    # The progress line names the workshop, its place in the queue and the phase.
    # Just place again: places the existing videos once more; a workshop without a video says why.
    job = _run(c, mode="place", again=True, workshops=["03-third", "01-first"])
    assert _outcomes(job) == [("01-first", "done"), ("03-third", "done")], "the course's order, not the body's"
    assert job["message"] == "Demo course: 2 placed (place)"


def test_a_workshop_without_a_walkthrough_or_with_a_busy_project_is_skipped_and_the_rest_run(rig, monkeypatch, fake):
    d = _demo(rig)
    c = d["c"]
    # Only two imported: the third has no walkthrough.
    r = c.post("/api/walkthroughs/import", json={"course": "demo", "workshops": [{"slug": "01-first"}, {"slug": "02-second"}]})
    assert r.status_code == 200, r.text
    r = c.post("/api/walkthroughs/import", json={"course": "demo", "slug": "01-first"})  # wait: one record per workshop
    assert r.status_code == 200, r.text
    _ready(monkeypatch)
    job = _run(c, mode="render", workshops=SLUGS)
    assert _outcomes(job) == [("01-first", "done"), ("02-second", "skipped"), ("03-third", "skipped")]
    assert job["result"]["workshops"][1]["message"] == course_videos.NO_WALKTHROUGH, "a multi-workshop record counts for its FIRST workshop only"
    assert job["result"]["workshops"][2]["message"] == course_videos.NO_WALKTHROUGH
    # The first's project is busy: skipped as busy, nothing refreshed.
    pid = [p for p in store.list_projects() if p.get("kind") == "walkthrough"][0]["id"]
    gate = threading.Event()
    jobs.start("generate", lambda progress: gate.wait(5), project_id=pid, user_id="x")
    try:
        job = _run(c, mode="render", again=True)
        assert _outcomes(job)[0] == ("01-first", "skipped") and job["result"]["workshops"][0]["message"] == course_videos.BUSY
        assert job["message"] == "Demo course: 3 skipped (render)"
    finally:
        gate.set()
    # Place with no video on Vimeo yet: the single route's own words, as a failure of that row.
    job = _run(c, mode="place", again=True, workshops=["01-first"])
    assert _outcomes(job) == [("01-first", "failed")] and job["result"]["workshops"][0]["message"] == video_to_course.PLACE_NEEDS_VIDEO_MESSAGE
    assert c.post(f"{URL}/run", json={"mode": "render", "workshops": ["nope"]}).status_code == 400
    assert c.post(f"{URL}/run", json={"mode": "nope"}).status_code == 422
    assert c.post(f"{URL}/run", json={"mode": "render", "extra": 1}).status_code == 422


class _CancelAfterRender(_FakeVideoProcessor):
    def process_files(self, files, output_dir, progress=None, preview_seconds=0):
        out = super().process_files(files, output_dir, progress=progress, preview_seconds=preview_seconds)
        jobs.cancel(jobs.current_job_id())
        return out


def test_a_cancel_ends_the_current_workshop_as_cancelled_and_the_rest_as_not_run(rig, monkeypatch, fake):
    d = _demo(rig)
    c = d["c"]
    _import(c)
    _ready(monkeypatch, processor=_CancelAfterRender)
    before = len(_rows())
    job = _run(c, mode="publish")
    assert job["status"] == "done", job
    assert _outcomes(job) == [("01-first", "cancelled"), ("02-second", "not run"), ("03-third", "not run")]
    assert job["result"]["cancelled"] is True
    assert job["message"] == "Demo course: 1 cancelled, 2 not run (publish)"
    assert fake.requests == [] or all(r.method != "PATCH" for r in fake.requests), "no chunk went up after the cancel"
    assert all(b"vimeo.com" not in (d["folder"] / s / "guide.md").read_bytes() for s in SLUGS)
    assert [a for a, *_ in _rows()[before:]] == ["walkthrough.make_video", "course.videos_run"]
    assert len([p for p in store.list_projects() if p.get("kind") == "walkthrough"]) == 1


class _GatedProcessor(_FakeVideoProcessor):
    entered = threading.Event()
    gate = threading.Event()

    def process_files(self, files, output_dir, progress=None, preview_seconds=0):
        type(self).entered.set()
        assert type(self).gate.wait(10)
        return super().process_files(files, output_dir, progress=progress, preview_seconds=preview_seconds)


def test_publish_without_a_token_is_refused_first_and_one_run_at_a_time(rig, monkeypatch, fake):
    d = _demo(rig)
    c = d["c"]
    _import(c)
    _ready(monkeypatch, token=False, processor=_GatedProcessor)
    r = c.post(f"{URL}/run", json={"mode": "publish"})
    assert r.status_code == 400 and r.json()["detail"] == video_to_course.NO_TOKEN_LINE
    assert jobs.active_of_kind(course_videos.JOB_KIND) is None and store.list_projects() == []
    _GatedProcessor.entered.clear()
    _GatedProcessor.gate.clear()
    r = c.post(f"{URL}/run", json={"mode": "render"})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert _GatedProcessor.entered.wait(10)
    try:
        second = rig["admin"].post(f"{URL}/run", json={"mode": "render"})
        assert second.status_code == 409 and second.json()["detail"] == course_videos.BUSY_MESSAGE
        assert c.get(URL).json()["jobs"] == {"narrate": None, "course_videos": job_id}, "a reloaded page follows it"
        progress = c.get(f"/api/jobs/{job_id}").json()
        assert progress["message"].startswith("Workshop 1 of 3 · First: "), progress
        assert 0.0 <= progress["progress"] < 1 / 3
    finally:
        _GatedProcessor.gate.set()
    assert _wait_job(c, job_id, timeout=30.0)["status"] == "done"


# -- the narration over the course --------------------------------------------------------------------------------

def test_narrate_the_course_is_one_job_over_the_walkthroughs_in_order(rig, monkeypatch):
    d = _demo(rig)
    c = d["c"]
    f = _ollama(monkeypatch, _numbered)
    assert c.post(f"{URL}/narrate", json={}).status_code == 400, "nothing imported yet"
    _import(c)
    rows = _workshops(c)
    wid2 = rows["02-second"]["walkthrough_id"]
    rec2 = walkthroughs.get_walkthrough(wid2)
    walkthroughs.set_narrations(wid2, {s["id"]: f"Already {i}." for i, s in enumerate(rec2["steps"])})
    before = len(_rows())
    r = c.post(f"{URL}/narrate", json={"scope": "missing"})
    assert r.status_code == 200, r.text
    job = _wait_job(c, r.json()["job_id"], timeout=30.0)
    assert job["status"] == "done" and job["kind"] == "narrate", job
    result = job["result"]
    assert result["course"] == "demo" and list(result["workshops"]) == SLUGS
    assert (result["workshops"]["01-first"]["written"], result["workshops"]["02-second"]["skipped"], result["workshops"]["03-third"]["written"]) == (3, 3, 3)
    assert f.warmups == 1 and len(f.calls) == 4, "two beats for each of the two workshops with nothing written; the warm-up once"
    assert job["message"] == "Narration written for 2 of 3 workshops: 6 steps"
    rows = _workshops(c)
    assert [rows[s]["narrated"] for s in SLUGS] == [3, 3, 3]
    added = _rows()[before:]
    assert [(a, e, i) for a, e, i, _d in added] == [("walkthrough.narrate", "walkthrough", rows[s]["walkthrough_id"]) for s in SLUGS]
    assert added[0][3] == "First: 3 of 3 steps written" and added[1][3] == "Second: 0 of 3 steps written"
    # ``all`` over two chosen workshops; the progress line names the workshop's place.
    job = _wait_job(c, c.post(f"{URL}/narrate", json={"scope": "all", "workshops": ["03-third", "01-first"]}).json()["job_id"], timeout=30.0)
    assert list(job["result"]["workshops"]) == ["01-first", "03-third"] and len(f.calls) == 8
    # Unreachable: 503 before any job; another editor with no record of their own: 400.
    monkeypatch.setattr(ollama_client, "check_connection", lambda base_url=None, timeout=None: False)
    r = c.post(f"{URL}/narrate", json={})
    assert r.status_code == 503 and "not reachable" in r.json()["detail"]
    monkeypatch.setattr(ollama_client, "check_connection", lambda base_url=None, timeout=None: True)
    assert rig["other"].post(f"{URL}/narrate", json={}).status_code == 400
    assert c.post(f"{URL}/narrate", json={"scope": "beats"}).status_code == 422


def test_one_narrate_job_at_a_time_across_the_course_and_the_single_routes(rig, monkeypatch):
    d = _demo(rig)
    c = d["c"]
    entered, gate = threading.Event(), threading.Event()

    def answer(prompt, n):
        entered.set()
        assert gate.wait(10)
        return _numbered(prompt, n)

    _ollama(monkeypatch, answer)
    _import(c)
    r = c.post(f"{URL}/narrate", json={})
    assert r.status_code == 200, r.text
    assert entered.wait(10)
    try:
        assert c.post(f"{URL}/narrate", json={}).status_code == 409
        wid = _workshops(c)["01-first"]["walkthrough_id"]
        single = c.post(f"/api/walkthroughs/{wid}/narrate", json={})
        assert single.status_code == 409 and single.json()["detail"] == narrate.BUSY_MESSAGE
        assert c.get(URL).json()["jobs"]["narrate"] == r.json()["job_id"]
    finally:
        gate.set()
    assert _wait_job(c, r.json()["job_id"], timeout=30.0)["status"] == "done"
