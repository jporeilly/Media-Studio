"""The narration of a walkthrough (course videos, V3-V4): the beats as the review panel shows them, the writer's
job, and the author's own edits.

- ``GET /api/walkthroughs/{wid}/beats``: the beats (``services.beats``) - per beat its kind, its chapter, the anchor
  step's id (its picture is the existing ``/steps/{sid}/image``) and its steps ``{id, number, text, instruction
  (spoken), note, narration}``. A read.
- ``POST /api/walkthroughs/{wid}/narrate`` ``{scope, beats?}``: ONE ``narrate`` job in the studio
  (``services.narrate.narrate_walkthrough``; a second while one runs is 409 ``BUSY_MESSAGE``); Ollama unreachable
  answers 503 as the AI routes do. Answers ``{job_id}``; the audit row ``walkthrough.narrate`` carries the tally
  when the job ends ("<name>: 42 of 45 steps written (3 failed)").
- ``PATCH /api/walkthroughs/{wid}/narration`` ``{steps: [{id, narration}], reviewed?}``: the author's edits through
  the ONE routine (``walkthroughs.set_narrations``), the record's ``reviewed_at`` set or cleared when ``reviewed`` is
  given; answers ``{revision, reviewed_at}``; 404 for an unknown step id, 422 past the bounds; the audit row
  ``walkthrough.update`` as a save writes it.

Every route answers the walkthrough's owner or an administrator (``_owned``, the walkthroughs router's rule).
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from api.audit import WALKTHROUGH_NARRATE, WALKTHROUGH_UPDATE, audit
from api.deps import current_user
from api.routers.ai import _ai
from api.routers.walkthroughs import _counts, _owned
from api.schemas import Hex12, plain_step_text
from services import ai_slides, jobs, narrate, walkthroughs
from services import beats as beats_module

router = APIRouter(prefix="/walkthroughs", tags=["narration"])

Scope = Literal["missing", "all", "beats"]


class NarrateIn(BaseModel):
    """``scope``: the steps to write (``missing`` the blank ones, ``all`` every step, ``beats`` the beats named in
    ``beats`` by their lead step's id - the anchor's, else the first's)."""

    model_config = ConfigDict(extra="forbid")

    scope: Scope = "missing"
    beats: list[Hex12] | None = Field(None, max_length=walkthroughs.MAX_STEPS)


class NarrationStepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Hex12
    narration: str = Field("", max_length=walkthroughs.MAX_NARRATION_CHARS)

    @field_validator("narration")
    @classmethod
    def _plain(cls, value: str) -> str:
        return plain_step_text(value)


class NarrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[NarrationStepIn] = Field(default_factory=list, max_length=walkthroughs.MAX_STEPS)
    reviewed: StrictBool | None = None


def beats_view(rec: dict) -> list[dict]:
    """The beats of ``rec`` as the review panel shows them (pure over the record)."""
    steps = rec.get("steps") or []
    out = []
    for beat in beats_module.beats_of(steps):
        out.append({
            "kind": beat.kind, "chapter": beat.chapter,
            "anchor": steps[beat.anchor].get("id") if beat.anchor is not None else None,
            "lead": steps[beat.lead].get("id"),
            "steps": [{
                "id": steps[i].get("id"), "number": i + 1, "text": steps[i].get("text") or "",
                "instruction": narrate.spoken_instruction(steps[i]),
                "note": walkthroughs.spoken_text(steps[i].get("note") or ""), "narration": steps[i].get("narration") or "",
            } for i in beat.indexes],
        })
    return out


@router.get("/{wid}/beats")
def beats(wid: str, user: dict = Depends(current_user)):
    """The walkthrough's beats for the review panel. A read: no audit row."""
    rec = _owned(wid, user)
    return {"id": wid, "name": rec.get("name") or "", "revision": rec.get("revision"), "reviewed_at": rec.get("reviewed_at"), "beats": beats_view(rec)}


@router.post("/{wid}/narrate")
def start_narrate(wid: str, body: NarrateIn, user: dict = Depends(current_user)):
    """Start the writer over this walkthrough (V3): 503 when Ollama is not reachable, 409 while a narrate job runs
    anywhere in the studio; answers ``{job_id}``. The row ``walkthrough.narrate`` is written when the job ends,
    with its tally."""
    rec = _owned(wid, user)
    _ai(ai_slides._require_reachable)
    name = rec.get("name") or "Walkthrough"

    def work(progress):
        tally = narrate.narrate_walkthrough(wid, scope=body.scope, beats=body.beats, progress=progress, cancel_check=jobs.cancel_check_here())
        audit(WALKTHROUGH_NARRATE, user=user, entity="walkthrough", entity_id=wid, detail=narrate.summary_line(name, tally))
        return tally

    try:
        job_id = jobs.start_single(narrate.JOB_KIND, work, user_id=user["id"])
    except jobs.KindBusy:
        raise HTTPException(status_code=409, detail=narrate.BUSY_MESSAGE) from None
    return {"job_id": job_id}


@router.patch("/{wid}/narration")
def patch_narration(wid: str, body: NarrationIn, user: dict = Depends(current_user)):
    """The author's own narration for some steps, and whether the walkthrough is reviewed (V4)."""
    _owned(wid, user)
    try:
        rec = walkthroughs.set_narrations(wid, {s.id: s.narration for s in body.steps}, reviewed=body.reviewed)
    except KeyError as exc:  # before LookupError, its parent: an unknown step id, nothing written
        raise HTTPException(status_code=404, detail=f"No step {exc.args[0]} in this walkthrough.") from None
    except LookupError:
        raise HTTPException(status_code=404, detail="No such walkthrough.") from None
    written = len(body.steps)
    audit(WALKTHROUGH_UPDATE, user=user, entity="walkthrough", entity_id=wid,
          detail=f"{_counts(rec)}; narration of {written} step{'' if written == 1 else 's'}" + (", reviewed" if body.reviewed else (", review cleared" if body.reviewed is False else "")))
    return {"revision": rec.get("revision"), "reviewed_at": rec.get("reviewed_at")}
