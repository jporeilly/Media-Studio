"""Beats (course videos, V1): the video's unit, and the snapshot grouped by it.

What these tests hold in place:

- **``beats_of``**, as a table: a run of picture-less steps gathers; a pictured step closes the run as one
  picture beat anchored on it; a step that starts a chapter closes the open run first; a step with a
  ``source.role`` (Overview, Closing) is a beat of its own; a run reaching ``MAX_BEAT_STEPS`` closes as a card;
  the end closes the open run as a card; all pictured, none pictured, empty.
- **The list card**: one step exactly today's card; several as numbered lines, drawn on the frame.
- **The snapshot**: ``make_snapshot`` keeps ``group`` beside ``notes`` and ``zoom``; ``plan_slides`` answers one
  entry per beat when it is on - the anchor's picture, the beat's narration joined by blank lines, the chapter
  from the FIRST step - and one per step otherwise, exactly as a snapshot WITHOUT the key does (an old project
  renders as it always did); ``source_info`` titles a grouped slide "Steps 4–6"; ``materialise`` composes one
  still per beat.
- **``step_narration``** (V2): the step's written ``narration`` when not blank, through ``spoken_text`` with the
  note NOT appended; else the instruction (the text) with the note as today.
"""

from __future__ import annotations

from PIL import Image, ImageChops

from services import beats as beats_module
from services import walkthrough_video, walkthroughs
from services.beats import MAX_BEAT_STEPS, Beat, beat_narration, beat_title, beats_of, card_lines, role_of


def _step(image: str | None = None, *, chapter: str = "", role: str | None = None, text: str = "", instruction: str = "",
          note: str = "", narration: str = "", sid: str | None = None) -> dict:
    step = {"id": sid or f"s{abs(hash((image, chapter, role, text, instruction))) % 10**6:06d}", "image": image,
            "width": 100 if image else 0, "height": 60 if image else 0, "hotspot": None, "kind": "tooltip",
            "text": text, "instruction": instruction, "placement": "auto", "chapter": chapter, "note": note,
            "narration": narration, "source": {}, "click": "left", "marker": "box"}
    if role:
        step["source"] = {"role": role}
    return step


def _shape(found: list[Beat]) -> list[tuple]:
    return [(b.indexes, b.anchor, b.kind, b.chapter) for b in found]


# -- beats_of ------------------------------------------------------------------------------------------------

def test_a_run_of_picture_less_steps_gathers_into_the_pictured_step_that_follows():
    steps = [_step(), _step(), _step("c.png"), _step("d.png"), _step()]
    assert _shape(beats_of(steps)) == [
        ((0, 1, 2), 2, "picture", ""),
        ((3,), 3, "picture", ""),
        ((4,), None, "card", ""),
    ]


def test_a_step_that_starts_a_chapter_closes_the_open_run_first_and_the_beat_carries_the_chapter():
    steps = [_step(), _step(), _step(chapter="Load"), _step("p.png"), _step(chapter="Check"), _step()]
    assert _shape(beats_of(steps)) == [
        ((0, 1), None, "card", ""),
        ((2, 3), 3, "picture", "Load"),
        ((4, 5), None, "card", "Check"),
    ]


def test_overview_and_closing_are_beats_of_their_own_closing_the_run_before_them():
    steps = [_step(role="overview", text="What this is for"), _step(), _step(), _step(role="closing"), _step("z.png")]
    assert _shape(beats_of(steps)) == [
        ((0,), None, "card", ""),
        ((1, 2), None, "card", ""),
        ((3,), None, "card", ""),
        ((4,), 4, "picture", ""),
    ]
    # A pictured role step is a picture beat of its own, still never gathering what came before it.
    pictured = [_step(), _step("o.png", role="overview", chapter="Intro")]
    assert _shape(beats_of(pictured)) == [((0,), None, "card", ""), ((1,), 1, "picture", "Intro")]


def test_a_leading_and_a_trailing_run_are_cards():
    steps = [_step(), _step("a.png"), _step(), _step()]
    assert _shape(beats_of(steps)) == [((0, 1), 1, "picture", ""), ((2, 3), None, "card", "")]


def test_a_run_reaching_the_cap_closes_as_a_card_there():
    assert MAX_BEAT_STEPS == 6
    steps = [_step() for _ in range(MAX_BEAT_STEPS + 2)] + [_step("end.png")]
    assert _shape(beats_of(steps)) == [
        (tuple(range(MAX_BEAT_STEPS)), None, "card", ""),
        ((6, 7, 8), 8, "picture", ""),
    ]
    # Exactly the cap and then a picture: the picture stands alone.
    exact = [_step() for _ in range(MAX_BEAT_STEPS)] + [_step("p.png")]
    assert _shape(beats_of(exact)) == [(tuple(range(MAX_BEAT_STEPS)), None, "card", ""), ((6,), 6, "picture", "")]


def test_all_pictured_is_one_beat_per_step_and_none_pictured_is_cards_in_sixes():
    pictured = [_step(f"{i}.png") for i in range(4)]
    assert _shape(beats_of(pictured)) == [((i,), i, "picture", "") for i in range(4)]
    plain = [_step() for _ in range(14)]
    assert _shape(beats_of(plain)) == [
        (tuple(range(0, 6)), None, "card", ""), (tuple(range(6, 12)), None, "card", ""), ((12, 13), None, "card", ""),
    ]
    assert beats_of([]) == []


def test_role_of_reads_the_source_defensively():
    assert role_of({"source": {"role": "overview"}}) == "overview"
    assert role_of({"source": {"role": None}}) == "" and role_of({"source": None}) == "" and role_of({}) == ""
    assert role_of({"source": "odd"}) == ""


def test_the_lead_of_a_beat_is_the_anchor_else_the_first_step():
    assert Beat((2, 3, 4), 4, "picture", "").lead == 4
    assert Beat((2, 3), None, "card", "").lead == 2 and Beat((2, 3), None, "card", "").first == 2


# -- the list card -------------------------------------------------------------------------------------------

def test_card_lines_keep_one_step_as_today_and_number_several():
    steps = [_step(text="Open the file"), _step(text="Press **Run**", instruction="Press Run"), _step(instruction="Watch the *grid*")]
    assert card_lines(steps, [0]) == walkthrough_video.card_text(steps[0], 1) == "Open the file"
    assert card_lines(steps, [1, 2]) == "2. Press **Run**\n3. Watch the grid"
    assert card_lines([_step()], [0]) == "Step 1"


def test_the_list_card_is_drawn_on_the_frame_and_differs_from_the_one_step_card():
    lines = "1. Open the file\n2. Press Run\n3. Watch the grid"
    listed = walkthrough_video.text_card(lines, "Start", "Tour")
    single = walkthrough_video.text_card("Open the file", "Start", "Tour")
    assert listed.size == single.size == walkthrough_video.VIDEO_FRAME
    assert ImageChops.difference(listed.convert("RGB"), single.convert("RGB")).getbbox() is not None
    assert listed.getpixel((5, 5)) == walkthrough_video.STAGE_COLOUR


def test_beat_title_names_one_step_or_the_run():
    assert beat_title((3,)) == "Step 4"
    assert beat_title((3, 4, 5)) == "Steps 4\u20136"


# -- the narration of a beat and of a step (V2) --------------------------------------------------------------

def test_step_narration_prefers_the_written_narration_and_does_not_append_the_note_to_it():
    step = _step(text="Click *Run*", instruction="Press **Run** now", note="Because the grid is empty")
    assert walkthroughs.step_narration(step, notes=False) == "Press Run now"
    assert walkthroughs.step_narration(step, notes=True) == "Press Run now\n\nBecause the grid is empty"
    step["narration"] = "You press Run, **because** the grid is empty."
    assert walkthroughs.step_narration(step, notes=True) == "You press Run, because the grid is empty."
    assert walkthroughs.step_narration(step, notes=False) == "You press Run, because the grid is empty."
    step["narration"] = "   "
    assert walkthroughs.step_narration(step, notes=False) == "Press Run now"
    # The transcript's rule is untouched: the instruction, never the narration.
    step["narration"] = "Spoken words"
    assert walkthroughs.narration_of(step) == "Press **Run** now"


def test_beat_narration_joins_the_steps_by_a_blank_line_and_is_empty_when_all_are_silent():
    steps = [_step(instruction="Open it"), _step(), _step("p.png", instruction="Press Run", note="It runs")]
    beat = beats_of(steps)[0]
    assert beat.indexes == (0, 1, 2)
    assert beat_narration(steps, beat, notes=False) == "Open it\n\nPress Run"
    assert beat_narration(steps, beat, notes=True) == "Open it\n\nPress Run\n\nIt runs"
    assert beat_narration([_step(), _step()], Beat((0, 1), None, "card", ""), notes=True) == ""


# -- the snapshot --------------------------------------------------------------------------------------------

def _record(steps: list[dict]) -> dict:
    return {"id": "a" * 12, "name": "Tour", "revision": 3, "steps": steps}


def test_make_snapshot_keeps_group_beside_notes_and_zoom():
    snap = walkthrough_video.make_snapshot(_record([]), name="Tour video", notes=True, zoom=False, group=True)
    assert (snap["notes"], snap["zoom"], snap["group"]) == (True, False, True)
    assert walkthrough_video.make_snapshot(_record([]), name="T", notes=False, zoom=True, group=False)["group"] is False


def test_plan_slides_groups_by_beat_when_the_snapshot_says_so_and_per_step_otherwise():
    steps = [
        _step(instruction="Open the file", sid="s1"),
        _step(instruction="Pick the folder", sid="s2"),
        _step("c.png", instruction="Press Run", sid="s3"),
        _step(chapter="Check", instruction="Look at the grid", sid="s4"),
        _step(instruction="Count the rows", sid="s5"),
    ]
    steps[2]["hotspot"] = {"x": 1, "y": 2, "width": 30, "height": 20}
    grouped = walkthrough_video.plan_slides(walkthrough_video.make_snapshot(_record(steps), name="T", notes=False, zoom=True, group=True))
    assert [(p["index"], p["indexes"], p["ids"], p["kind"], p["image"]) for p in grouped] == [
        (0, [0, 1, 2], ["s1", "s2", "s3"], "picture", "c.png"),
        (1, [3, 4], ["s4", "s5"], "card", None),
    ]
    assert grouped[0]["hotspot"] == {"x": 1, "y": 2, "width": 30, "height": 20} and (grouped[0]["width"], grouped[0]["height"]) == (100, 60)
    assert grouped[0]["narration"] == "Open the file\n\nPick the folder\n\nPress Run"
    assert grouped[1]["narration"] == "Look at the grid\n\nCount the rows"
    # The chapter from the FIRST step: the walkthrough's name on the first slide, the step's own after.
    assert [(p["chapter"], p["chapter_at"]) for p in grouped] == [("Tour", "Tour"), ("Check", "Check")]
    assert grouped[1]["card"] == "4. Look at the grid\n5. Count the rows" and grouped[1]["hotspot"] is None
    assert grouped[0]["number"] == 3 and grouped[1]["number"] == 4

    per_step = walkthrough_video.plan_slides(walkthrough_video.make_snapshot(_record(steps), name="T", notes=False, zoom=True, group=False))
    assert [(p["index"], p["id"], p["image"], p["narration"]) for p in per_step] == [
        (0, "s1", None, "Open the file"), (1, "s2", None, "Pick the folder"), (2, "s3", "c.png", "Press Run"),
        (3, "s4", None, "Look at the grid"), (4, "s5", None, "Count the rows"),
    ]
    assert [p["chapter"] for p in per_step] == ["Tour", None, None, "Check", None]
    assert all(p["indexes"] == [p["index"]] and p["ids"] == [p["id"]] for p in per_step)


def test_a_snapshot_without_the_group_key_plans_one_slide_per_step_as_it_always_did():
    steps = [_step(instruction="One"), _step(instruction="Two"), _step("p.png", instruction="Three")]
    old = walkthrough_video.make_snapshot(_record(steps), name="T", notes=False, zoom=True, group=True)
    del old["group"]
    plan = walkthrough_video.plan_slides(old)
    assert [p["narration"] for p in plan] == ["One", "Two", "Three"]
    assert [p["image"] for p in plan] == [None, None, "p.png"]


def test_source_info_titles_a_grouped_slide_by_its_steps():
    steps = [_step(instruction="One"), _step(instruction="Two"), _step("p.png", instruction="Three", text="Press Run"), _step(instruction="Four")]
    grouped = walkthrough_video.source_info(walkthrough_video.make_snapshot(_record(steps), name="T", notes=False, zoom=True, group=True))
    assert [(i.index, i.title, i.speaker_notes, i.body_text) for i in grouped] == [
        (0, "Steps 1\u20133", "One\n\nTwo\n\nThree", "Press Run"),
        (1, "Step 4", "Four", None),
    ]
    single = walkthrough_video.source_info(walkthrough_video.make_snapshot(_record(steps), name="T", notes=False, zoom=True, group=False))
    assert [i.title for i in single] == ["Step 1", "Step 2", "Step 3", "Step 4"]


def test_compose_slide_draws_the_anchor_for_a_picture_beat_and_the_list_for_a_card(tmp_path):
    Image.new("RGB", (100, 60), (200, 0, 0)).save(tmp_path / "c.png")
    steps = [_step(instruction="One"), _step("c.png", instruction="Two", text="Press Run"), _step(instruction="Three"), _step(instruction="Four")]
    steps[1]["hotspot"] = {"x": 10, "y": 10, "width": 20, "height": 20}
    plan = walkthrough_video.plan_slides(walkthrough_video.make_snapshot(_record(steps), name="Tour", notes=False, zoom=True, group=True))
    still, focus = walkthrough_video.compose_slide(tmp_path, plan[0], "Tour", zoom=True)
    assert still.size == walkthrough_video.VIDEO_FRAME and focus is not None
    assert still.getpixel((960, 540)) != walkthrough_video.STAGE_COLOUR  # the red picture, centred
    card, none = walkthrough_video.compose_slide(tmp_path, plan[1], "Tour", zoom=True)
    assert none is None and card.size == walkthrough_video.VIDEO_FRAME
    expected = walkthrough_video.text_card("3. Three\n4. Four", "Tour", "Tour")  # the chapter it is in: the name, as slide 1 started it
    assert ImageChops.difference(card.convert("RGB"), expected.convert("RGB")).getbbox() is None
    # A picture beat whose picture is gone shows the list too, not the anchor's lone card.
    (tmp_path / "c.png").unlink()
    gone, _ = walkthrough_video.compose_slide(tmp_path, plan[0], "Tour", zoom=True)
    listed = walkthrough_video.text_card("1. One\n2. Press Run", "Tour", "Tour")
    assert ImageChops.difference(gone.convert("RGB"), listed.convert("RGB")).getbbox() is None


def test_the_module_exposes_single_beats_for_the_ungrouped_plan():
    steps = [_step(), _step("p.png")]
    assert _shape(beats_module.single_beats(steps)) == [((0,), None, "card", ""), ((1,), 1, "picture", "")]
