/**
 * Course videos (V5, V6), the pure half (lib/courseVideos.ts): the routes, a row's two status lines, the summary
 * line, the run's confirm line, the toolbar's rules, the review panel's helpers.
 */
import { describe, expect, it } from "vitest";
import {
  COURSE_VIDEOS_JOB_KIND, COURSE_VIDEOS_TILE, type CourseVideosRow, EMPTY_NARRATION_HINT, IMPORT_FIRST, NARRATE_JOB_KIND, NO_TOKEN_RUN_LINE, beatTitle, beatsUrl,
  confirmLine, courseVideosImportUrl, courseVideosNarrateUrl, courseVideosPublishMessage, courseVideosRunUrl, courseVideosUrl, defaultTicked, jobVerb,
  missingCount, narrationChanges, narrationLine, narrationUrl, narrateUrl, rowsOf, runBody, shortDay, summaryLine, tickedInOrder, toolbarState, videoLine,
} from "./courseVideos";

const row = (over: Partial<CourseVideosRow> = {}): CourseVideosRow => ({
  slug: "01-first", title: "First", walkthrough_id: "w1", steps: 45, pictured: 12, beats: 13, narrated: 0, reviewed_at: null, video: null, failure: null, guide_error: null, ...over,
});
const video = (over: Partial<NonNullable<CourseVideosRow["video"]>> = {}): NonNullable<CourseVideosRow["video"]> => ({
  id: "p1", name: "First", created_at: "2026-12-17T09:00:00Z", rendered_at: "2026-12-17T10:02:00Z", has_video: true, vimeo: null, placed: false, guide: null, ...over,
});

describe("the routes and the words", () => {
  it("names the routes, the kinds, the tile and the publish message", () => {
    expect(courseVideosUrl("pdi-2hr-lab")).toBe("/api/courses/pdi-2hr-lab/videos");
    expect(courseVideosImportUrl("a b")).toBe("/api/courses/a%20b/videos/import");
    expect(courseVideosNarrateUrl("c")).toBe("/api/courses/c/videos/narrate");
    expect(courseVideosRunUrl("c")).toBe("/api/courses/c/videos/run");
    expect(beatsUrl("w1")).toBe("/api/walkthroughs/w1/beats");
    expect(narrateUrl("w1")).toBe("/api/walkthroughs/w1/narrate");
    expect(narrationUrl("w1")).toBe("/api/walkthroughs/w1/narration");
    expect(NARRATE_JOB_KIND).toBe("narrate");
    expect(COURSE_VIDEOS_JOB_KIND).toBe("course_videos");
    expect(COURSE_VIDEOS_TILE).toEqual({ title: "Course videos", description: "Every workshop of a course: import, write the narration, review, render, publish, place." });
    expect(courseVideosPublishMessage("PDI in 2 Hours")).toBe("Course videos: PDI in 2 Hours");
    expect(jobVerb("narrate")).toBe("Writing narration…");
    expect(jobVerb("course_videos")).toBe("Running the course…");
    expect(jobVerb(undefined)).toBe("Working…");
    expect(EMPTY_NARRATION_HINT).toBe("Empty: the guide's words are read as they are.");
  });
});

describe("a row's two lines", () => {
  it("says the narration as far as it got", () => {
    expect(narrationLine(row({ walkthrough_id: null }))).toBe("none");
    expect(narrationLine(row())).toBe("none");
    expect(narrationLine(row({ narrated: 12 }))).toBe("12 of 45");
    expect(narrationLine(row({ narrated: 45 }))).toBe("written");
    expect(narrationLine(row({ narrated: 45, reviewed_at: "2026-12-17T10:02:00Z" }))).toBe("reviewed 17 Dec");
    expect(narrationLine(row({ narrated: 3, reviewed_at: "2026-12-17T10:02:00Z" }))).toBe("reviewed 17 Dec");
    expect(shortDay("2026-01-05T00:00:00Z")).toBe("5 Jan");
    expect(shortDay(null)).toBe("");
  });

  it("says the video as far as it got, a failure first", () => {
    expect(videoLine(row())).toBe("none");
    expect(videoLine(row({ video: video({ has_video: false }) }))).toBe("none");
    expect(videoLine(row({ video: video() }))).toBe("rendered 17 Dec");
    expect(videoLine(row({ video: video({ rendered_at: null, created_at: null }) }))).toBe("rendered");
    expect(videoLine(row({ video: video({ vimeo: { id: "1", link: "https://vimeo.com/1/h", privacy: "unlisted", published_at: null, previous: [] } }) }))).toBe("on Vimeo");
    expect(videoLine(row({ video: video({ vimeo: { id: "1", link: "https://vimeo.com/1/h", privacy: "unlisted", published_at: null, previous: [] }, placed: true }) }))).toBe("placed");
    expect(videoLine(row({ video: video(), failure: "Rendering the video failed: ffmpeg was not found" }))).toBe("failed: Rendering the video failed: ffmpeg was not found");
  });
});

describe("the summary, the confirm line and the ticks", () => {
  const rows = [
    row({ slug: "a", steps: 1000, pictured: 400, narrated: 1000, video: video({ vimeo: { id: "1", link: "l", privacy: "unlisted", published_at: null, previous: [] }, placed: true }) }),
    row({ slug: "b", steps: 700, pictured: 60, narrated: 3 }),
    row({ slug: "c", steps: 46, pictured: 7, walkthrough_id: null }),
  ];

  it("counts the course in one line, with the thousands separated", () => {
    expect(summaryLine(rows)).toBe("3 workshops · 1,746 steps · 467 with a figure · narration written for 2 · 1 video placed");
    expect(summaryLine([])).toBe("0 workshops · 0 steps · 0 with a figure · narration written for 0 · 0 videos placed");
    expect(summaryLine([rows[1]])).toBe("1 workshop · 700 steps · 60 with a figure · narration written for 1 · 0 videos placed");
  });

  it("says before a run how many are read from the guide", () => {
    expect(confirmLine(rows.slice(0, 2))).toBe("2 workshops: 2 have narration, 0 will be read from the guide");
    expect(confirmLine([rows[0], rows[2]])).toBe("2 workshops: 1 has narration, 1 will be read from the guide");
  });

  it("ticks the workshops with a walkthrough, keeps the course's order and counts the missing ones", () => {
    expect([...defaultTicked(rows)]).toEqual(["a", "b"]);
    expect(missingCount(rows)).toBe(1);
    expect(tickedInOrder(rows, new Set(["c", "a"]))).toEqual(["a", "c"]);
    expect(rowsOf({ sections: [{ title: "One", workshops: [rows[0]] }, { title: "Two", workshops: [rows[1], rows[2]] }] }).map((r) => r.slug)).toEqual(["a", "b", "c"]);
    expect(rowsOf(null)).toEqual([]);
  });

  it("builds the run's body with Make a video's defaults", () => {
    expect(runBody(["a", "b"], "publish")).toEqual({ workshops: ["a", "b"], mode: "publish", again: false, notes: false, zoom: true, group: true });
    expect(runBody(["a"], "render", { again: true, notes: true, zoom: false, group: false, privacy: "private" })).toEqual({ workshops: ["a"], mode: "render", again: true, notes: true, zoom: false, group: false, privacy: "private" });
  });

  it("greys the toolbar by the rules", () => {
    const all = new Set(["a", "b", "c"]);
    expect(toolbarState(rows, all, { tokenSet: true, busy: false })).toEqual({ importAll: true, narrate: true, renderAll: true, publishAll: true, placeAgain: true, why: null });
    expect(toolbarState(rows, all, { tokenSet: false, busy: false })).toEqual({ importAll: true, narrate: true, renderAll: true, publishAll: false, placeAgain: true, why: NO_TOKEN_RUN_LINE });
    expect(toolbarState(rows, all, { tokenSet: true, busy: true })).toEqual({ importAll: false, narrate: false, renderAll: false, publishAll: false, placeAgain: false, why: "A job is running: wait for it, or cancel it." });
    expect(toolbarState(rows, new Set(["c"]), { tokenSet: true, busy: false })).toEqual({ importAll: true, narrate: false, renderAll: false, publishAll: false, placeAgain: false, why: IMPORT_FIRST });
    expect(toolbarState(rows, new Set(["b"]), { tokenSet: true, busy: false }).placeAgain).toBe(false);
    expect(toolbarState([rows[0], rows[1]], all, { tokenSet: true, busy: false }).importAll).toBe(false);
  });
});

describe("the review panel", () => {
  it("titles a beat and sends only the changed boxes", () => {
    const beats = [
      { kind: "picture" as const, chapter: "1. Open it", anchor: "s1", lead: "s1", steps: [{ id: "s1", number: 1, text: "Open", instruction: "Open it", note: "", narration: "You open it." }] },
      { kind: "card" as const, chapter: "", anchor: null, lead: "s2", steps: [
        { id: "s2", number: 2, text: "A", instruction: "A", note: "", narration: "" }, { id: "s3", number: 3, text: "B", instruction: "B", note: "", narration: "Old." }, { id: "s4", number: 4, text: "C", instruction: "C", note: "", narration: "" },
      ] },
    ];
    expect(beatTitle(beats[0])).toBe("Step 1");
    expect(beatTitle(beats[1])).toBe("Steps 2–4");
    expect(beatTitle({ steps: [] })).toBe("");
    expect(narrationChanges(beats, { s1: "You open it.", s2: "You press A.", s3: "", s9: "stray" })).toEqual([{ id: "s2", narration: "You press A." }, { id: "s3", narration: "" }]);
    expect(narrationChanges(beats, {})).toEqual([]);
  });
});
