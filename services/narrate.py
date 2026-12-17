"""The narration writer (course videos, V3): the model writes what the video SAYS at each step.

ONE model call per beat (``services.beats``): the beat's steps go in together, numbered as the guide
numbers them, so each line knows its neighbours and the picture the learner is looking at, and the
answer comes back as one numbered line per step. The prompt (``build_prompt``, pure) gives the model the
course and workshop titles, what the workshop is for (the Overview step's instruction, when the record
has one), the chapter, each step's spoken instruction with every fenced code block replaced by
``CODE_STAND_IN`` (the learner's command is never read aloud), each step's note from the guide as "Why,
from the guide: …", and - when the studio's model can see and the beat has a picture - the anchor's
picture. Its rules are the owner's: second person, present tense; one or two short sentences a step, at
most ``MAX_LINE_CHARS`` characters each; what the learner does and, when the guide says, why - never a
purpose the guide does not state; no path, folder, URL, shortcut, version number or code read aloud; UI
names exactly as the guide writes them; no greeting, no "in this step", no Markdown.

**The parse** (``parse_lines``): exactly N numbered lines → each step's narration, written through the
ONE routine (``walkthroughs.set_narrations``: the save's text rules, cut at a sentence at
``MAX_NARRATION_CHARS``), every beat saved as it arrives; a wrong count → one call per step with the same
context ("write line k only"); still wrong, or blank → that step counted ``failed`` with the reason and
the loop goes on - a failed step KEEPS what it had, a blank narration is never written.

**The scope**: ``missing`` (the steps whose narration is blank - the default; a beat with none missing
is skipped whole), ``all`` (every step, the old text replaced), ``beats`` (the beats named by their lead
step's id - the anchor's, else the first's: the page's Rewrite this beat). The tally is ``{beats, steps,
written, failed, skipped, cancelled, failures: [{sid, why}]}``.

The model is the studio's (``ai_slides.model()``), warmed up once per job (``ai_slides._warm_up``); a
call waits ``NARRATE_TIMEOUT`` seconds. Ollama unreachable at the start raises ``AiUnavailable`` (the
route answers 503); gone mid-job, the job fails with the AI's own message and what was written stays.
``narrate_course`` runs the loop over a course's walkthroughs in SUMMARY order, one walkthrough's failure
counted, the loop going on. One ``narrate`` job at a time in the studio (``jobs.start_single``).
"""

from __future__ import annotations

import re
from typing import Callable, Optional

from services import ai_slides, jobs, walkthroughs
from services import beats as beats_module
from services.walkthroughs import MAX_NARRATION_CHARS

#: The job kind, and what a second request while one runs is told (409).
JOB_KIND = "narrate"
BUSY_MESSAGE = "Narration is already being written: wait for it to finish."
#: One model call's wait, in seconds (the same as a slide's notes).
NARRATE_TIMEOUT = 120.0
#: Characters a sentence of the narration may run to, in the prompt's words to the model.
MAX_LINE_CHARS = 220
SCOPES = ("missing", "all", "beats")
#: What stands in for a fenced code block in the prompt: the learner's command is shown, never read aloud.
CODE_STAND_IN = "(the learner enters the command shown on screen)"
NO_OVERVIEW = ""

ProgressFn = Callable[[float, str], None]
CancelFn = Callable[[], bool]

_FENCE_BLOCK_RE = re.compile(r"^[ \t]*(?:```|~~~)[^\n]*\n.*?(?:^[ \t]*(?:```|~~~)[ \t]*$|\Z)", re.M | re.S)
_NUMBERED_RE = re.compile(r"^\s*(?:[-*]\s*)?(\d{1,3})\s*[.):]\s*(.*?)\s*$")
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s|$)")


# -- the prompt --------------------------------------------------------------------------------------------

def spoken_instruction(step: dict) -> str:
    """The step's instruction as the prompt gives it: every fenced code block replaced by ``CODE_STAND_IN``
    before ``spoken_text`` reduces the Markdown - so the model knows a command is entered there without
    being handed the command to read aloud; the text when the step has no instruction."""
    raw = walkthroughs.narration_of(step) or ""
    replaced = _FENCE_BLOCK_RE.sub(f"\n{CODE_STAND_IN}\n", raw.replace("\r\n", "\n").replace("\r", "\n"))
    return walkthroughs.spoken_text(replaced)


def overview_of(steps: list[dict]) -> str:
    """What the workshop is for: the spoken instruction of the step with the ``overview`` role, or ""."""
    for step in steps:
        if beats_module.role_of(step).lower() == "overview":
            return spoken_instruction(step)
    return NO_OVERVIEW


def titles_of(record: dict, step: Optional[dict] = None) -> tuple[str, str]:
    """``(course title, workshop title)`` for the prompt: from the record's workshop ``source`` (the course's
    title; the workshop the step came from, by its ``source.slug``, else the first workshop's), else the
    walkthrough's name as the workshop and "" as the course (a walkthrough from stills)."""
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    name = (record.get("name") or "").strip()
    if not walkthroughs.is_workshop_source(source):
        return "", name
    workshops = source.get("workshops") or []
    own = (step or {}).get("source") if isinstance((step or {}).get("source"), dict) else {}
    slug = (own or {}).get("slug") or source.get("slug")
    title = next((w.get("title") for w in workshops if isinstance(w, dict) and w.get("slug") == slug), None)
    if not title and workshops and isinstance(workshops[0], dict):
        title = workshops[0].get("title")
    return (source.get("title") or str(source.get("course") or "")).strip(), (title or name).strip()


def build_prompt(
    *, course_title: str, workshop_title: str, overview: str, chapter: str,
    steps: list[dict], vision: bool, only: Optional[int] = None,
) -> str:
    """The prompt for one beat, pure. ``steps`` are ``{number, instruction, note}`` - the number in the
    walkthrough (the guide's), the spoken instruction (``spoken_instruction``), the note's spoken words or
    "". ``vision`` says the anchor's picture travels with the prompt. ``only`` asks for ONE line, the step
    with that number - the per-step fallback when the whole beat's answer came back with the wrong count."""
    lines = ["You write the narration of a training video: a voice says what the learner does while the screen shows the step. The guide's steps are below; write what the voice says for each.", ""]
    if course_title:
        lines.append(f"Course: {course_title}")
    if workshop_title:
        lines.append(f"Workshop: {workshop_title}")
    if overview:
        lines.append(f"What this workshop is for: {overview}")
    if chapter:
        lines.append(f"Chapter: {chapter}")
    lines.append("")
    lines.append("The steps, numbered as the guide numbers them:" if len(steps) > 1 else "The step, numbered as the guide numbers it:")
    for step in steps:
        lines.append(f"{step['number']}. {step['instruction'] or '(no instruction: the step has only its picture)'}")
        if step.get("note"):
            lines.append(f"   Why, from the guide: {step['note']}")
    lines.append("")
    if vision:
        lines.append("The picture attached is the screen the learner sees at these steps: say what they do on it, and name only what the guide names.")
        lines.append("")
    lines += [
        "Rules:",
        "- Speak to the learner in the second person, in the present tense.",
        f"- One or two short sentences for each step, at most {MAX_LINE_CHARS} characters each.",
        "- Say what the learner does and, when the guide gives one, why. Never state a purpose the guide does not state.",
        '- Never read aloud a file path, a folder, a URL, a keyboard shortcut, a version number or code: say "the folder shown", "the command shown", "the shortcut shown".',
        "- Name buttons, menus, fields, tabs and windows exactly as the guide writes them (Fields grid, Run, Save as), in the guide's spelling.",
        '- No greeting, no "in this step", no Markdown, no heading: plain sentences only.',
        "",
    ]
    if only is not None:
        lines.append(f'Answer with exactly 1 line, "{only}. sentence", the narration of step {only} only, nothing else.')
    else:
        numbers = ", ".join(str(s["number"]) for s in steps)
        lines.append(f'Answer with exactly {len(steps)} line{"" if len(steps) == 1 else "s"}, each "k. sentence" where k is the step\'s number ({numbers}), nothing else.')
    return "\n".join(lines)


# -- the parse ---------------------------------------------------------------------------------------------

def cut_at_sentence(text: str, limit: int = MAX_NARRATION_CHARS) -> str:
    """``text`` whole when it fits ``limit`` characters, else cut after the last sentence end inside it,
    else at a word (never mid-word), stripped."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(head)]
    if ends:
        return head[: ends[-1]].strip()
    if text[limit] != " " and " " in head:  # the cut fell inside a word: back to the word before it
        head = head[: head.rfind(" ")]
    return head.strip()


def parse_lines(answer: str, numbers: list[int]) -> Optional[dict[int, str]]:
    """The model's answer as ``{number: sentence}`` for exactly the ``numbers`` asked for: the numbered
    lines read ("3. …", "3) …", a bullet before the number tolerated), matched by number - or, when the
    model numbered them its own way but gave the right count, in order. None when the count is wrong or a
    line is blank: the caller asks again, one step at a time."""
    found: list[tuple[Optional[int], str]] = []
    for raw in (answer or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        m = _NUMBERED_RE.match(line)
        if m:
            found.append((int(m.group(1)), _plain(m.group(2))))
        elif found:
            # A continuation of the line before it (the model wrapped): joined on.
            number, text = found[-1]
            found[-1] = (number, f"{text} {_plain(line)}".strip())
        else:
            found.append((None, _plain(line)))
    if len(found) != len(numbers):
        return None
    by_number = {n: t for n, t in found if n is not None}
    if set(by_number) == set(numbers):
        out = by_number
    else:
        out = {n: t for n, (_, t) in zip(numbers, found)}
    if any(not t for t in out.values()):
        return None
    return out


def _plain(text: str) -> str:
    """A model line without the Markdown it was told not to use, as one line."""
    return " ".join(walkthroughs.spoken_text(text).split())


# -- the loop ----------------------------------------------------------------------------------------------

def _tally(beats: int, steps: int) -> dict:
    return {"beats": beats, "steps": steps, "written": 0, "failed": 0, "skipped": 0, "cancelled": False, "failures": []}


def _fail(tally: dict, sid: str, why: str) -> None:
    tally["failed"] += 1
    tally["failures"].append({"sid": sid, "why": why})


def chosen_beats(record: dict, beats: list[beats_module.Beat], *, scope: str, ids: Optional[list[str]]) -> list[tuple[beats_module.Beat, list[int]]]:
    """The beats the scope asks for, each with the indexes of the steps to WRITE: ``all`` every step of
    every beat; ``missing`` the steps whose narration is blank, the beats with none left out; ``beats`` the
    beats whose lead step's id is in ``ids``, every step of them."""
    steps = record.get("steps") or []
    out = []
    for beat in beats:
        if scope == "all":
            picked = list(beat.indexes)
        elif scope == "missing":
            picked = [i for i in beat.indexes if not (steps[i].get("narration") or "").strip()]
        else:
            picked = list(beat.indexes) if steps[beat.lead].get("id") in set(ids or ()) else []
        if picked:
            out.append((beat, picked))
    return out


def summary_line(name: str, tally: dict) -> str:
    """"<name>: 42 of 45 steps written (3 failed)" - the audit row and the job's closing line."""
    text = f"{name}: {tally['written']} of {tally['steps']} steps written"
    extra = []
    if tally["failed"]:
        extra.append(f"{tally['failed']} failed")
    if tally["cancelled"]:
        extra.append("cancelled")
    return text + (f" ({', '.join(extra)})" if extra else "")


def narrate_walkthrough(
    wid: str, *, scope: str = "missing", beats: Optional[list[str]] = None,
    progress: ProgressFn, cancel_check: Optional[CancelFn] = None, heading: Optional[str] = None, warm: bool = True,
) -> dict:
    """Write the narration of the walkthrough ``wid``'s steps in ``scope`` (see the module docstring), one
    model call per beat, each beat's lines saved as they arrive (``walkthroughs.set_narrations``). The
    progress line is "Writing narration: <heading> · beat 4 of 13" (``heading`` the walkthrough's name
    unless given - the course loop names the workshop). ``cancel_check`` is read between beats: a cancel
    keeps what was written and marks the tally ``cancelled``. ``warm`` loads the model first (the course
    loop does it once for all). ``LookupError`` for no such walkthrough; ``AiUnavailable`` when Ollama is
    gone (what was written stays)."""
    if scope not in SCOPES:
        raise ValueError(f"Unknown scope {scope!r}: one of {', '.join(SCOPES)}.")
    record = walkthroughs.get_walkthrough(wid)
    if record is None:
        raise LookupError("No such walkthrough.")
    steps = record.get("steps") or []
    all_beats = beats_module.beats_of(steps)
    tally = _tally(len(all_beats), len(steps))
    chosen = chosen_beats(record, all_beats, scope=scope, ids=beats)
    asked = {i for _, picked in chosen for i in picked}
    tally["skipped"] = len(steps) - len(asked)
    cancel_check = cancel_check or jobs.cancel_check_here()
    label = heading if heading is not None else (record.get("name") or "Walkthrough")
    if not chosen:
        progress(1.0, summary_line(record.get("name") or "Walkthrough", tally))
        return tally
    if warm:
        ai_slides._warm_up(progress)
    vision = ai_slides.vision_capable(ai_slides.model())
    overview = overview_of(steps)
    total = len(chosen)
    for n, (beat, picked) in enumerate(chosen, start=1):
        if cancel_check():
            tally["cancelled"] = True
            break
        progress((n - 1) / total, f"Writing narration: {label} · beat {n} of {total}")
        written = _narrate_beat(wid, record, beat, picked, overview=overview, vision=vision, tally=tally)
        if written:
            record = walkthroughs.set_narrations(wid, written)
            tally["written"] += len(written)
    progress(1.0, summary_line(record.get("name") or "Walkthrough", tally))
    return tally


def _narrate_beat(wid: str, record: dict, beat: beats_module.Beat, picked: list[int], *, overview: str, vision: bool, tally: dict) -> dict[str, str]:
    """One beat through the model: the whole beat's lines, else one call per picked step; the lines for
    the picked steps as ``{sid: text}`` - the failed ones counted, not returned. ``AiUnavailable`` passes
    through (the job stops); any other ``AiError`` fails the picked steps and returns what it has."""
    steps = record.get("steps") or []
    course_title, workshop_title = titles_of(record, steps[beat.first])
    given = [{"number": i + 1, "instruction": spoken_instruction(steps[i]), "note": walkthroughs.spoken_text(steps[i].get("note") or "")} for i in beat.indexes]
    images = None
    if vision and beat.anchor is not None:
        path = walkthroughs.step_image_path(wid, steps[beat.anchor].get("id") or "")
        images = [str(path)] if path is not None and path.is_file() else None
    chapter = beat.chapter or ""
    common = dict(course_title=course_title, workshop_title=workshop_title, overview=overview, chapter=chapter, steps=given, vision=images is not None)
    numbers = [i + 1 for i in beat.indexes]
    try:
        answer = ai_slides._call(build_prompt(**common), images=images, timeout=NARRATE_TIMEOUT, system=ai_slides.NO_SYSTEM)
    except ai_slides.AiUnavailable:
        raise
    except ai_slides.AiError as exc:
        for i in picked:
            _fail(tally, steps[i].get("id") or "", str(exc))
        return {}
    lines = parse_lines(answer, numbers)
    out: dict[str, str] = {}
    for i in picked:
        sid = steps[i].get("id") or ""
        text = lines.get(i + 1) if lines else None
        if text is None:
            # The whole beat came back wrong: this line alone, with the same context.
            try:
                single = ai_slides._call(build_prompt(**common, only=i + 1), images=images, timeout=NARRATE_TIMEOUT, system=ai_slides.NO_SYSTEM)
            except ai_slides.AiUnavailable:
                raise
            except ai_slides.AiError as exc:
                _fail(tally, sid, str(exc))
                continue
            one = parse_lines(single, [i + 1])
            text = one.get(i + 1) if one else None
        if not text:
            _fail(tally, sid, "The model did not answer with one numbered line for the step.")
            continue
        out[sid] = cut_at_sentence(text)
    return out


def narrate_course(
    rows: list[dict], *, scope: str = "missing", progress: ProgressFn, cancel_check: Optional[CancelFn] = None,
) -> dict:
    """V3's loop over a course's walkthroughs in SUMMARY order: ``rows`` are ``{slug, title, walkthrough_id}``
    (a row without a walkthrough is skipped). The progress line "Writing narration: workshop 3 of 35 ·
    <title> · beat 4 of 13", the fraction over the workshops. A cancel between beats stops the loop; a
    walkthrough whose part fails (any error but Ollama gone) is counted under its slug and the loop goes
    on. Returns ``{slug: tally | {"error": message}}``."""
    cancel_check = cancel_check or jobs.cancel_check_here()
    todo = [r for r in rows if r.get("walkthrough_id")]
    result: dict[str, dict] = {}
    total = len(todo)
    if total:
        ai_slides._warm_up(progress)
    for n, row in enumerate(todo, start=1):
        if cancel_check():
            break
        heading = f"workshop {n} of {total} · {row.get('title') or row['slug']}"

        def inner(fraction: float, message: str, *, _n=n) -> None:
            progress(((_n - 1) + max(0.0, min(1.0, fraction))) / total, message)

        try:
            tally = narrate_walkthrough(row["walkthrough_id"], scope=scope, progress=inner, cancel_check=cancel_check, heading=heading, warm=False)
        except ai_slides.AiUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - one workshop's failure is counted; the course goes on
            result[row["slug"]] = {"error": str(exc)}
            continue
        result[row["slug"]] = tally
        if tally.get("cancelled"):
            break
    written = sum(t.get("written", 0) for t in result.values())
    done = sum(1 for t in result.values() if "error" not in t and t["written"])
    progress(1.0, f"Narration written for {done} of {total} workshop{'' if total == 1 else 's'}: {written} step{'' if written == 1 else 's'}")
    return result
