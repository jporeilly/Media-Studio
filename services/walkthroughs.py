"""Walkthroughs (W1): an ordered list of steps, each a picture copied from a
still, with a hotspot, a tooltip or modal text, a placement and a chapter.

A walkthrough is a directory, ``data/walkthroughs/<wid>/``, holding
``walkthrough.json`` - the record - and one ``step-<sid>.png`` per step. The
record: ``id``, ``name``, ``owner_id`` / ``owner_name`` (read by the same rule
as a project's: ``api.deps.may_access_project`` works on it), ``created_at``,
``updated_at``, ``revision`` (an integer, +1 on every write), ``version`` and
``steps``. A step: ``id``, ``image`` (its file's name), ``width`` / ``height``
(the picture's), ``hotspot`` (``{x, y, width, height}`` in the picture's
pixels, inside it, at least ``MIN_HOTSPOT_SIDE`` a side, or null), ``kind``
(``tooltip`` or ``modal``), ``text`` (what the viewer READS on the picture),
``instruction`` (what the learner DOES there, as it would be spoken - the
walkthrough's transcript, and later its narration; "" when not written),
``placement``, ``chapter`` (the name of the chapter this step starts, or ""),
``note`` (W2: the guide's "Under the hood" hint that followed the step, plain
text, for the narrated video to come - the player does not show it),
``source`` (where the picture came from, informational only: ``{capture_id,
annotated}`` for a still, ``{course, slug, image, alt, launcher}`` for a step
imported from a course workshop - and, since W2c, the two merged once a
capture replaced an imported step's picture: the workshop fields kept,
``image`` null, :func:`captured_source`), ``click`` (F3: the real click the
learner makes - one of ``CLICKS``, "left" by default) and ``marker`` (F4: how
the player draws the hotspot - one of ``MARKERS``, "box" by default; Record
and Capture steps set "beacon"). A record from before ``instruction``,
``note``, ``click`` or ``marker`` existed reads as ``""`` / the defaults for
every step (:func:`get_walkthrough` fills them in), so every existing
walkthrough looks as it did.

**Record (F1)** makes a step per capture through :func:`add_step`, which
takes the hotspot, the click kind, the marker, the text, the instruction and
the chapter a recording sends - and the Window kind's ``frame`` as
:func:`replace_picture` does - so a recorded step is a step the next save
accepts as it is.

**An imported step knows where it is in its guide** (W2c): ``anchor``
(``{key, ordinal}``, ``services.workshops.anchor_key``) is set by the import
and kept by every replaced picture and every save (:func:`keep_anchor`: the
record's own anchor for the step's id wins - the builder neither edits nor
sends it); Export to course (``services.course_export``) places the step's
figure by it.

**A step may have no picture yet** (W2): a workshop step the guide showed no
screenshot for imports with ``image`` null and ``width`` / ``height`` 0 and no
hotspot; the builder shows a placeholder and the player a card, and the first
picture it gets - a guided capture in the desktop app, or Replace picture -
goes through :func:`replace_picture` like any other.

**The narration of a step** is ONE rule, :func:`narration_of`: the
instruction when it is not blank, else the text; :func:`transcript_markdown`
writes the whole walkthrough as Markdown from it, byte for byte what the
page's ``transcript`` (``lib/walkthrough.ts``) writes.

**A step's picture is a COPY, taken through ONE copy routine.**
:func:`_copy_file` is the only thing that writes a step's picture: a copy to
a temporary file beside the step's, the PNG header read, the file published
atomically as ``step-<sid>.png``. Two resolvers hand it a source:
:func:`_copy_picture` asks the captures' oracle (``services.captures
.image_path(cid)`` - the annotated picture when there is one), and
:func:`create_from_workshop` takes a guide image already proven under the
courses folder by ``services.workshops``. :func:`add_step` and
:func:`replace_picture` go through the first; the import through the second.
Deleting or re-annotating the capture later never changes the walkthrough;
:func:`replace_picture` copies the capture's current picture again, keeping
the hotspot clamped to the new size (or setting the one it is given). No other
path here reads a capture's files or a course's.

**Writes are whole-document and versioned.** :func:`save` takes the whole
document and the ``revision`` the caller loaded: a stale revision is refused
(:class:`StaleRevision`, the route's 409) and nothing is written. The record
is published atomically, then the pictures no step names any more are
removed. Every file is proven to lie under the walkthrough's folder with the
one idiom every record folder uses (``utils.helpers.file_under``).
"""

from __future__ import annotations

import html
import json
import re
import shutil
import struct
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from services import captures
from utils.config import CONFIG_DIR
from utils.helpers import file_under, is_hex12, replace_with_retry
from utils.logger import get_logger

log = get_logger("WALKTHROUGHS")

WALKTHROUGHS_DIR = CONFIG_DIR / "walkthroughs"
RECORD_NAME = "walkthrough.json"
#: The document's version this release reads and writes.
DOCUMENT_VERSION = 1
#: The limits (``api.schemas.WalkthroughIn`` enforces them on a save; the
#: routes on an add): steps in a walkthrough, characters of a step's text, of
#: a chapter's name, of the walkthrough's name, and a hotspot's smallest side.
MAX_STEPS = 200
MAX_STEP_TEXT = 1000
MAX_CHAPTER_CHARS = 80
MAX_NAME_CHARS = 120
MIN_HOTSPOT_SIDE = 8
#: Characters of a step's instruction: what the learner DOES at the step, as it would be spoken; the transcript reads it.
MAX_INSTRUCTION_CHARS = 2000
#: Characters of a step's note (W2): the guide's "Under the hood" hint kept for the narrated video to come.
MAX_NOTE_CHARS = 4000
#: Characters of a step's written narration (course videos, V2): what the video SAYS at the step when it is not
#: blank - the AI writer's line, or the author's own - in place of the instruction; the note is NOT appended to it.
MAX_NARRATION_CHARS = 1000
#: Characters of a step's informational source fields (W2): a guide image's or a launcher's path, and an image's alt text.
MAX_SOURCE_PATH_CHARS = 400
MAX_ALT_CHARS = 2000
#: W2c, a step's anchor in its guide: characters of its key (the section and the first sentence, normalised), and its
#: ordinal at most - the parse's own bound on a guide's steps (``services.workshops.MAX_PARSE_STEPS``, a test pins it).
MAX_ANCHOR_KEY_CHARS = 400
MAX_ANCHOR_ORDINAL = 500
#: A control character a step's text, instruction or note may not carry - a tab and a line break are allowed, a
#: CR is normalised away: THE one rule, read by ``api.schemas.StepIn`` (the refusal) and by the workshop parser
#: (``services.workshops.plain_text`` and its code lines strip them), so an import never writes what a save refuses.
TEXT_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_control_characters(text: str) -> str:
    """``text`` without the characters ``TEXT_CONTROL_RE`` names."""
    return TEXT_CONTROL_RE.sub("", text or "")
#: The JSON body of a save, refused with 413 as it passes (``api.body``): the
#: pictures never travel in it, so 200 steps of 1000 characters are well inside.
MAX_PUT_BYTES = 2 * 1024 * 1024
KINDS = ("tooltip", "modal")
PLACEMENTS = ("auto", "top", "bottom", "left", "right")
#: F3: the real click the learner makes at a step - the player's tooltip starts with "Right-click" / "Double-click"
#: when so; "left" is the default (a record from before the field, an imported step, a step added from a still).
CLICKS = ("left", "right", "double", "none")
#: F4: how the player draws the hotspot - the outlined, pulsing box (the default), or a beacon: a pulsing ring
#: with a dot at the hotspot's centre. The page's ``CLICKS`` / ``MARKERS`` (``lib/walkthrough.ts``) are the same.
MARKERS = ("box", "beacon")
STEP_IMAGE_RE = re.compile(r"^step-([0-9a-f]{12})\.png$")
STALE_MESSAGE = "This walkthrough was changed elsewhere: reload it."
PNG_MAGIC = captures.PNG_MAGIC


class StaleRevision(Exception):
    """The caller's revision is not the record's: somebody saved in between."""


class NoSuchStep(LookupError):
    """A step id the walkthrough does not hold."""


# One lock per walkthrough: a save, an added step and a replaced picture each
# read the record, change it and publish it, and two of them interleaved would
# lose one's change (the revision check guards the CALLERS' staleness, not the
# server's own read-modify-write).
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(wid: str) -> threading.Lock:
    with _locks_guard:
        lock = _locks.get(wid)
        if lock is None:
            lock = _locks[wid] = threading.Lock()
        return lock


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _dir(wid: str) -> Path:
    return WALKTHROUGHS_DIR / wid


def _record_path(wid: str) -> Path:
    return _dir(wid) / RECORD_NAME


def step_image_name(sid: str) -> str:
    return f"step-{sid}.png"


def get_walkthrough(wid: str) -> dict | None:
    if not is_hex12(wid):
        return None
    path = _record_path(wid)
    if not path.is_file():
        return None
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    # A record from before the instruction or the note existed reads as "" for every step; one from before the
    # click kind and the marker (F3, F4) reads "left" and "box" - every existing walkthrough looks as it did;
    # one from before the written narration (V2) reads "" for it, and null for when it was reviewed.
    for step in rec.get("steps") or []:
        if isinstance(step, dict):
            step.setdefault("instruction", "")
            step.setdefault("note", "")
            step.setdefault("narration", "")
            step.setdefault("click", CLICKS[0])
            step.setdefault("marker", MARKERS[0])
    rec.setdefault("reviewed_at", None)
    return rec


def has_picture(step: dict) -> bool:
    """Whether the step has a picture at all (W2: an imported step may not, yet)."""
    return bool(step.get("image"))


def list_walkthroughs() -> list[dict]:
    """Every walkthrough on disk, newest first by ``updated_at``; the API filters by owner."""
    if not WALKTHROUGHS_DIR.is_dir():
        return []
    out = []
    for d in WALKTHROUGHS_DIR.iterdir():
        if is_hex12(d.name):
            rec = get_walkthrough(d.name)
            if rec:
                out.append(rec)
    out.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    return out


def chapter_count(steps: list[dict]) -> int:
    """How many steps start a chapter (a non-empty chapter name)."""
    return sum(1 for s in steps if (s.get("chapter") or "").strip())


def narration_of(step: dict) -> str:
    """What is said at a step: the instruction when it is not blank, else the
    text. The ONE rule (the page's ``narrationOf`` is the same); the
    transcript, and later the narrated video, read it."""
    instruction = step.get("instruction") or ""
    return instruction if instruction.strip() else (step.get("text") or "")


def transcript_markdown(record: dict) -> str:
    """The walkthrough as a transcript, in Markdown: the name as the title,
    each chapter as a heading at the step that starts it (the steps before
    any chapter under none), each step a numbered item carrying its
    narration ("(no instruction yet)" when there is none), a step's further
    lines indented under its number. Byte for byte what the page's
    ``transcript`` (``lib/walkthrough.ts``) writes - the two tests name each
    other."""
    name = (record.get("name") or "").strip() or "Walkthrough"
    lines = [f"# {name}", ""]
    steps = record.get("steps") or []
    if not steps:
        lines.append("(no steps yet)")
    for number, step in enumerate(steps, start=1):
        chapter = (step.get("chapter") or "").strip()
        if chapter:
            if lines[-1] != "":
                lines.append("")
            lines += [f"## {chapter}", ""]
        # The same two replaces as the page's ``plainText``: a raw document's CRLF or CR is one line break here too,
        # so the two writers agree byte for byte whatever the record holds (the API stores LF; a hand-made record may not).
        narration = narration_of(step).replace("\r\n", "\n").replace("\r", "\n").strip() or "(no instruction yet)"
        parts = narration.split("\n")
        lines.append(f"{number}. {parts[0]}")
        lines.extend("   " + part for part in parts[1:])
    return "\n".join(lines) + "\n"


def summary(rec: dict) -> dict:
    """The record as the list answers it: counts and the id of the first step
    WITH a picture for a thumbnail (an imported step may have none yet), never
    the steps themselves (no texts and no instructions travel in a list)."""
    steps = rec.get("steps") or []
    first = next((s for s in steps if has_picture(s)), None)
    return {
        "id": rec["id"], "name": rec.get("name") or "", "owner_id": rec.get("owner_id"), "owner_name": rec.get("owner_name"),
        "created_at": rec.get("created_at"), "updated_at": rec.get("updated_at"), "revision": int(rec.get("revision") or 1),
        "step_count": len(steps), "chapter_count": chapter_count(steps),
        "first_step_id": first["id"] if first else None,
    }


def _write_record(wid: str, record: dict) -> None:
    d = _dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"walkthrough.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    replace_with_retry(tmp, _record_path(wid))


def png_size(path: Path) -> tuple[int, int] | None:
    """A PNG's size from its own header (IHDR, bytes 16-24), or None when the
    file is not a PNG: the one read a picture gets before anything draws it."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if len(head) < 24 or not head.startswith(PNG_MAGIC) or head[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", head[16:24])
    if width < 1 or height < 1:
        return None
    return int(width), int(height)


def held_pictures(wid: str) -> dict[str, tuple[int, int]]:
    """The step pictures the walkthrough's folder holds, ``{file name: (width,
    height)}``, read from the files themselves: the validation context a save
    is checked against, so a step can only name a picture that is there, at
    the size it really is."""
    d = _dir(wid)
    if not is_hex12(wid) or not d.is_dir():
        return {}
    out: dict[str, tuple[int, int]] = {}
    for path in d.iterdir():
        if STEP_IMAGE_RE.fullmatch(path.name) and path.is_file():
            size = png_size(path)
            if size:
                out[path.name] = size
    return out


def find_step(rec: dict, sid: str) -> tuple[int, dict] | None:
    for i, step in enumerate(rec.get("steps") or []):
        if step.get("id") == sid:
            return i, step
    return None


def step_image_path(wid: str, sid: str) -> Path | None:
    """The file a step's picture is, proven under the walkthrough's folder;
    None when the walkthrough, the step or the file is not there."""
    rec = get_walkthrough(wid)
    if rec is None or not is_hex12(sid):
        return None
    found = find_step(rec, sid)
    if found is None or not has_picture(found[1]):
        return None
    return file_under(_dir(wid), str(found[1].get("image") or ""))


def create(name: str, owner_id: str | None, owner_name: str | None) -> dict:
    wid = new_id()
    now = _now()
    record = {
        "id": wid, "name": (name or "").strip()[:MAX_NAME_CHARS] or "Walkthrough",
        "owner_id": owner_id, "owner_name": owner_name,
        "created_at": now, "updated_at": now, "revision": 1, "version": DOCUMENT_VERSION, "steps": [], "reviewed_at": None,
    }
    _write_record(wid, record)
    return record


def _copy_file(wid: str, sid: str, src: Path, what: str, frame: tuple[int, int] | None = None) -> tuple[str, int, int, Placement | None]:
    """THE one copy routine for a step's picture: ``src`` copied to a
    temporary file beside the step's, its PNG header read, the file published
    atomically as ``step-<sid>.png``. Returns the file's name, its size and,
    when ``frame`` was given and the picture is not that size already, how
    the picture was placed on the frame (W2b: drawn centred on a canvas of the
    frame's size by :func:`_draw_in_frame`, on the same temporary file before
    it is published). ``ValueError`` (naming ``what``: "The capture's
    picture", "The guide's picture x.png") when the file is not a PNG - the
    copy is removed again and nothing is left behind. The caller has already
    proven ``src`` under the folder it belongs to; this reads it and nothing
    else."""
    d = _dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    name = step_image_name(sid)
    tmp = d / f"{name}.{uuid.uuid4().hex[:8]}.tmp"
    shutil.copyfile(src, tmp)
    size = png_size(tmp)
    if size is None:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"{what} is not a PNG; it cannot be a step.")
    placement = None
    if frame is not None and size != frame:
        try:
            placement = place_in_frame(size[0], size[1], frame[0], frame[1])
            _draw_in_frame(tmp, frame, placement)
        except ValueError:  # the still does not fit the frame: nothing is left behind
            tmp.unlink(missing_ok=True)
            raise
        except Exception as exc:  # a picture Pillow cannot decode: nothing is left behind
            tmp.unlink(missing_ok=True)
            raise ValueError(f"{what} could not be drawn on the frame: {exc}") from None
        size = frame
    replace_with_retry(tmp, d / name)
    return name, size[0], size[1], placement


def _copy_picture(wid: str, sid: str, cid: str, frame: tuple[int, int] | None = None) -> tuple[str, int, int, bool, Placement | None]:
    """Copy the capture's CURRENT picture - the oracle's answer, the annotated
    one when there is one - to ``step-<sid>.png`` through :func:`_copy_file`
    (on ``frame`` when one is given, W2b). Returns the file's name, its size,
    whether the capture was annotated and the placement on the frame, if any.
    ``LookupError`` when the capture or its picture is not there; ``ValueError``
    when the picture is not a PNG (the copy is removed again)."""
    rec = captures.get_capture(cid)
    src = captures.image_path(cid)
    if rec is None or src is None:
        raise LookupError("The capture's image is missing.")
    name, width, height, placement = _copy_file(wid, sid, src, "The capture's picture", frame=frame)
    return name, width, height, bool(rec.get("annotated")), placement


def _new_step(
    sid: str, image: str, width: int, height: int, cid: str, annotated: bool, *,
    hotspot: dict | None = None, click: str = "left", marker: str = "box", text: str = "", instruction: str = "", chapter: str = "",
) -> dict:
    """A step as a still makes one: the picture, no hotspot and empty texts unless a recording (F1) gives them -
    the hotspot (clamped by the caller), the click kind (F3), the marker (F4) and the text."""
    return {
        "id": sid, "image": image, "width": width, "height": height, "hotspot": hotspot,
        "kind": "tooltip", "text": text, "instruction": instruction, "placement": "auto", "chapter": chapter, "note": "",
        "narration": "", "source": {"capture_id": cid, "annotated": annotated}, "click": click, "marker": marker,
    }


def add_step(
    wid: str, capture_id: str, after: str | None = None, *,
    hotspot: dict | None = None, frame: tuple[int, int] | None = None,
    click: str = "left", marker: str = "box", text: str = "", instruction: str = "", chapter: str = "",
) -> tuple[dict, int]:
    """A new step from the capture's picture, inserted after step ``after`` or
    appended, the record's revision +1. A recording (F1) gives the step its
    ``hotspot`` (in the still's pixels, clamped into the picture - moved with
    the still when ``frame`` draws it centred on the run's frame, as
    :func:`replace_picture` does), its ``click`` kind, its ``marker`` and its
    ``text`` / ``instruction`` / ``chapter``; a still from the picker gives
    none. Returns the record and the new step's position (0-based).
    ``LookupError`` for no such walkthrough or a missing picture,
    :class:`NoSuchStep` for an ``after`` the walkthrough does not hold,
    ``ValueError`` at ``MAX_STEPS`` or for a still that does not fit the frame
    (nothing written)."""
    with _lock(wid):
        rec = get_walkthrough(wid)
        if rec is None:
            raise LookupError("No such walkthrough.")
        steps = list(rec.get("steps") or [])
        if len(steps) >= MAX_STEPS:
            raise ValueError(f"A walkthrough can hold at most {MAX_STEPS} steps.")
        position = len(steps)
        if after is not None:
            found = find_step(rec, after)
            if found is None:
                raise NoSuchStep("No such step to insert after.")
            position = found[0] + 1
        sid = new_id()
        image, width, height, annotated, placement = _copy_picture(wid, sid, capture_id, frame=frame)
        placed = clamp_hotspot(hotspot_in_frame(hotspot, placement), width, height)
        steps.insert(position, _new_step(
            sid, image, width, height, capture_id, annotated,
            hotspot=placed, click=click, marker=marker, text=text, instruction=instruction, chapter=chapter,
        ))
        rec["steps"] = steps
        rec["revision"] = int(rec.get("revision") or 1) + 1
        rec["updated_at"] = _now()
        _write_record(wid, rec)
        return rec, position


def clamp_hotspot(hotspot: dict | None, width: int, height: int) -> dict | None:
    """The hotspot kept inside a ``width`` x ``height`` picture: moved in when
    it hangs over an edge, shrunk when it is larger than the picture, and
    dropped (None) when the picture cannot hold ``MIN_HOTSPOT_SIDE`` a side.
    The frontend's ``clampHotspot`` (``lib/walkthrough.ts``) is the same rule."""
    if not hotspot:
        return None
    if width < MIN_HOTSPOT_SIDE or height < MIN_HOTSPOT_SIDE:
        return None
    w = max(MIN_HOTSPOT_SIDE, min(int(hotspot["width"]), width))
    h = max(MIN_HOTSPOT_SIDE, min(int(hotspot["height"]), height))
    x = max(0, min(int(hotspot["x"]), width - w))
    y = max(0, min(int(hotspot["y"]), height - h))
    return {"x": x, "y": y, "width": w, "height": h}


#: ``replace_picture``'s "keep the step's own hotspot" (the default): a value no caller's hotspot can be.
KEEP_HOTSPOT = object()


def is_workshop_source(source) -> bool:
    """Whether a step's ``source`` says it came from a course workshop (W2: ``{course, slug, …}``)."""
    return isinstance(source, dict) and bool(source.get("course")) and bool(source.get("slug"))


def source_role(source) -> str | None:
    """W2f: "overview" or "closing" for a step of a workshop import that frames the video - made from the guide's
    opening, or from the figure after its last step, not from an item of it - None for any other step."""
    return str(source["role"]) if is_workshop_source(source) and source.get("role") else None


def has_guide_picture(step: dict) -> bool:
    """Whether the step's picture is the guide's own (W2c): imported with the step, never replaced since -
    its workshop ``source`` still names the guide's ``image``. Export to course never writes such a step."""
    source = step.get("source")
    return has_picture(step) and is_workshop_source(source) and bool(source.get("image"))


def captured_source(old, capture_id: str, annotated: bool) -> dict:
    """The ``source`` of a step whose picture a capture has just replaced (W2c, C1): a workshop step KEEPS where
    it came from - its course, slug, alt text and launcher - with ``image`` null (the picture is no longer the
    guide's) and the capture's ``capture_id`` and ``annotated`` merged in - a frame step (W2f) keeps its ``role``
    too, so the export still leaves it out; any other step's is the capture's own ``{capture_id, annotated}``, as
    before W2c."""
    capture = {"capture_id": capture_id, "annotated": bool(annotated)}
    if not is_workshop_source(old):
        return capture
    return {"course": old["course"], "slug": old["slug"], "image": None, "alt": old.get("alt") or "",
            "launcher": old.get("launcher"), **({"role": old["role"]} if source_role(old) else {}), **capture}

#: W2b, the frame of a guided capture's run (Window kind: the widest width x the tallest height of its
#: stills so far). A smaller still is drawn centred on a TRANSPARENT canvas of the frame's size (alpha 0
#: outside the still, the still itself opaque), so the run's pictures are one size and the player's
#: stage shows through in either theme; a still that does not fit is refused (the page never sends such
#: a frame: a larger still grows the frame first). A side is bounded as a capture's is, and the whole by
#: pixels - the canvas is allocated whole, so the cap is the one the annotation decode already uses.
MAX_FRAME_SIDE = captures.capture.MAX_DIMENSION
MAX_FRAME_PIXELS = captures.MAX_ANNOTATE_PIXELS


def frame_refusal(width: int, height: int) -> str | None:
    """Why a ``width`` x ``height`` frame is refused, or None: a side outside
    1..``MAX_FRAME_SIDE``, or more than ``MAX_FRAME_PIXELS`` pixels in all. Pure."""
    if not (1 <= width <= MAX_FRAME_SIDE and 1 <= height <= MAX_FRAME_SIDE):
        return f"A frame's sides must be 1-{MAX_FRAME_SIDE:,} pixels: {width} x {height} is not."
    if width * height > MAX_FRAME_PIXELS:
        return f"A frame may hold at most {MAX_FRAME_PIXELS:,} pixels: {width} x {height} is {width * height:,}."
    return None


#: Where a still sits on a frame: its top-left at ``dx``, ``dy`` (it is never scaled).
Placement = tuple[int, int]


def place_in_frame(width: int, height: int, frame_width: int, frame_height: int) -> Placement:
    """Where a ``width`` x ``height`` still goes on a ``frame_width`` x
    ``frame_height`` canvas it fits: centred, by whole pixels. ``ValueError``
    when it does not fit (the page sends no such frame). Pure."""
    if width > frame_width or height > frame_height:
        raise ValueError(f"The frame ({frame_width} x {frame_height}) is smaller than the still ({width} x {height}).")
    return (frame_width - width) // 2, (frame_height - height) // 2


def hotspot_in_frame(hotspot: dict | None, placement: Placement | None) -> dict | None:
    """The hotspot given in the still's pixels, moved with the still onto the
    frame (``clamp_hotspot`` then keeps it inside). Pure."""
    if not hotspot or placement is None:
        return hotspot
    dx, dy = placement
    return {"x": dx + int(hotspot["x"]), "y": dy + int(hotspot["y"]), "width": int(hotspot["width"]), "height": int(hotspot["height"])}


def _draw_in_frame(path: Path, frame: tuple[int, int], placement: Placement) -> None:
    """Draw the PNG at ``path`` on a transparent canvas of the frame's size,
    where :func:`place_in_frame` put it, and write the canvas back to ``path``."""
    from PIL import Image  # the one picture-drawing routine of this module; Pillow is a requirement already

    canvas = Image.new("RGBA", frame, (0, 0, 0, 0))
    with Image.open(path) as still:
        picture = still.convert("RGBA")
    canvas.paste(picture, placement)
    canvas.save(path, format="PNG")


def replace_picture(
    wid: str, sid: str, capture_id: str, hotspot=KEEP_HOTSPOT, frame: tuple[int, int] | None = None, marker: str | None = None,
) -> dict:
    """Replace a step's picture with the capture's current one (copied again
    through the oracle) - the FIRST picture of a step that had none; the
    hotspot is kept, clamped to the new size, unless ``hotspot`` is given (a
    rectangle, clamped into the new picture, or None for none - the guided
    capture's pointer rule); with ``frame`` (W2b) a smaller picture is drawn
    centred on a transparent canvas of the frame's size and a given hotspot -
    in the still's pixels - moves with it (a picture that does not fit is a
    ``ValueError``, nothing written); with ``marker`` (F4) the step's marker is
    set - Capture steps sets "beacon" on the steps it pictures - else kept; the
    revision +1. ``LookupError`` for no such walkthrough or picture,
    :class:`NoSuchStep` for no such step."""
    with _lock(wid):
        rec = get_walkthrough(wid)
        if rec is None:
            raise LookupError("No such walkthrough.")
        found = find_step(rec, sid)
        if found is None:
            raise NoSuchStep("No such step.")
        index, step = found
        image, width, height, annotated, placement = _copy_picture(wid, sid, capture_id, frame=frame)
        wanted = step.get("hotspot") if hotspot is KEEP_HOTSPOT else hotspot_in_frame(hotspot, placement)
        # The step's anchor stays (``{**step}``); a workshop step keeps where in the guide it came from (W2c).
        step = {**step, "image": image, "width": width, "height": height,
                "hotspot": clamp_hotspot(wanted, width, height),
                "source": captured_source(step.get("source"), capture_id, annotated),
                "marker": marker if marker is not None else step.get("marker", MARKERS[0])}
        rec["steps"][index] = step
        rec["revision"] = int(rec.get("revision") or 1) + 1
        rec["updated_at"] = _now()
        _write_record(wid, rec)
        return rec


def _sweep_pictures(wid: str, keep: set[str]) -> int:
    """Delete the step pictures no step names any more. Returns how many went."""
    gone = 0
    d = _dir(wid)
    if not d.is_dir():
        return 0
    for path in list(d.iterdir()):
        if STEP_IMAGE_RE.fullmatch(path.name) and path.name not in keep and path.is_file():
            try:
                path.unlink()
                gone += 1
            except OSError as exc:
                log.warning("Walkthrough %s: could not remove the dropped picture %s: %s", wid, path.name, exc)
    return gone


def keep_anchor(step: dict, rec: dict) -> dict:
    """A saved step with its anchor (W2c, C1): the anchor the record holds for the step's id - the server's,
    set by the import; the builder never edits it and does not send it - else the one the document carries,
    else none (no ``anchor`` key, as a record from before W2c reads)."""
    held = next((s.get("anchor") for s in rec.get("steps") or [] if s.get("id") == step.get("id")), None)
    anchor = held or step.get("anchor")
    step.pop("anchor", None)
    if anchor:
        step["anchor"] = dict(anchor)
    return step


def keep_narration(step: dict, rec: dict) -> dict:
    """A saved step with its written narration (V2, the ``keep_anchor`` pattern): the one the body carries
    when it has a ``narration`` key (the schema reads a body without one as None), else the one the record
    holds for the step's id - the builder neither shows nor sends it this round and loses nothing - else ""."""
    if step.get("narration") is None:
        held = next((s.get("narration") for s in rec.get("steps") or [] if s.get("id") == step.get("id")), None)
        step["narration"] = held or ""
    return step


def set_narrations(wid: str, narrations: dict[str, str], *, reviewed: bool | None = None) -> dict:
    """The ONE routine that writes a step's narration (V3's writer, V4's PATCH): each ``{sid: text}`` onto
    the step with that id - the text through the save's rules (control characters stripped, cut at
    ``MAX_NARRATION_CHARS``) - ``instruction`` and ``text`` untouched, the revision +1, under the
    walkthrough's lock. With ``reviewed`` given, the record's ``reviewed_at`` is set to now (True) or
    cleared (False). ``LookupError`` for no such walkthrough, ``KeyError`` naming an unknown step id (nothing
    written). Returns the record as written."""
    with _lock(wid):
        rec = get_walkthrough(wid)
        if rec is None:
            raise LookupError("No such walkthrough.")
        by_id = {s.get("id"): s for s in rec.get("steps") or []}
        for sid in narrations:
            if sid not in by_id:
                raise KeyError(sid)
        for sid, text in narrations.items():
            by_id[sid]["narration"] = strip_control_characters(text or "")[:MAX_NARRATION_CHARS]
        if reviewed is not None:
            rec["reviewed_at"] = _now() if reviewed else None
        rec["revision"] = int(rec.get("revision") or 1) + 1
        rec["updated_at"] = _now()
        _write_record(wid, rec)
        return rec


def save(wid: str, document: dict, revision: int) -> dict:
    """Replace the whole walkthrough with ``document`` (already validated by
    ``api.schemas.WalkthroughIn`` against the pictures the folder holds):
    the name and the steps, the revision +1. ``revision`` must be the record's
    current one, else :class:`StaleRevision` and nothing is written. The
    record is published first; the pictures no step names are removed after."""
    with _lock(wid):
        rec = get_walkthrough(wid)
        if rec is None:
            raise LookupError("No such walkthrough.")
        current = int(rec.get("revision") or 1)
        if int(revision) != current:
            raise StaleRevision(STALE_MESSAGE)
        steps = [keep_narration(keep_anchor(dict(s), rec), rec) for s in document.get("steps") or []]
        rec = {
            **rec,
            "name": (document.get("name") or "").strip()[:MAX_NAME_CHARS] or rec.get("name") or "Walkthrough",
            "steps": steps, "revision": current + 1, "updated_at": _now(), "version": DOCUMENT_VERSION,
        }
        _write_record(wid, rec)
        _sweep_pictures(wid, {s["image"] for s in steps})
        return rec


def delete_walkthrough(wid: str) -> bool:
    """Remove the folder - under the walkthrough's own lock, so a save, an
    add or a replace in flight finishes first and finds nothing to write
    afterwards; the lock leaves the table inside the same critical section,
    so no later request shares an object a saver may still hold."""
    if not is_hex12(wid):
        return False
    with _lock(wid):
        d = _dir(wid)
        if not d.is_dir():
            return False
        shutil.rmtree(d, ignore_errors=True)
        with _locks_guard:
            _locks.pop(wid, None)
        return True


def duplicate(wid: str, owner_id: str | None, owner_name: str | None) -> dict | None:
    """A copy named "<name> (copy)", the pictures copied, the steps as they are
    (their ids kept: they need only be unique within a walkthrough), revision
    1, owned by the caller. None for no such walkthrough."""
    with _lock(wid):
        rec = get_walkthrough(wid)
        if rec is None:
            return None
        new = new_id()
        now = _now()
        steps = []
        for step in rec.get("steps") or []:
            if not has_picture(step):
                # A step without a picture yet (an imported one): copied as it is, there is no file.
                steps.append(dict(step))
                continue
            src = file_under(_dir(wid), str(step.get("image") or ""))
            if src is None:
                log.warning("Walkthrough %s: step %s has no picture on disk; it is left out of the copy.", wid, step.get("id"))
                continue
            _dir(new).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, _dir(new) / src.name)
            steps.append(dict(step))
        # "(copy)" is kept whatever the name's length: the base is shortened to make room for it.
        suffix = " (copy)"
        base = (rec.get("name") or "Walkthrough")[:MAX_NAME_CHARS - len(suffix)].rstrip()
        name = f"{base}{suffix}"
        record = {
            "id": new, "name": name, "owner_id": owner_id, "owner_name": owner_name,
            "created_at": now, "updated_at": now, "revision": 1, "version": DOCUMENT_VERSION, "steps": steps, "reviewed_at": None,
        }
        if rec.get("source"):
            # A copy of its own (W2e: ``source.workshops`` is a list), as the file will hold it.
            record["source"] = json.loads(json.dumps(rec["source"]))
        _write_record(new, record)
        return record


# -- the import of a course workshop (W2) ------------------------------------------------------------

def too_many_steps_message(total: int, count: int = 1) -> str:
    """The import's refusal past ``MAX_STEPS`` (W2e: the bound is over the chosen workshops TOGETHER): "The workshop
    has more steps than a walkthrough holds (250 of 200)." for one workshop, "The 3 workshops together have …" for
    several. Pure."""
    what = "The workshop has" if count <= 1 else f"The {count} workshops together have"
    return f"{what} more steps than a walkthrough holds ({total} of {MAX_STEPS})."


def create_from_workshop(name: str, owner_id: str | None, owner_name: str | None, source: dict, steps: list[dict]) -> dict:
    """A new walkthrough built from a parsed workshop (``services.workshops``) -
    or, since W2e, from several of one course, their steps already joined:
    ``source`` is ``{course, slug, title, version, workshops}`` and each of
    ``steps`` carries ``chapter``, ``instruction``, ``text``, ``note``, ``source``
    (``{course, slug, image, alt, launcher}`` - its OWN workshop's; ``role`` too for
    the frame's Overview and Closing, W2f, which then click nothing) and ``picture`` -
    the guide image as a ``Path`` already proven under the courses folder, or None.
    Every picture goes through the ONE copy routine (:func:`_copy_file`); a step
    whose picture is missing or not a PNG imports WITHOUT a picture (logged, never
    an error - the desktop app captures it later). ``ValueError`` past ``MAX_STEPS``
    (over every workshop's steps together, :func:`too_many_steps_message`) before
    anything is written; the planned record is validated with the save's own model
    (``api.schemas.WalkthroughIn``, the belt under the parser's rules) before it is
    written, and an invalid plan is a ``ValueError`` naming the field with nothing
    left behind; a failure while copying removes the folder again, so no half-made
    walkthrough is left behind. Revision 1; returns the record."""
    # Lazy: ``api.schemas`` imports this module for its constants, so the import cannot sit at the top.
    from pydantic import ValidationError

    from api.schemas import WalkthroughIn, plain_validation_error

    if len(steps) > MAX_STEPS:
        raise ValueError(too_many_steps_message(len(steps), len(source.get("workshops") or ()) or 1))
    wid = new_id()
    now = _now()
    out: list[dict] = []
    try:
        for parsed in steps:
            sid = new_id()
            image, width, height = None, 0, 0
            step_source = dict(parsed.get("source") or {})
            picture = parsed.get("picture")
            if picture is not None:
                try:
                    image, width, height, _ = _copy_file(wid, sid, Path(picture), f"The guide's picture {Path(picture).name}")
                except (OSError, ValueError) as exc:
                    log.warning("Workshop import %s: step %d imports without its picture: %s", source.get("slug"), len(out) + 1, exc)
                    image, width, height = None, 0, 0
            if image is None and "image" in step_source:
                step_source["image"] = None
            # An imported step is "left" and "box" (F3, F4): the guide's words say what to do - a frame step (W2f,
            # the Overview or the Closing) has nothing to click: "none".
            made = {
                "id": sid, "image": image, "width": width, "height": height, "hotspot": None,
                "kind": "tooltip", "text": parsed.get("text") or "", "instruction": parsed.get("instruction") or "",
                "placement": "auto", "chapter": parsed.get("chapter") or "", "note": parsed.get("note") or "",
                "narration": "", "source": step_source, "click": "none" if source_role(step_source) else CLICKS[0], "marker": MARKERS[0],
            }
            if parsed.get("anchor"):
                # W2c: where in the guide the step is - kept through every replaced picture and save (C1).
                made["anchor"] = dict(parsed["anchor"])
            out.append(made)
        record = {
            "id": wid, "name": (name or "").strip()[:MAX_NAME_CHARS] or "Walkthrough",
            "owner_id": owner_id, "owner_name": owner_name,
            "created_at": now, "updated_at": now, "revision": 1, "version": DOCUMENT_VERSION,
            "source": dict(source), "steps": out, "reviewed_at": None,
        }
        # The belt: what the builder's save would refuse, the import refuses first - against the pictures just copied.
        try:
            WalkthroughIn.model_validate(
                {"version": DOCUMENT_VERSION, "name": record["name"], "revision": 1, "steps": out},
                context={"pictures": held_pictures(wid)},
            )
        except ValidationError as exc:
            raise ValueError(f"The imported walkthrough is not valid: {plain_validation_error(exc)}") from None
        _write_record(wid, record)
    except Exception:
        shutil.rmtree(_dir(wid), ignore_errors=True)
        raise
    return record


# -- the narrated video (W3) ---------------------------------------------------------------------------

#: A fenced code block's fence - ``` or ~~~ at the start of a line. The W2 import keeps a guide's code
#: between its fences for exactly this: the narration skips what the learner types.
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]*)`")
#: An image or a link: ``![alt](src)`` / ``[text](href)`` -> its text.
_IMAGE_OR_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.S)
#: Emphasis by a single ``*`` or ``_`` round a span that neither starts nor ends with a space, and whose marks
#: do not sit inside a word - so ``win_preview.ktr`` and ``2*3`` are read as they are.
_EMPHASIS_RE = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])|(?<![\w_])_(?!\s)([^_\n]+?)(?<!\s)_(?![\w_])")
#: What a line may start with that is not said: a heading's hashes, a quote's ``>``, a bullet or a number.
_LINE_MARK_RE = re.compile(r"^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)+")
#: HTML typed by hand: a line break tag is a space, any other tag (a letter after ``<`` or ``</``) goes; a
#: ``<`` that is not a tag (``2 < 3``) stays. Entities (``&amp;``) are decoded AFTER the tags go, so a text
#: that reads ``&lt;tag&gt;`` is spoken as "<tag>", not stripped.
_BR_RE = re.compile(r"<br\s*/?>", re.I)
_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>")
_STRIKE_RE = re.compile(r"~~(.+?)~~", re.S)
#: A Markdown escape, ``\*`` and the rest of the escapable set: spoken as the character itself, never as a mark.
_ESCAPED_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!~|<>])")
_ESCAPABLE = "\\`*_{}[]()#+-.!~|<>"
_PLACEHOLDERS = {char: chr(0xE000 + i) for i, char in enumerate(_ESCAPABLE)}
_RESTORE_RE = re.compile("[" + "".join(re.escape(p) for p in _PLACEHOLDERS.values()) + "]")
_RESTORE = {placeholder: char for char, placeholder in _PLACEHOLDERS.items()}


def spoken_text(markdown: str | None) -> str:
    """A step's Markdown as SPOKEN text, the ONE rule (the video's snapshot reads every narration through
    it): fenced code blocks dropped whole - an unclosed fence drops to the end - a heading's hashes, a
    quote's ``>`` and a list's bullets and numbers taken off the line, HTML tags gone (a ``<br>`` a space)
    and entities decoded, an escaped mark (``\\*``) its character, inline code kept without its backticks,
    images and links reduced to their text, bold, emphasis and strikethrough to their words, the lines
    joined by one space with the whitespace collapsed. Pure."""
    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    kept = []
    fenced = False
    for line in text.split("\n"):
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        kept.append(_LINE_MARK_RE.sub("", line))
    joined = _TAG_RE.sub(" ", _BR_RE.sub(" ", " ".join(kept)))
    joined = html.unescape(joined)
    # An escaped mark is held apart while the marks are read, then put back as its character.
    joined = _ESCAPED_RE.sub(lambda m: _PLACEHOLDERS[m.group(1)], joined)
    joined = _INLINE_CODE_RE.sub(r"\1", joined)
    joined = _IMAGE_OR_LINK_RE.sub(r"\1", joined)
    for _ in range(2):  # ``***both***`` and ``**_nested_**`` take two passes
        joined = _BOLD_RE.sub(lambda m: m.group(1) or m.group(2) or "", joined)
        joined = _EMPHASIS_RE.sub(lambda m: m.group(1) or m.group(2) or "", joined)
        joined = _STRIKE_RE.sub(r"\1", joined)
    joined = _RESTORE_RE.sub(lambda m: _RESTORE[m.group(0)], joined)
    return " ".join(joined.split())


def step_narration(step: dict, *, notes: bool) -> str:
    """What the video SAYS at a step: the step's written ``narration`` (V2) through :func:`spoken_text` when
    it is not blank - the note NOT appended, the writer already folded it in - else :func:`narration_of` (the
    instruction, else the text) through :func:`spoken_text`, and with ``notes`` the step's note (the guide's
    "Under the hood" hint) as a second paragraph after a blank line - the TTS pauses at the paragraph; no
    bracket tag is ever written (the engines strip those to "..."). "" for a step with nothing to say: a
    silent slide."""
    written = spoken_text(step.get("narration") or "")
    if written:
        return written
    spoken = spoken_text(narration_of(step))
    if notes:
        note = spoken_text(step.get("note") or "")
        if note:
            spoken = f"{spoken}\n\n{note}" if spoken else note
    return spoken


def copy_for_video(wid: str, dest: Path) -> tuple[dict, int]:
    """The record as it is now and its pictures copied into ``dest`` (made if need be) - what a video
    project is made from - under the walkthrough's own lock, so a save in flight cannot sweep a picture
    between the record read and its copy. Returns the record and the bytes copied. ``LookupError`` for no
    such walkthrough; a picture a step names that is not on disk is logged and left out (that step
    renders as a card)."""
    with _lock(wid):
        rec = get_walkthrough(wid)
        if rec is None:
            raise LookupError("No such walkthrough.")
        dest.mkdir(parents=True, exist_ok=True)
        copied = 0
        for step in rec.get("steps") or []:
            if not has_picture(step):
                continue
            src = file_under(_dir(wid), str(step.get("image") or ""))
            if src is None:
                log.warning("Walkthrough %s: step %s names a picture that is not on disk; the video shows a card for it", wid, step.get("id"))
                continue
            target = dest / src.name
            shutil.copyfile(src, target)
            copied += target.stat().st_size
        return rec, copied
