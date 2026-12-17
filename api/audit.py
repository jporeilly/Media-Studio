"""The audit log: one vocabulary of actions, and the one call that writes them.

Every mutating endpoint records what happened (``tests/test_audit.py`` has a
guard that fails the build when a new one does not). Admins read the log at
``GET /api/admin/audit`` and trim it at
``POST /api/admin/maintenance/purge-audit`` (``api/routers/admin.py``).

**The vocabulary.** Actions are dotted ``area.verb`` and every one of them is a
named constant below. OpenSight - the reference implementation - uses bare
snake_case written inline at the call site, and it drifted: the same event is
``update_settings`` in one router and ``settings_update`` in another, so no
filter can find both. Naming them here means a typo is an ImportError rather
than a row nobody will ever find again. ``ACTIONS`` is the whole vocabulary and
``tests/test_audit.py`` checks that every ``audit(...)`` call in ``api/routers``
passes one of these names rather than a string literal.

**Entities.** The dotted prefix names the feature AREA the action belongs to
(``slides.update``, ``ai.translate``); the ``entity`` column says what the row
points at, which for both of those is the project. ``ENTITIES`` is that short
vocabulary, ``entity_id`` is the thing's id (a project id, a user id, a job id)
and ``detail`` is free text for a human.

**Secrets.** Never put a value in ``detail`` that would be embarrassing to read
back. A settings change records the KEY NAMES that changed and nothing else -
the password policy lives in settings, and so will anything else an admin can
configure.
"""

from api import store
from utils.logger import get_logger

log = get_logger("AUDIT")

# ── the vocabulary ───────────────────────────────────────────────────────────
# Authentication (``auth.login_failed`` is the one action with no user row
# behind it: the username that was tried is recorded, user_id stays NULL).
AUTH_LOGIN = "auth.login"
AUTH_LOGIN_FAILED = "auth.login_failed"
AUTH_LOGOUT = "auth.logout"
AUTH_PASSWORD_CHANGE = "auth.password_change"

# Accounts (admins acting on somebody's account).
USER_CREATE = "user.create"
USER_UPDATE = "user.update"
USER_RESET_PASSWORD = "user.reset_password"

# Studio settings (key names only - never the values).
SETTINGS_UPDATE = "settings.update"
SETTINGS_PASSWORD_POLICY = "settings.password_policy"

# Projects.
PROJECT_IMPORT = "project.import"
PROJECT_DELETE = "project.delete"
PROJECT_TRANSCRIBE = "project.transcribe"
PROJECT_TRANSCRIPT_EDIT = "project.transcript_edit"
# The per-sentence narration adjustment (offset / mute / voice / speed). Its own
# action rather than ``transcript_edit``: that one changes what is SAID, this one
# changes only when and how it is spoken, and an admin asking "who moved this
# sentence" should not have to read through every text save. The detail carries
# field names only - never the sentence.
PROJECT_TRANSCRIPT_TIMING = "project.transcript_timing"
PROJECT_GENERATE = "project.generate"
PROJECT_REVOICE = "project.revoice"
# The edit: which ranges of the source are kept (``services.edit``), stored or
# cleared. The detail carries the range count and the seconds removed - never
# the times, which would say where every cut is, and never any text.
PROJECT_EDIT = "project.edit"
# A rendered video published to Vimeo (``services.vimeo``): the row is written by
# the job once the video is there - "<name> -> vimeo <id> (<privacy>)" - never
# the token, never the description.
PROJECT_VIMEO_PUBLISH = "project.vimeo_publish"

# Screen capture (T3). A recording's start, its save (the finish job; the
# project it makes is a ``project.import`` row of its own) and its discard;
# a still taken, added to a deck as a slide, or deleted. The detail names
# the kind and the size - never a title's text beyond the capture's name.
RECORDING_START = "recording.start"
RECORDING_FINISH = "recording.finish"
RECORDING_DISCARD = "recording.discard"
CAPTURE_STILL = "capture.still"
CAPTURE_ADD_TO_DECK = "capture.add_to_deck"
CAPTURE_DELETE = "capture.delete"
# A still annotated in the editor (the detail: the shape count and whether it
# is cropped - never the text of a callout) and its annotations thrown away.
CAPTURE_ANNOTATE = "capture.annotate"
CAPTURE_REVERT = "capture.revert"
# A request to grab, freeze or read the HOST's screen from anywhere but this
# computer (``api.routers.capture.screen_user``), refused: on a team server it
# would be an attempt to see the server's desktop. The detail names the route
# and the client address.
CAPTURE_REFUSED = "capture.refused"

# Walkthroughs (W1): one made, saved whole (the detail: the step and chapter
# counts - never a step's text), given a step from a still, a step's picture
# replaced, copied, deleted.
WALKTHROUGH_CREATE = "walkthrough.create"
WALKTHROUGH_UPDATE = "walkthrough.update"
WALKTHROUGH_ADD_STEP = "walkthrough.add_step"
WALKTHROUGH_REPLACE_PICTURE = "walkthrough.replace_picture"
WALKTHROUGH_DUPLICATE = "walkthrough.duplicate"
WALKTHROUGH_DELETE = "walkthrough.delete"
# W2: a walkthrough made from a course workshop (the detail: the course and the
# slug with the step, chapter and picture counts - never a step's text), and a
# guided capture of its steps in the desktop app (start: the kind; done: how
# many were captured and skipped; the stills themselves are capture.still rows
# and each picture attached a walkthrough.replace_picture row).
WALKTHROUGH_IMPORT = "walkthrough.import"
WALKTHROUGH_GUIDED_CAPTURE = "walkthrough.guided_capture"
# W2c: a walkthrough's figures written into its course workshop's guide (the
# detail: "<course>/<slug>: N figures, M images", and ", player" when the
# interactive player was written beside the guide too). The plan and the two
# zips are reads and write no row.
WALKTHROUGH_EXPORT_COURSE = "walkthrough.export_course"
# W3: a walkthrough compiled into a narrated video - the project made from it and its generate job
# started (the job itself is a ``project.generate`` row, as any render's). The detail names the project
# and counts the steps, never a step's text.
WALKTHROUGH_MAKE_VIDEO = "walkthrough.make_video"
# The Vimeo link of a walkthrough's video written into its course workshop's guide (``services.course_video``):
# "<course>/<slug>: vimeo <id>", ", welcome tour" when course.json took it too. The plan is a read.
WALKTHROUGH_PLACE_VIDEO = "walkthrough.place_video"

# A course published through the Content Editor's own publish API (``services.content_editor``, the Workshop video
# canvas's last stage): "<course>: <message> -> <the editor's answer: committed abc1234 and pushed>". Media Studio
# runs no git on the courses itself; the editor is the one publisher. The config and the diff are reads.
COURSE_PUBLISH = "course.publish"

# Course videos (V3-V5). The narration writer's one job over a walkthrough or a course's walkthroughs:
# "<name>: 42 of 45 steps written (3 failed)" per walkthrough; a course run names each in turn. The PATCH of the
# narration writes ``walkthrough.update`` as a save does. The beats are a read.
WALKTHROUGH_NARRATE = "walkthrough.narrate"
# The course page's one queue over its workshops: "<course>: 33 placed, 1 failed, 1 skipped (publish)" - the phases'
# own rows per workshop (``walkthrough.make_video``, ``project.vimeo_publish``, ``walkthrough.place_video``) beside it.
COURSE_VIDEOS_RUN = "course.videos_run"

# The music library (``services.music``): studio-wide, so the row is what says
# who put a file there or took it away. The detail carries the name and the
# size, no more.
MUSIC_UPLOAD = "music.upload"
MUSIC_DELETE = "music.delete"

# The slide editor.
SLIDES_UPDATE = "slides.update"
SLIDES_BULK_UPDATE = "slides.bulk_update"
SLIDES_RENDER = "slides.render"
SLIDES_UNDO = "slides.undo"
SLIDES_RESET = "slides.reset"

# The AI assistant.
AI_NOTES = "ai.notes"
AI_ENHANCE = "ai.enhance"
AI_QA = "ai.qa"
AI_TONE = "ai.tone"
AI_TRANSLATE = "ai.translate"
AI_PACING = "ai.pacing"
AI_QA_DOC = "ai.qa_doc"
AI_QA_FIX = "ai.qa_fix"

# Jobs and the server itself.
JOB_CANCEL = "job.cancel"
SYSTEM_UPDATE = "system.update"
SYSTEM_RESTART = "system.restart"
AUDIT_PURGE = "audit.purge"

ACTIONS: tuple[str, ...] = (
    AUTH_LOGIN, AUTH_LOGIN_FAILED, AUTH_LOGOUT, AUTH_PASSWORD_CHANGE,
    USER_CREATE, USER_UPDATE, USER_RESET_PASSWORD,
    SETTINGS_UPDATE, SETTINGS_PASSWORD_POLICY,
    PROJECT_IMPORT, PROJECT_DELETE, PROJECT_TRANSCRIBE, PROJECT_TRANSCRIPT_EDIT,
    PROJECT_TRANSCRIPT_TIMING, PROJECT_GENERATE, PROJECT_REVOICE, PROJECT_EDIT, PROJECT_VIMEO_PUBLISH,
    MUSIC_UPLOAD, MUSIC_DELETE,
    SLIDES_UPDATE, SLIDES_BULK_UPDATE, SLIDES_RENDER, SLIDES_UNDO, SLIDES_RESET,
    AI_NOTES, AI_ENHANCE, AI_QA, AI_TONE, AI_TRANSLATE, AI_PACING, AI_QA_DOC, AI_QA_FIX,
    JOB_CANCEL, SYSTEM_UPDATE, SYSTEM_RESTART, AUDIT_PURGE,
    RECORDING_START, RECORDING_FINISH, RECORDING_DISCARD, CAPTURE_STILL, CAPTURE_ADD_TO_DECK, CAPTURE_DELETE,
    CAPTURE_REFUSED, CAPTURE_ANNOTATE, CAPTURE_REVERT,
    WALKTHROUGH_CREATE, WALKTHROUGH_UPDATE, WALKTHROUGH_ADD_STEP, WALKTHROUGH_REPLACE_PICTURE, WALKTHROUGH_DUPLICATE,
    WALKTHROUGH_DELETE, WALKTHROUGH_IMPORT, WALKTHROUGH_GUIDED_CAPTURE, WALKTHROUGH_EXPORT_COURSE, WALKTHROUGH_MAKE_VIDEO,
    WALKTHROUGH_PLACE_VIDEO, COURSE_PUBLISH, WALKTHROUGH_NARRATE, COURSE_VIDEOS_RUN,
)

# What the action was done to (the ``entity`` column).
ENTITIES: tuple[str, ...] = (
    "auth", "user", "settings", "project", "music", "job", "system", "audit", "recording", "capture", "walkthrough", "course",
)


def audit(action: str, *, user: dict | None = None, username: str | None = None,
          entity: str | None = None, entity_id: str | None = None,
          detail: str | None = None) -> None:
    """Record one audit row. **This function never raises.**

    ``user`` is the actor from ``Depends(current_user)`` - it supplies both the
    user id and the name stored on the row. ``username`` alone is for the one
    case with no session to take a user from: a failed login, where the name
    that was tried is the whole point of the row.

    *Deliberate divergence from OpenSight, which has no try/except here:* a
    failed audit write is logged and dropped, never propagated. In this product
    the audit log is an administrator's convenience, not a compliance control -
    a locked, full or missing database must not stop someone importing a
    project or signing in. If you ever need auditing to be a hard requirement,
    that is a product decision to take deliberately (and to say so in the
    docs); do not turn it into one by deleting this except clause.
    """
    # Resolving the actor is inside the try as well: "never raises" has to hold
    # for a malformed ``user`` too, or the contract is only half a contract.
    try:
        user_id = None
        if user is not None:
            user_id = user.get("id")
            username = username or store.display_name_of(user)
        store.record_audit(action, user_id=user_id, username=username or None,
                           entity=entity, entity_id=entity_id, detail=detail)
    except Exception as exc:  # noqa: BLE001 - see the docstring: never fail the caller
        log.warning("Audit write failed (%s): %s", action, exc)


def changed_keys(changes: dict) -> str:
    """The key names of a settings change, comma-separated, for ``detail``.

    Values never go in the log: the password policy lives in settings, and this
    is the helper that keeps that rule impossible to forget at a call site.
    """
    return ", ".join(sorted(str(k) for k in changes)) or "(nothing)"
