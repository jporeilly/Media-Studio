"""Course videos (V5): every workshop of a course on one page - the rows, the import of the missing walkthroughs,
and the one queue that renders, publishes and places the videos in turn.

- **The rows** (``course_rows``): the course's sections in SUMMARY order, each workshop a row - its walkthrough
  (``video_to_course.walkthrough_for``), the step, picture and beat counts, how many steps have a narration, when
  it was reviewed, the video facts the canvas already computes (``video_to_course.project_view``: rendered, on
  Vimeo, placed) and the last failure when the project's last job failed. A workshop WITHOUT a walkthrough shows
  the parsed guide's counts (``guide_counts``: parsed on request, nothing cached, nothing written).
- **The import** (``missing_workshops``): which workshops have no walkthrough yet - the router imports each through
  the existing path (``workshops.parse_guide`` + ``import_plan`` + ``walkthroughs.create_from_workshop``).
- **The queue** (``run_queue``): ONE ``course_videos`` job over the chosen workshops in order. Per workshop: no
  walkthrough → ``skipped`` "no walkthrough"; already done (``publish``: placed; ``render``: a video on the project;
  ``place``: placed) → ``skipped`` "already done" unless ``again``; a project another job holds → ``skipped`` "busy";
  else the project is reused and refreshed, or made, exactly as Video to course does, and the chain runs
  (``video_to_course.run``: ``render`` the render alone, ``publish`` render → Vimeo → place, ``place`` the place
  alone) with its progress mapped into the queue's ("Workshop 3 of 35 · <title>: Rendering the video… 4 of 13").
  A workshop's failure is recorded (``failed``, the phase-prefixed message) and the queue goes on; a cancel is the
  chain's own, then the queue stops - the current workshop ``cancelled``, the rest ``not run``. The result is
  ``[{slug, outcome, message, link?}]``; the closing line and the ``course.videos_run`` row read
  "<course>: 33 placed, 1 failed, 1 skipped (publish)" (``summary_line``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from services import jobs, video_to_course, workshops
from services import beats as beats_module
from services import projects as store

JOB_KIND = "course_videos"
BUSY_MESSAGE = "A course run is already in progress: wait for it to finish."
MODES = ("render", "publish", "place")
#: The outcomes a workshop's row of the result carries.
DONE, FAILED, SKIPPED, CANCELLED, NOT_RUN = "done", "failed", "skipped", "cancelled", "not run"
NO_WALKTHROUGH = "no walkthrough"
ALREADY_DONE = "already done"
BUSY = "busy"
#: What the Done column counts a finished workshop as, per mode.
DONE_WORDS = {"render": "rendered", "publish": "placed", "place": "placed"}
CAPTION = "Watch: {title}"

ProgressFn = Callable[[float, str], None]


# -- the rows ------------------------------------------------------------------------------------------------------

def narrated(record: dict) -> int:
    """How many steps of the record carry a written narration."""
    return sum(1 for s in record.get("steps") or [] if (s.get("narration") or "").strip())


def guide_counts(root, course_id: str, slug: str) -> dict:
    """A workshop without a walkthrough: the guide parsed now - ``steps``, ``pictured`` (the pictures found under
    the course) and ``beats`` over the steps as an import would shape them; zeros with ``error`` when the guide
    cannot be read. Nothing is cached, nothing written."""
    try:
        loaded, workshop, text, folder = workshops.load_workshop(root, course_id, slug)
        parsed = workshops.parse_guide(text, loaded["launchers"])
        planned = workshops.import_plan(loaded, workshop, parsed, folder)
    except (workshops.UnreadableCourse, workshops.NoCoursesFolder, LookupError, ValueError) as exc:
        return {"steps": 0, "pictured": 0, "beats": 0, "error": str(exc)}
    shaped = [{"image": "x" if s.get("picture") else None, "chapter": s.get("chapter") or "", "source": s.get("source") or {}} for s in planned]
    return {"steps": len(shaped), "pictured": sum(1 for s in shaped if s["image"]), "beats": len(beats_module.beats_of(shaped)), "error": None}


def last_failure(project: dict | None, course_failures: Optional[dict] = None, slug: str = "") -> str | None:
    """The project's last job's error when that job failed; else what the last course run of this course recorded
    for the workshop when that was a failure; else None."""
    if project is not None:
        last = jobs.last_for(project["id"])
        if last and last.get("status") == "error":
            return last.get("error") or last.get("message") or "failed"
    if course_failures and slug in course_failures:
        return course_failures[slug]
    return None


def course_run_failures(course_id: str) -> dict:
    """``{slug: message}`` of the workshops the LAST course run (this course's) recorded as failed; {} otherwise.
    Jobs live in memory: a restart forgets them, as it forgets every job."""
    last = jobs.last_of_kind(JOB_KIND)
    result = (last or {}).get("result") or {}
    if not last or last.get("status") != "done" or result.get("course") != course_id:
        return {}
    return {r["slug"]: r.get("message") or "failed" for r in result.get("workshops") or [] if r.get("outcome") == FAILED}


def course_rows(course: dict, course_id: str, mine: list[dict], projects: list[dict], *, root=None) -> list[dict]:
    """The sections in SUMMARY order, each with its workshop rows (see the module docstring)."""
    out = []
    failures = course_run_failures(course_id)
    for section in course.get("sections") or []:
        rows = []
        for w in section.get("workshops") or []:
            slug = w["slug"]
            rec = video_to_course.walkthrough_for(mine, course_id, slug)
            row: dict[str, Any] = {
                "slug": slug, "title": (w.get("title") or slug), "walkthrough_id": None, "steps": 0, "pictured": 0, "beats": 0,
                "narrated": 0, "reviewed_at": None, "video": None, "failure": None, "guide_error": None,
            }
            if rec is not None:
                steps = rec.get("steps") or []
                project = video_to_course.project_for(projects, rec["id"])
                facts = None
                if project is not None:
                    vimeo = video_to_course.vimeo_view(project)
                    if vimeo:
                        facts = video_to_course.place_facts(rec["source"], rec.get("name") or "", vimeo["link"])
                row.update({
                    "walkthrough_id": rec["id"], "steps": len(steps), "pictured": video_to_course.pictured(rec),
                    "beats": len(beats_module.beats_of(steps)), "narrated": narrated(rec), "reviewed_at": rec.get("reviewed_at"),
                    "video": video_to_course.project_view(project, facts) if project is not None else None,
                    "failure": last_failure(project, failures, slug),
                })
            elif root is not None:
                counts = guide_counts(root, course_id, slug)
                row.update({"steps": counts["steps"], "pictured": counts["pictured"], "beats": counts["beats"], "guide_error": counts["error"]})
            rows.append(row)
        out.append({"title": section.get("title") or "", "workshops": rows})
    return out


def active_jobs() -> dict:
    """The active ``narrate`` and ``course_videos`` job ids, if any - a reloaded page follows them."""
    from services import narrate

    return {kind: (job or {}).get("id") for kind, job in ((narrate.JOB_KIND, jobs.active_of_kind(narrate.JOB_KIND)), (JOB_KIND, jobs.active_of_kind(JOB_KIND)))}


def missing_workshops(course: dict, course_id: str, mine: list[dict]) -> list[dict]:
    """The workshops of the course with no walkthrough imported from them, in SUMMARY order."""
    return [w for section in course.get("sections") or [] for w in section.get("workshops") or []
            if video_to_course.walkthrough_for(mine, course_id, w["slug"]) is None]


def ordered(course: dict, slugs: Optional[list[str]]) -> list[dict]:
    """The course's workshops in SUMMARY order, kept to ``slugs`` when given (an unknown slug is left out)."""
    wanted = set(slugs) if slugs is not None else None
    return [w for section in course.get("sections") or [] for w in section.get("workshops") or [] if wanted is None or w["slug"] in wanted]


# -- the queue -----------------------------------------------------------------------------------------------------

@dataclass
class QueueOptions:
    mode: str
    again: bool = False
    notes: bool = False
    zoom: bool = True
    group: bool = True
    privacy: str = ""
    token: str = ""
    user: dict | None = None


def already_done(mode: str, project: dict | None, placed: bool) -> bool:
    if project is None:
        return False
    if mode == "render":
        return bool(project.get("output_video"))
    return placed


def summary_line(course_title: str, results: list[dict], mode: str) -> str:
    """"<course>: 33 placed, 1 failed, 1 skipped (publish)" - the counts in a fixed order, the zero ones left out."""
    counts = {DONE: 0, FAILED: 0, SKIPPED: 0, CANCELLED: 0, NOT_RUN: 0}
    for r in results:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    words = [(DONE, DONE_WORDS.get(mode, "done")), (FAILED, "failed"), (SKIPPED, "skipped"), (CANCELLED, "cancelled"), (NOT_RUN, "not run")]
    parts = [f"{counts[key]} {word}" for key, word in words if counts[key]]
    return f"{course_title}: {', '.join(parts) or 'nothing to do'} ({mode})"


def run_queue(
    course: dict, course_id: str, chosen: list[dict], *, options: QueueOptions, mine: list[dict], projects: list[dict],
    prepare: Callable[[dict], Any], on_project: Callable[[dict, dict], None], progress: ProgressFn, cancel_check: Optional[Callable[[], bool]] = None,
) -> list[dict]:
    """The queue (see the module docstring). ``prepare(record)`` is the render's work for a project (the router's
    ``prepare_generate``); ``on_project(record, project)`` is told of each project made or refreshed before its
    chain runs (the ``walkthrough.make_video`` row, as the single route writes it)."""
    cancel_check = cancel_check or jobs.cancel_check_here()
    total = max(1, len(chosen))
    results: list[dict] = []
    stopped = False
    for n, w in enumerate(chosen, start=1):
        slug, title = w["slug"], (w.get("title") or w["slug"])
        if stopped or cancel_check():
            stopped = True
            results.append({"slug": slug, "outcome": NOT_RUN, "message": "Not run: the queue was cancelled."})
            continue
        heading = f"Workshop {n} of {len(chosen)} · {title}"
        progress((n - 1) / total, f"{heading}: starting…")
        rec = video_to_course.walkthrough_for(mine, course_id, slug)
        if rec is None:
            results.append({"slug": slug, "outcome": SKIPPED, "message": NO_WALKTHROUGH})
            continue
        existing = video_to_course.project_for(projects, rec["id"])
        link = (video_to_course.vimeo_view(existing) or {}).get("link") if existing else None
        placed = bool(link) and video_to_course.place_facts(rec["source"], rec.get("name") or "", link)["placed"]
        if already_done(options.mode, existing, placed) and not options.again:
            results.append({"slug": slug, "outcome": SKIPPED, "message": ALREADY_DONE, "link": link or ""})
            continue
        if existing is not None and jobs.active_for(existing["id"]):
            results.append({"slug": slug, "outcome": SKIPPED, "message": BUSY})
            continue
        name = rec.get("name") or title
        try:
            if options.mode == "place":
                if existing is None or not link:
                    raise RuntimeError(video_to_course.PLACE_NEEDS_VIDEO_MESSAGE)
                record, prepared = existing, None
            else:
                if existing is not None:
                    record = store.refresh_walkthrough_project(existing, name=name, notes=options.notes, zoom=options.zoom, group=options.group)
                else:
                    record = store.create_walkthrough_project(
                        rec["id"], name=name, notes=options.notes, zoom=options.zoom, group=options.group,
                        owner_id=(options.user or {}).get("id"), owner_name=(options.user or {}).get("display_name") or (options.user or {}).get("username"),
                    )
                    projects = projects + [record]
                prepared = prepare(record)
                on_project(rec, record)
        except Exception as exc:  # noqa: BLE001 - one workshop's refusal is its row; the queue goes on
            results.append({"slug": slug, "outcome": FAILED, "message": str(exc)})
            continue
        chain = video_to_course.RunOptions(
            mode="full" if options.mode == "publish" else options.mode, wid=rec["id"], name=name, source=rec["source"], prepared=prepared,
            token=options.token, privacy=options.privacy, caption=CAPTION.format(title=title), welcome=False, user=options.user,
        )
        closing = {"line": ""}

        def inner(fraction: float, message: str = "", *, _n=n, _heading=heading) -> None:
            share = max(0.0, min(1.0, float(fraction)))
            if share >= 1.0 and message:
                closing["line"] = message
            progress(((_n - 1) + share) / total, f"{_heading}: {message}" if message else _heading)

        try:
            result = video_to_course.run(record, chain, inner, cancel_check)
        except Exception as exc:  # noqa: BLE001 - the phase's own words, recorded; the queue goes on
            results.append({"slug": slug, "outcome": FAILED, "message": str(exc)})
            continue
        if result.get("cancelled"):
            results.append({"slug": slug, "outcome": CANCELLED, "message": closing["line"] or "Cancelled."})
            stopped = True
            continue
        results.append({"slug": slug, "outcome": DONE, "message": closing["line"], "link": result.get("link") or ""})
    return results
