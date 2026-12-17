"""Beats: the unit of a walkthrough video (course videos, V1).

A **beat** is a run of steps the video shows as ONE slide. The rule, in order
(``beats_of``): a run of picture-less steps gathers; a pictured step closes the
run as one PICTURE beat anchored on it (the run plus itself - the learner reads
the steps that lead up to the picture while looking at it); a step that starts
a chapter closes the open run first, so a beat never straddles a chapter; a step
with a ``source.role`` (the guide's Overview, its Closing) is a beat of its own,
closing the open run before it; a run that reaches ``MAX_BEAT_STEPS`` closes as
a CARD beat there, so a long picture-less chapter is several cards and never one
wall of text; the end closes the open run as a card beat.

A picture beat's still is the anchor's (``services.walkthrough_video.compose_still``:
the ring, the focus); a card beat's still is the text card grown into a numbered
list of its steps (``card_lines``). A beat's narration is each of its steps'
``step_narration`` joined by a blank line (``beat_narration``: the TTS pauses
there), "" when every step is silent. Pure: no file is read here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from services import walkthroughs

#: Steps a card beat holds at most: a picture-less run closes as a card when it reaches this many.
MAX_BEAT_STEPS = 6
PICTURE = "picture"
CARD = "card"


@dataclass(frozen=True)
class Beat:
    """``indexes``: the steps the beat holds, in order (indexes into the walkthrough's steps); ``anchor``:
    the index whose picture the beat shows, None for a card beat; ``kind``: ``picture`` or ``card``;
    ``chapter``: the chapter the beat's FIRST step starts, or ""."""

    indexes: tuple[int, ...]
    anchor: Optional[int]
    kind: str
    chapter: str

    @property
    def first(self) -> int:
        return self.indexes[0]

    @property
    def lead(self) -> int:
        """The step the page names the beat by: the anchor, else the first step."""
        return self.anchor if self.anchor is not None else self.indexes[0]


def role_of(step: dict) -> str:
    """The step's ``source.role`` (``overview``, ``closing``) or "" - read defensively: a record from
    before the roles has none, and a step from stills has no source at all."""
    source = step.get("source") if isinstance(step, dict) else None
    role = source.get("role") if isinstance(source, dict) else None
    return (role or "").strip() if isinstance(role, str) else ""


def _chapter(step: dict) -> str:
    return (step.get("chapter") or "").strip()


def beats_of(steps: list[dict]) -> list[Beat]:
    """The beats of ``steps`` (see the module docstring for the rule); [] for no steps."""
    out: list[Beat] = []
    run: list[int] = []

    def close_run() -> None:
        if run:
            out.append(Beat(tuple(run), None, CARD, _chapter(steps[run[0]])))
            run.clear()

    for index, step in enumerate(steps):
        starts = _chapter(step)
        pictured = walkthroughs.has_picture(step)
        if starts or role_of(step):
            close_run()
        if role_of(step):
            out.append(Beat((index,), index if pictured else None, PICTURE if pictured else CARD, starts))
            continue
        if pictured:
            indexes = tuple(run) + (index,)
            run.clear()
            out.append(Beat(indexes, index, PICTURE, _chapter(steps[indexes[0]])))
            continue
        run.append(index)
        if len(run) >= MAX_BEAT_STEPS:
            close_run()
    close_run()
    return out


def single_beats(steps: list[dict]) -> list[Beat]:
    """One beat per step - the ungrouped video, exactly as it was before beats: a pictured step a picture
    beat anchored on itself, a picture-less one a card."""
    return [
        Beat((index,), index if walkthroughs.has_picture(step) else None,
             PICTURE if walkthroughs.has_picture(step) else CARD, _chapter(step))
        for index, step in enumerate(steps)
    ]


def beat_narration(steps: list[dict], beat: Beat, *, notes: bool) -> str:
    """What the video SAYS over the beat: each step's ``step_narration`` (the written narration, else the
    instruction, else the text; the note with ``notes``) joined by a blank line - the TTS pauses there -
    the silent steps left out; "" when every step is silent."""
    parts = [walkthroughs.step_narration(steps[i], notes=notes) for i in beat.indexes]
    return "\n\n".join(p for p in parts if p)


def card_lines(steps: list[dict], indexes: Iterable[int]) -> str:
    """What a card beat's still says: ONE step exactly as today's card (``walkthrough_video.card_text``:
    its text, else its spoken words, else "Step N"); several as numbered lines, "N. text" with the step's
    number in the walkthrough, so the viewer sees which steps the voice is reading."""
    from services.walkthrough_video import card_text  # lazy: that module imports this one

    indexes = list(indexes)
    if len(indexes) == 1:
        return card_text(steps[indexes[0]], indexes[0] + 1)
    return "\n".join(f"{i + 1}. {card_text(steps[i], i + 1)}" for i in indexes)


def beat_title(beat_indexes: tuple[int, ...] | list[int]) -> str:
    """"Step 4" for one step, "Steps 4–6" for a run (the numbers in the walkthrough) - the slide editor's title."""
    first, last = beat_indexes[0] + 1, beat_indexes[-1] + 1
    return f"Step {first}" if first == last else f"Steps {first}–{last}"
