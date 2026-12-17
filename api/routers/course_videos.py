"""Course videos (V5): every workshop of a course, in batch - the page's rows, the import of the missing
walkthroughs, the narration over the course and the one queue of videos.

- ``GET /api/courses/{course}/videos``: the sections in SUMMARY order, each workshop a row (``services.course_videos
  .course_rows``: its walkthrough, its counts, its narration, its video facts, its last failure), plus ``jobs`` - the
  active ``narrate`` / ``course_videos`` job ids a reloaded page follows. A read.
- ``POST /api/courses/{course}/videos/import``: every workshop with no walkthrough from it is imported through the
  existing path (``parse_guide`` + ``import_plan`` + ``create_from_workshop``, all chapters, Import workshop…'s
  default name), the existing ``walkthrough.import`` row per walkthrough; idempotent; answers ``{imported, kept}``.
- ``POST /api/courses/{course}/videos/narrate`` ``{scope, workshops?}``: ONE ``narrate`` job over the course's
  walkthroughs in order (``services.narrate.narrate_course``), 503 when Ollama is not reachable, 409 while a narrate
  job runs; a ``walkthrough.narrate`` row per walkthrough written.
- ``POST /api/courses/{course}/videos/run`` ``{workshops, mode, again, notes, zoom, group, privacy?}``: ONE
  ``course_videos`` job (``services.course_videos.run_queue``; 409 while one runs); ``publish`` without a Vimeo token
  is 400 before anything starts. The phases' own rows per workshop and ONE ``course.videos_run`` row.

Every route takes ``current_user``; the records are the caller's own (every account's for an administrator), as the
canvas's workshop status reads them.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from api.audit import COURSE_VIDEOS_RUN, WALKTHROUGH_IMPORT, WALKTHROUGH_MAKE_VIDEO, WALKTHROUGH_NARRATE, audit
from api.deps import current_user, may_access_project
from api.routers.ai import _ai
from api.routers.courses import _course_name, _root
from api.routers.projects import prepare_generate
from api.routers.walkthroughs import _counts, import_where
from api.schemas import GenerateRequest
from api.store import display_name_of
from services import ai_slides, course_videos, jobs, narrate, studio_settings, video_to_course, walkthroughs, workshops
from services import projects as store

router = APIRouter(prefix="/courses", tags=["course-videos"])

Mode = Literal["render", "publish", "place"]
Privacy = Literal["unlisted", "private", "anybody"]
Scope = Literal["missing", "all", "beats"]


class CourseNarrateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["missing", "all"] = "missing"
    workshops: list[str] | None = Field(None, max_length=workshops.MAX_WORKSHOPS * 10)


class CourseRunIn(BaseModel):
    """The queue's options: the workshops (slugs; every one with a walkthrough when left out), the ``mode``, ``again``
    (run the ones already done too), Make a video's three ticks and the Vimeo privacy (the studio's when left out)."""

    model_config = ConfigDict(extra="forbid")

    workshops: list[str] | None = Field(None, max_length=workshops.MAX_WORKSHOPS * 10)
    mode: Mode = "publish"
    again: StrictBool = False
    notes: StrictBool = False
    zoom: StrictBool = True
    group: StrictBool = True
    privacy: Privacy | None = None


def _loaded(course: str) -> tuple[dict, str]:
    """The course as the courses folder holds it (404 when it is not there, 400 without a folder), with its id."""
    root = _root()
    course_id = _course_name(course)
    loaded = workshops.load_course(root, course_id)
    if loaded is None:
        raise HTTPException(status_code=404, detail="No such course.")
    return loaded, course_id


def _mine(user: dict) -> tuple[list[dict], list[dict]]:
    mine = [r for r in walkthroughs.list_walkthroughs() if may_access_project(r, user)]
    projects = [p for p in store.list_projects() if may_access_project(p, user)]
    return mine, projects


@router.get("/{course}/videos")
def course_videos_rows(course: str, user: dict = Depends(current_user)):
    """The page's rows. A read: no audit row."""
    loaded, course_id = _loaded(course)
    mine, projects = _mine(user)
    return {
        "course": {"id": course_id, "title": loaded.get("title") or course_id, "version": loaded.get("version")},
        "sections": course_videos.course_rows(loaded, course_id, mine, projects, root=_root()),
        "jobs": course_videos.active_jobs(),
        "token_set": bool(studio_settings.vimeo_token()),
        "allowed": studio_settings.courses_export_allowed(),
        "privacy": studio_settings.vimeo_privacy(),
    }


@router.post("/{course}/videos/import")
def import_missing(course: str, user: dict = Depends(current_user)):
    """Import every workshop of the course that has no walkthrough yet, each as Import workshop… would (every
    chapter, the default name), owned by the caller; a workshop whose guide cannot be read is named in ``errors``
    and the rest go on. Idempotent: a second call imports nothing and answers ``kept``."""
    loaded, course_id = _loaded(course)
    mine, _projects = _mine(user)
    root = _root()
    missing = course_videos.missing_workshops(loaded, course_id, mine)
    imported, errors = [], []
    for w in missing:
        slug = w["slug"]
        try:
            loaded_now, workshop, text, folder = workshops.load_workshop(root, course_id, slug)
            parsed = workshops.parse_guide(text, loaded_now["launchers"])
            planned = workshops.import_plan(loaded_now, workshop, parsed, folder)
            name = workshops.default_name(loaded_now, [slug]) or slug
            rec = walkthroughs.create_from_workshop(
                name, owner_id=user["id"], owner_name=display_name_of(user), source=workshops.import_source(loaded_now, [workshop]),
                steps=workshops.combine_steps([(workshop, planned)]),
            )
        except (workshops.UnreadableCourse, workshops.NoCoursesFolder, LookupError, ValueError) as exc:
            errors.append({"slug": slug, "message": str(exc)})
            continue
        pictures = sum(1 for s in rec["steps"] if walkthroughs.has_picture(s))
        audit(WALKTHROUGH_IMPORT, user=user, entity="walkthrough", entity_id=rec["id"],
              detail=f"{import_where(course_id, [slug])}: {_counts(rec)}, {pictures} picture{'' if pictures == 1 else 's'}")
        imported.append({"slug": slug, "walkthrough_id": rec["id"], "name": rec["name"]})
    total = sum(len(s.get("workshops") or []) for s in loaded.get("sections") or [])
    return {"imported": len(imported), "kept": total - len(missing), "walkthroughs": imported, "errors": errors}


@router.post("/{course}/videos/narrate")
def narrate_course(course: str, body: CourseNarrateIn, user: dict = Depends(current_user)):
    """ONE narrate job over the course's walkthroughs in SUMMARY order (V3's loop per walkthrough)."""
    loaded, course_id = _loaded(course)
    mine, _projects = _mine(user)
    _ai(ai_slides._require_reachable)
    rows = []
    for w in course_videos.ordered(loaded, body.workshops):
        rec = video_to_course.walkthrough_for(mine, course_id, w["slug"])
        rows.append({"slug": w["slug"], "title": w.get("title") or w["slug"], "walkthrough_id": rec["id"] if rec else None, "name": (rec or {}).get("name") or ""})
    if not any(r["walkthrough_id"] for r in rows):
        raise HTTPException(status_code=400, detail="No workshop of this course has a walkthrough yet: Import all first.")

    def work(progress):
        result = narrate.narrate_course(rows, scope=body.scope, progress=progress, cancel_check=jobs.cancel_check_here())
        for row in rows:
            tally = result.get(row["slug"])
            if tally and row["walkthrough_id"]:
                detail = f"{row['name'] or row['title']}: {tally['error']}" if "error" in tally else narrate.summary_line(row["name"] or row["title"], tally)
                audit(WALKTHROUGH_NARRATE, user=user, entity="walkthrough", entity_id=row["walkthrough_id"], detail=detail)
        return {"course": course_id, "workshops": result}

    try:
        job_id = jobs.start_single(narrate.JOB_KIND, work, user_id=user["id"])
    except jobs.KindBusy:
        raise HTTPException(status_code=409, detail=narrate.BUSY_MESSAGE) from None
    return {"job_id": job_id}


@router.post("/{course}/videos/run")
def run_course_videos(course: str, body: CourseRunIn, user: dict = Depends(current_user)):
    """ONE ``course_videos`` job over the chosen workshops (``services.course_videos.run_queue``). ``publish`` without a
    Vimeo token is refused with 400 before anything starts; a second run while one is in flight is 409."""
    loaded, course_id = _loaded(course)
    mine, projects = _mine(user)
    token = studio_settings.vimeo_token() if body.mode == "publish" else ""
    if body.mode == "publish" and not token:
        raise HTTPException(status_code=400, detail=video_to_course.NO_TOKEN_LINE)
    chosen = course_videos.ordered(loaded, body.workshops)
    if not chosen:
        raise HTTPException(status_code=400, detail="No workshop was chosen.")
    title = loaded.get("title") or course_id
    options = course_videos.QueueOptions(
        mode=body.mode, again=body.again, notes=body.notes, zoom=body.zoom, group=body.group,
        privacy=body.privacy or studio_settings.vimeo_privacy(), token=token, user=user,
    )

    def on_project(rec: dict, record: dict) -> None:
        steps = record.get("slide_count") or 0
        audit(WALKTHROUGH_MAKE_VIDEO, user=user, entity="walkthrough", entity_id=rec["id"],
              detail=f"{record['name']} -> {record['id']}: {steps} step{'' if steps == 1 else 's'}")

    def work(progress):
        results = course_videos.run_queue(
            loaded, course_id, chosen, options=options, mine=mine, projects=projects,
            prepare=lambda record: prepare_generate(record, GenerateRequest()), on_project=on_project,
            progress=progress, cancel_check=jobs.cancel_check_here(),
        )
        line = course_videos.summary_line(title, results, body.mode)
        audit(COURSE_VIDEOS_RUN, user=user, entity="course", entity_id=course_id, detail=line)
        progress(1.0, line)
        cancelled = any(r["outcome"] == course_videos.CANCELLED for r in results)
        return {"course": course_id, "mode": body.mode, "workshops": results, "cancelled": cancelled, "summary": line}

    try:
        job_id = jobs.start_single(course_videos.JOB_KIND, work, user_id=user["id"])
    except jobs.KindBusy:
        raise HTTPException(status_code=409, detail=course_videos.BUSY_MESSAGE) from None
    return {"job_id": job_id}
