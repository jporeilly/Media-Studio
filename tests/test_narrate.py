"""The narration writer (course videos, V2-V4): the field, the prompt, the parse, the job and the routes.

What these tests hold in place:

- **The field (V2).** ``get_walkthrough`` fills ``narration`` ("") and ``reviewed_at`` (null) into a record from
  before them; the PUT KEEPS the stored narration when the body's step has no ``narration`` key and takes it when it
  has one; the schema bounds it (``MAX_NARRATION_CHARS``) and strips the control characters.
- **The prompt (V3).** ``build_prompt`` is pinned by substring: the course and workshop titles, the Overview's
  instruction, the chapter, the steps numbered with their notes as "Why, from the guide: …", a fenced code block
  replaced by the stand-in, the rules in the prompt's words, "Answer with exactly N lines", the picture's line only
  with vision, the one-line variant.
- **The parse.** N numbered lines by number or in order; a wrong count or a blank line is None; a wrapped line is
  joined; ``cut_at_sentence`` cuts at a sentence end inside the bound.
- **The job** over a FAKE Ollama (``core.ollama_client`` monkeypatched, as tests/test_ai_slides.py does; never the
  network): one call per beat, every answer saved as it arrives through ``set_narrations``; ``missing`` / ``all`` /
  ``beats``; the picture only with a vision model and only for a picture beat; the per-step fallback and the failure
  that keeps the old text; a cancel between beats keeps what was written; Ollama gone mid-job fails the job with the
  AI's own words and keeps what was written; 503 unreachable; 409 while one runs; the audit row.
- **The routes (V4).** ``GET /beats`` as the panel shows them; ``PATCH /narration`` writes through the one routine,
  takes the revision up, sets ``reviewed_at``, 404 for an unknown step, 422 past the bounds, the ``walkthrough.update``
  row.
"""

from __future__ import annotations

import threading
import time

import pytest

from api import store as auth_store
from core import ollama_client
from services import ai_slides, jobs, narrate, walkthroughs
from test_ai_slides import FakeOllama
from test_generate import _wait_job
from test_vimeo import _crlf
from test_walkthroughs import _body, _hotspot, _put, _still
from test_workshops import _course, _png, _workshop, rig  # noqa: F401 - the rig fixture
from utils.config import config

VISION_MODEL = "gemma3:12b"
TEXT_MODEL = "llama3.1:8b"
GUIDE = (
    "# User Console\n\n"
    "> **Note:** Intro.\n\n"
    "## 1. Open it\n\n"
    "1. Right-click **Valid rows** and select **Preview**.\n"
    "2. Select **Quick Launch**.\n\n"
    "> **Under the hood:** The preview reads the first rows only.\n\n"
    "## 2. Look inside\n\n"
    "1. Double-click **Read the file** and enter the path:\n\n"
    "```\nC:\\data\\orders.csv\n```\n\n"
    "   A grid appears.\n"
)


def _ollama(monkeypatch, answer, *, model=TEXT_MODEL, reachable=True) -> FakeOllama:
    config._config["ollama_model"] = model
    monkeypatch.setattr(ollama_client, "check_connection", lambda base_url=None, timeout=None: reachable)
    monkeypatch.setattr(ollama_client, "list_models", lambda base_url=None, timeout=None: [ollama_client.OllamaModel(model, 1)])
    fake = FakeOllama(answer)
    monkeypatch.setattr(ollama_client, "generate", fake)
    return fake


def _numbers(prompt: str) -> list[int]:
    """The step numbers the prompt asks lines for."""
    import re

    m = re.search(r"\(([\d, ]+)\), nothing else", prompt)
    if m:
        return [int(x) for x in m.group(1).split(",")]
    m = re.search(r'"(\d+)\. sentence"', prompt)
    return [int(m.group(1))] if m else []


def _lines(prompt: str, n: int) -> str:
    return "\n".join(f"{k}. You do step {k}." for k in _numbers(prompt))


def _imported(rig, monkeypatch, *, who="owner", guide=GUIDE) -> dict:
    folder = _course(rig["courses"], "demo")
    _workshop(folder, "01-first", "", manifest=None, images={"authored.png": _png((40, 30), (0, 128, 0))})
    (folder / "01-first" / "guide.md").write_bytes(_crlf(guide).encode("utf-8"))
    c = rig[who]
    r = c.post("/api/walkthroughs/import", json={"course": "demo", "slug": "01-first"})
    assert r.status_code == 200, r.text
    rec = r.json()
    cid = _still(rig, monkeypatch, 400, 300, who=who)
    r = c.post(f"/api/walkthroughs/{rec['id']}/steps/{rec['steps'][0]['id']}/picture", json={"capture_id": cid, "hotspot": _hotspot(10, 10, 50, 30)})
    assert r.status_code == 200, r.text
    return {"wid": rec["id"], "c": c, "rec": c.get(f"/api/walkthroughs/{rec['id']}").json()}


def _narrations(c, wid) -> list[str]:
    return [s["narration"] for s in c.get(f"/api/walkthroughs/{wid}").json()["steps"]]


def _rows(*actions: str) -> list[tuple]:
    return [(x["action"], x["entity"], x["entity_id"], x["detail"]) for x in reversed(auth_store.list_audit(limit=200))
            if not actions or x["action"] in actions]


def _narrate(c, wid, **body) -> dict:
    r = c.post(f"/api/walkthroughs/{wid}/narrate", json=body)
    assert r.status_code == 200, r.text
    return _wait_job(c, r.json()["job_id"])


# -- the field (V2) ---------------------------------------------------------------------------------------------

def test_an_old_record_reads_with_an_empty_narration_and_no_review_and_the_put_keeps_or_takes_it(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid, rec = s["c"], s["wid"], s["rec"]
    assert [x["narration"] for x in rec["steps"]] == ["", "", ""] and rec["reviewed_at"] is None
    # A record written before the field: the GET fills it in.
    path = rig["tmp"] / "walkthroughs" / wid / "walkthrough.json"
    import json

    raw = json.loads(path.read_text(encoding="utf-8"))
    for step in raw["steps"]:
        step.pop("narration", None)
    raw.pop("reviewed_at", None)
    path.write_text(json.dumps(raw), encoding="utf-8")
    rec = c.get(f"/api/walkthroughs/{wid}").json()
    assert [x["narration"] for x in rec["steps"]] == ["", "", ""] and rec["reviewed_at"] is None
    # Written through the one routine, then saved by a builder that does not send the key: kept.
    sid = rec["steps"][1]["id"]
    walkthroughs.set_narrations(wid, {sid: "You select Quick Launch."})
    rec = c.get(f"/api/walkthroughs/{wid}").json()
    steps = [{k: v for k, v in s.items() if k != "narration"} for s in rec["steps"]]
    assert _put(c, wid, _body(rec, steps=steps)).status_code == 200, "a body without the key"
    assert _narrations(c, wid) == ["", "You select Quick Launch.", ""]
    # A body WITH the key takes it - "" included - and the save's rules apply: a control character is refused as the
    # text's is (the writer's routine strips it instead), CRLF is normalised, and the bound holds.
    rec = c.get(f"/api/walkthroughs/{wid}").json()
    rec["steps"][1]["narration"] = ""
    rec["steps"][2]["narration"] = "Two\r\nlines"
    assert _put(c, wid, _body(rec)).status_code == 200
    assert _narrations(c, wid) == ["", "", "Two\nlines"]
    rec = c.get(f"/api/walkthroughs/{wid}").json()
    rec["steps"][2]["narration"] = "Bell\x07here"
    assert _put(c, wid, _body(rec)).status_code == 400
    rec["steps"][2]["narration"] = "x" * (walkthroughs.MAX_NARRATION_CHARS + 1)
    assert _put(c, wid, _body(rec)).status_code == 400
    assert _narrations(c, wid) == ["", "", "Two\nlines"]
    walkthroughs.set_narrations(wid, {rec["steps"][2]["id"]: "Bell\x07here " + "y" * 2000})
    stripped = _narrations(c, wid)[2]
    assert stripped.startswith("Bellhere ") and len(stripped) == walkthroughs.MAX_NARRATION_CHARS == 1000


# -- the prompt (V3) --------------------------------------------------------------------------------------------

def test_build_prompt_carries_the_context_the_steps_and_the_rules():
    prompt = narrate.build_prompt(
        course_title="PDI in 2 Hours", workshop_title="Your First Win", overview="See a pipeline run.", chapter="1. Open it",
        steps=[{"number": 3, "instruction": "Press Run.", "note": "The preview reads the first rows only."}, {"number": 4, "instruction": "Watch the grid.", "note": ""}],
        vision=True,
    )
    for needle in (
        "Course: PDI in 2 Hours", "Workshop: Your First Win", "What this workshop is for: See a pipeline run.", "Chapter: 1. Open it",
        "3. Press Run.", "   Why, from the guide: The preview reads the first rows only.", "4. Watch the grid.",
        "second person, in the present tense", f"at most {narrate.MAX_LINE_CHARS} characters each",
        "Never state a purpose the guide does not state", 'Never read aloud a file path, a folder, a URL, a keyboard shortcut, a version number or code',
        '"the folder shown", "the command shown", "the shortcut shown"', "exactly as the guide writes them (Fields grid, Run, Save as)",
        "guide's spelling", 'No greeting, no "in this step", no Markdown, no heading', "The picture attached",
        'Answer with exactly 2 lines, each "k. sentence" where k is the step\'s number (3, 4), nothing else.',
    ):
        assert needle in prompt, needle
    assert "Why, from the guide: \n" not in prompt, "a step without a note has no Why line"
    assert narrate.MAX_LINE_CHARS == 220 and narrate.NARRATE_TIMEOUT == 120.0
    plain = narrate.build_prompt(course_title="", workshop_title="Tour", overview="", chapter="", steps=[{"number": 1, "instruction": "Open it.", "note": ""}], vision=False)
    assert "Course:" not in plain and "What this workshop is for" not in plain and "Chapter:" not in plain and "picture attached" not in plain
    assert 'Answer with exactly 1 line, each "k. sentence" where k is the step\'s number (1), nothing else.' in plain
    one = narrate.build_prompt(course_title="", workshop_title="Tour", overview="", chapter="", steps=[{"number": 1, "instruction": "Open it.", "note": ""}, {"number": 2, "instruction": "Run.", "note": ""}], vision=False, only=2)
    assert 'Answer with exactly 1 line, "2. sentence", the narration of step 2 only, nothing else.' in one and "1. Open it." in one


def test_the_spoken_instruction_replaces_a_fenced_code_block_with_the_stand_in_and_the_overview_is_found():
    step = {"instruction": "Double-click **Read the file** and enter the path:\n\n```\nC:\\data\\orders.csv\n```\n\nA grid appears.", "text": ""}
    assert narrate.spoken_instruction(step) == f"Double-click Read the file and enter the path: {narrate.CODE_STAND_IN} A grid appears."
    assert "orders.csv" not in narrate.spoken_instruction(step)
    assert narrate.spoken_instruction({"instruction": "", "text": "Click *Next*"}) == "Click Next"
    steps = [{"instruction": "Open it", "source": {}}, {"instruction": "See a **pipeline** run.", "source": {"role": "overview"}}]
    assert narrate.overview_of(steps) == "See a pipeline run." and narrate.overview_of(steps[:1]) == ""
    rec = {"name": "Tour", "source": {"course": "demo", "slug": "01-first", "title": "Demo course", "version": "1", "workshops": [{"slug": "01-first", "title": "First"}, {"slug": "02-second", "title": "Second"}]}}
    assert narrate.titles_of(rec, {"source": {"slug": "02-second"}}) == ("Demo course", "Second")
    assert narrate.titles_of(rec) == ("Demo course", "First")
    assert narrate.titles_of({"name": "From stills", "source": {"capture_id": "x"}}) == ("", "From stills")


# -- the parse ----------------------------------------------------------------------------------------------------

def test_parse_lines_by_number_in_order_or_not_at_all():
    assert narrate.parse_lines("3. You press Run.\n4. You watch the grid.", [3, 4]) == {3: "You press Run.", 4: "You watch the grid."}
    assert narrate.parse_lines("4) You watch the grid.\n\n3) You press **Run**.\n", [3, 4]) == {3: "You press Run.", 4: "You watch the grid."}
    # Its own numbering, the right count: in order.
    assert narrate.parse_lines("1. First.\n2. Second.", [3, 4]) == {3: "First.", 4: "Second."}
    # A bullet before the number, a wrapped line joined on.
    assert narrate.parse_lines("- 3. You press Run\nand wait.\n- 4. Done.", [3, 4]) == {3: "You press Run and wait.", 4: "Done."}
    assert narrate.parse_lines("3. Only one.", [3, 4]) is None, "a wrong count"
    assert narrate.parse_lines("3. One.\n4. Two.\n5. Three.", [3, 4]) is None
    assert narrate.parse_lines("3. \n4. Two.", [3, 4]) is None, "a blank line"
    assert narrate.parse_lines("", [3]) is None and narrate.parse_lines("Here you go:", [3]) == {3: "Here you go:"}


def test_cut_at_sentence_cuts_inside_the_bound_at_a_sentence_else_a_word():
    assert narrate.cut_at_sentence("Short. Line.", 100) == "Short. Line."
    assert narrate.cut_at_sentence("First sentence. Second sentence is long. Third.", 30) == "First sentence."
    assert narrate.cut_at_sentence("no sentence end here at all in this text", 20) == "no sentence end here"
    assert len(narrate.cut_at_sentence("word " * 400)) <= narrate.MAX_NARRATION_CHARS


# -- the job (V3) -------------------------------------------------------------------------------------------------

def test_the_job_writes_one_call_per_beat_saves_as_it_goes_and_skips_what_is_written(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid = s["c"], s["wid"]
    fake = _ollama(monkeypatch, _lines)
    before = len(_rows())
    job = _narrate(c, wid)
    assert job["status"] == "done", job
    tally = job["result"]
    # Three beats: [step 1, pictured], [step 2] (the chapter closes it), [step 3].
    assert (tally["beats"], tally["steps"], tally["written"], tally["failed"], tally["skipped"], tally["cancelled"]) == (3, 3, 3, 0, 0, False)
    assert fake.warmups == 1 and len(fake.calls) == 3
    assert _narrations(c, wid) == ["You do step 1.", "You do step 2.", "You do step 3."]
    assert job["message"] == f"{s['rec']['name']}: 3 of 3 steps written"
    assert _rows()[before:] == [("walkthrough.narrate", "walkthrough", wid, f"{s['rec']['name']}: 3 of 3 steps written")]
    # The prompts: the course and workshop titles, the note as Why, the code block as the stand-in, never the path.
    prompts = [call["prompt"] for call in fake.calls]
    assert all("Course: Demo course" in p and "Workshop: First" in p for p in prompts), prompts[0]
    assert "Why, from the guide: The preview reads the first rows only." in prompts[1]
    assert narrate.CODE_STAND_IN in prompts[2] and "orders.csv" not in prompts[2]
    assert all(call["system"] == ai_slides.NO_SYSTEM and call["timeout"] == narrate.NARRATE_TIMEOUT and call["images"] == [] for call in fake.calls)
    assert c.get(f"/api/walkthroughs/{wid}").json()["revision"] == s["rec"]["revision"] + 3, "every beat saved as it arrived"
    # ``missing`` again: nothing to write, no call.
    job = _narrate(c, wid)
    assert job["result"]["written"] == 0 and job["result"]["skipped"] == 3 and len(fake.calls) == 3
    # ``all`` writes every step again; ``beats`` only the beat named by its lead step.
    fake.answer = lambda prompt, n: "\n".join(f"{k}. Again {k}." for k in _numbers(prompt))
    assert _narrate(c, wid, scope="all")["result"]["written"] == 3
    assert _narrations(c, wid) == ["Again 1.", "Again 2.", "Again 3."]
    sid = s["rec"]["steps"][1]["id"]
    fake.answer = lambda prompt, n: "\n".join(f"{k}. Rewritten {k}." for k in _numbers(prompt))
    job = _narrate(c, wid, scope="beats", beats=[sid])
    assert job["result"]["written"] == 1 and job["result"]["skipped"] == 2
    assert _narrations(c, wid) == ["Again 1.", "Rewritten 2.", "Again 3."]


def test_the_picture_goes_in_only_with_a_vision_model_and_only_for_a_picture_beat(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid = s["c"], s["wid"]
    fake = _ollama(monkeypatch, _lines, model=VISION_MODEL)
    assert _narrate(c, wid)["status"] == "done"
    images = [call["images"] for call in fake.calls]
    expected = str(walkthroughs.step_image_path(wid, s["rec"]["steps"][0]["id"]))
    assert images == [[expected], [], []]
    assert "The picture attached" in fake.calls[0]["prompt"] and "The picture attached" not in fake.calls[1]["prompt"]


def test_a_wrong_count_falls_back_to_one_line_per_step_and_a_step_still_wrong_keeps_what_it_had(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid = s["c"], s["wid"]
    walkthroughs.set_narrations(wid, {s["rec"]["steps"][2]["id"]: "The old line."})

    def answer(prompt, n):
        numbers = _numbers(prompt)
        if "only, nothing else" in prompt:
            return "" if numbers == [3] else f"{numbers[0]}. Alone {numbers[0]}."
        return "7. One line too many.\n8. And another."  # the wrong count for every whole-beat call

    fake = _ollama(monkeypatch, answer)
    job = _narrate(c, wid, scope="all")
    assert job["status"] == "done", job
    tally = job["result"]
    assert (tally["written"], tally["failed"]) == (2, 1)
    assert tally["failures"] == [{"sid": s["rec"]["steps"][2]["id"], "why": "The model did not answer with one numbered line for the step."}]
    assert _narrations(c, wid) == ["Alone 1.", "Alone 2.", "The old line."], "a blank answer is never written"
    assert job["message"] == f"{s['rec']['name']}: 2 of 3 steps written (1 failed)"
    assert len(fake.calls) == 6, "three beats, then one line each"
    # A model call that fails outright: the beat's steps fail with the reason, the loop goes on.
    import urllib.error

    fake.answer = lambda prompt, n: urllib.error.HTTPError("u", 500, "boom", {}, None) if _numbers(prompt) == [2] else _lines(prompt, 0)
    job = _narrate(c, wid, scope="all")
    assert job["result"]["failed"] == 1 and "Ollama answered 500" in job["result"]["failures"][0]["why"]


def test_a_cancel_between_beats_keeps_what_was_written(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid = s["c"], s["wid"]

    def answer(prompt, n):
        if n == 1:
            jobs.cancel(jobs.current_job_id())
        return _lines(prompt, 0)

    _ollama(monkeypatch, answer)
    job = _narrate(c, wid)
    assert job["status"] == "done" and job["result"]["cancelled"] is True and job["result"]["written"] == 1, job
    assert _narrations(c, wid) == ["You do step 1.", "", ""]
    assert "cancelled" in job["message"]


def test_ollama_gone_mid_job_fails_the_job_and_keeps_what_was_written_and_unreachable_is_503(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid = s["c"], s["wid"]
    up = {"value": True}

    def answer(prompt, n):
        if n == 2:
            up["value"] = False
            return ConnectionResetError(104, "reset")
        return _lines(prompt, 0)

    fake = _ollama(monkeypatch, answer)
    monkeypatch.setattr(ollama_client, "check_connection", lambda base_url=None, timeout=None: up["value"])
    job = _narrate(c, wid)
    assert job["status"] == "error" and "Ollama" in job["error"], job
    assert _narrations(c, wid) == ["You do step 1.", "", ""]
    assert len(fake.calls) == 2
    r = c.post(f"/api/walkthroughs/{wid}/narrate", json={})
    assert r.status_code == 503 and "not reachable" in r.json()["detail"]
    assert jobs.active_of_kind(narrate.JOB_KIND) is None


def test_one_narrate_job_at_a_time_and_the_owner_rule(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid = s["c"], s["wid"]
    entered, gate = threading.Event(), threading.Event()

    def answer(prompt, n):
        entered.set()
        assert gate.wait(10)
        return _lines(prompt, 0)

    _ollama(monkeypatch, answer)
    r = c.post(f"/api/walkthroughs/{wid}/narrate", json={"scope": "all"})
    assert r.status_code == 200, r.text
    assert entered.wait(10)
    second = rig["admin"].post(f"/api/walkthroughs/{wid}/narrate", json={})
    assert second.status_code == 409 and second.json()["detail"] == narrate.BUSY_MESSAGE
    assert rig["other"].post(f"/api/walkthroughs/{wid}/narrate", json={}).status_code == 403
    gate.set()
    assert _wait_job(c, r.json()["job_id"])["status"] == "done"
    assert c.post(f"/api/walkthroughs/{wid}/narrate", json={"scope": "nope"}).status_code == 422
    assert c.post(f"/api/walkthroughs/{wid}/narrate", json={"scope": "beats", "beats": ["zz"]}).status_code == 422


# -- the routes (V4) ----------------------------------------------------------------------------------------------

def test_the_beats_route_answers_the_panel_s_shape(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid, rec = s["c"], s["wid"], s["rec"]
    sids = [x["id"] for x in rec["steps"]]
    walkthroughs.set_narrations(wid, {sids[1]: "You select Quick Launch."})
    r = c.get(f"/api/walkthroughs/{wid}/beats")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == wid and body["name"] == rec["name"] and body["revision"] == rec["revision"] + 1 and body["reviewed_at"] is None
    assert [(b["kind"], b["chapter"], b["anchor"], b["lead"], [x["number"] for x in b["steps"]]) for b in body["beats"]] == [
        ("picture", "1. Open it", sids[0], sids[0], [1]), ("card", "", None, sids[1], [2]), ("card", "2. Look inside", None, sids[2], [3]),
    ]
    step = body["beats"][1]["steps"][0]
    assert step == {"id": sids[1], "number": 2, "text": rec["steps"][1]["text"], "instruction": "Select Quick Launch.",
                    "note": "The preview reads the first rows only.", "narration": "You select Quick Launch."}
    assert step["text"] and step["text"] == rec["steps"][1]["text"], "the guide's words as the record holds them"
    assert narrate.CODE_STAND_IN in body["beats"][2]["steps"][0]["instruction"]
    assert rig["other"].get(f"/api/walkthroughs/{wid}/beats").status_code == 403


def test_the_patch_writes_the_narration_takes_the_revision_up_and_marks_the_review(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid, rec = s["c"], s["wid"], s["rec"]
    sids = [x["id"] for x in rec["steps"]]
    before = len(_rows())
    r = c.patch(f"/api/walkthroughs/{wid}/narration", json={"steps": [{"id": sids[0], "narration": "You **right-click** Valid rows."}, {"id": sids[2], "narration": ""}]})
    assert r.status_code == 200, r.text
    assert r.json() == {"revision": rec["revision"] + 1, "reviewed_at": None}
    assert _narrations(c, wid) == ["You **right-click** Valid rows.", "", ""]
    after = c.get(f"/api/walkthroughs/{wid}").json()
    assert after["steps"][0]["instruction"] == rec["steps"][0]["instruction"] and after["steps"][0]["text"] == rec["steps"][0]["text"], "instruction and text untouched"
    r = c.patch(f"/api/walkthroughs/{wid}/narration", json={"steps": [], "reviewed": True})
    assert r.status_code == 200 and r.json()["revision"] == rec["revision"] + 2 and r.json()["reviewed_at"]
    assert c.get(f"/api/walkthroughs/{wid}").json()["reviewed_at"] == r.json()["reviewed_at"]
    r = c.patch(f"/api/walkthroughs/{wid}/narration", json={"steps": [], "reviewed": False})
    assert r.json()["reviewed_at"] is None
    assert [a for a, *_ in _rows()[before:]] == ["walkthrough.update"] * 3
    assert _rows()[before][3] == "3 steps, 2 chapters; narration of 2 steps" and _rows()[before + 1][3].endswith("narration of 0 steps, reviewed")
    # The refusals: an unknown step 404 with nothing written, past the bound 422, another editor 403, a missing walkthrough 404.
    revision = c.get(f"/api/walkthroughs/{wid}").json()["revision"]
    r = c.patch(f"/api/walkthroughs/{wid}/narration", json={"steps": [{"id": sids[0], "narration": "x"}, {"id": "aabbccddeeff", "narration": "y"}]})
    assert r.status_code == 404 and "aabbccddeeff" in r.json()["detail"]
    assert c.get(f"/api/walkthroughs/{wid}").json()["revision"] == revision and _narrations(c, wid)[0] == "You **right-click** Valid rows."
    assert c.patch(f"/api/walkthroughs/{wid}/narration", json={"steps": [{"id": sids[0], "narration": "x" * 1001}]}).status_code == 422
    assert c.patch(f"/api/walkthroughs/{wid}/narration", json={"steps": [{"id": sids[0], "narration": "x", "extra": 1}]}).status_code == 422
    assert rig["other"].patch(f"/api/walkthroughs/{wid}/narration", json={"steps": []}).status_code == 403
    assert c.patch("/api/walkthroughs/aabbccddeeff/narration", json={"steps": []}).status_code == 404


def test_the_video_reads_the_written_narration_and_the_transcript_does_not(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    c, wid, rec = s["c"], s["wid"], s["rec"]
    walkthroughs.set_narrations(wid, {rec["steps"][0]["id"]: "You right-click Valid rows, then Preview."})
    record = walkthroughs.get_walkthrough(wid)
    assert walkthroughs.step_narration(record["steps"][0], notes=True) == "You right-click Valid rows, then Preview."
    assert walkthroughs.step_narration(record["steps"][1], notes=True) == "Select Quick Launch.\n\nThe preview reads the first rows only."
    transcript = c.get(f"/api/walkthroughs/{wid}/transcript").text
    assert "Right-click Valid rows and select Preview." in transcript and "then Preview" not in transcript


def test_the_set_narrations_routine_refuses_an_unknown_id_before_writing_anything(rig, monkeypatch):
    s = _imported(rig, monkeypatch)
    wid, rec = s["wid"], s["rec"]
    with pytest.raises(KeyError):
        walkthroughs.set_narrations(wid, {rec["steps"][0]["id"]: "x", "nope": "y"})
    assert walkthroughs.get_walkthrough(wid)["revision"] == rec["revision"]
    with pytest.raises(LookupError):
        walkthroughs.set_narrations("aabbccddeeff", {})
    time.sleep(0)  # the job threads of earlier tests are done; nothing to wait for here
