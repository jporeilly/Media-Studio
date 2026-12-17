/**
 * Course videos (V5, V6): the PURE half of `pages/CourseVideos.tsx` - every workshop of a course on one page: import,
 * write the narration, review it, render, publish, place. What `GET /api/courses/{course}/videos` answers
 * (`api/routers/course_videos.py`), the routes, the two status lines of a row, the summary line, the run's confirm
 * line, the toolbar's rules, and the beats a review panel shows (`GET /api/walkthroughs/{wid}/beats`,
 * `api/routers/narrate.py`). The page is the wiring. Unit-tested in courseVideos.test.ts.
 */
import { parseDate } from "./format";
import type { VideoToCourseProject } from "./videoToCourse";

/** The job kinds the page follows (services/narrate.py JOB_KIND, services/course_videos.py JOB_KIND). */
export const NARRATE_JOB_KIND = "narrate";
export const COURSE_VIDEOS_JOB_KIND = "course_videos";

export type RunMode = "render" | "publish" | "place";
export type NarrateScope = "missing" | "all";

/** One workshop's row, as the server shapes it (`services/course_videos.py course_rows`). */
export interface CourseVideosRow {
  slug: string;
  title: string;
  /** The walkthrough imported from the workshop (the most recent), or null: then the counts are the guide's own. */
  walkthrough_id: string | null;
  steps: number;
  pictured: number;
  beats: number;
  /** How many steps carry a written narration. */
  narrated: number;
  reviewed_at: string | null;
  video: VideoToCourseProject | null;
  /** The last failure recorded for the workshop: its project's last job, or the last course run's row. */
  failure: string | null;
  /** Why the guide could not be read, for a workshop without a walkthrough. */
  guide_error: string | null;
}

export interface CourseVideosSection { title: string; workshops: CourseVideosRow[] }

/** `GET /api/courses/{course}/videos`. */
export interface CourseVideosPayload {
  course: { id: string; title: string; version: string | null };
  sections: CourseVideosSection[];
  /** The active narrate / course_videos job ids, if any: a reloaded page follows them. */
  jobs: { narrate: string | null; course_videos: string | null };
  token_set: boolean;
  allowed: boolean;
  privacy: string;
}

export interface BeatStepView { id: string; number: number; text: string; instruction: string; note: string; narration: string }
export interface BeatView { kind: "picture" | "card"; chapter: string; anchor: string | null; lead: string; steps: BeatStepView[] }
/** `GET /api/walkthroughs/{wid}/beats`. */
export interface BeatsPayload { id: string; name: string; revision: number; reviewed_at: string | null; beats: BeatView[] }

export interface RunBody { workshops: string[]; mode: RunMode; again: boolean; notes: boolean; zoom: boolean; group: boolean; privacy?: string }

// ---- the routes ----------------------------------------------------------------------------------------------

export const courseVideosUrl = (course: string) => `/api/courses/${encodeURIComponent(course)}/videos`;
export const courseVideosImportUrl = (course: string) => `${courseVideosUrl(course)}/import`;
export const courseVideosNarrateUrl = (course: string) => `${courseVideosUrl(course)}/narrate`;
export const courseVideosRunUrl = (course: string) => `${courseVideosUrl(course)}/run`;
export const courseVideosQueryKey = (course: string) => ["courses", course, "videos"] as const;
export const beatsUrl = (wid: string) => `/api/walkthroughs/${wid}/beats`;
export const beatsQueryKey = (wid: string) => ["walkthroughs", wid, "beats"] as const;
export const narrateUrl = (wid: string) => `/api/walkthroughs/${wid}/narrate`;
export const narrationUrl = (wid: string) => `/api/walkthroughs/${wid}/narration`;

export const COURSE_VIDEOS_TILE = {
  title: "Course videos",
  description: "Every workshop of a course: import, write the narration, review, render, publish, place.",
};

/** The Publish the course commit message from this page. */
export function courseVideosPublishMessage(courseTitle: string): string {
  return `Course videos: ${courseTitle}`.trim();
}

// ---- the rows -------------------------------------------------------------------------------------------------

export function rowsOf(payload: Pick<CourseVideosPayload, "sections"> | null | undefined): CourseVideosRow[] {
  return payload?.sections.flatMap((s) => s.workshops) ?? [];
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "17 Dec" - the day and the month, as the two status lines say when. */
export function shortDay(value: string | null | undefined): string {
  const d = parseDate(value);
  return d ? `${d.getDate()} ${MONTHS[d.getMonth()]}` : "";
}

/**
 * The Narration column: "none" with nothing written, "12 of 45" while some steps have a line, "written" once every
 * step has one, "reviewed 17 Dec" once the author marked it (the review stands whatever the counts say).
 */
export function narrationLine(row: Pick<CourseVideosRow, "walkthrough_id" | "steps" | "narrated" | "reviewed_at">): string {
  if (!row.walkthrough_id) return "none";
  if (row.reviewed_at) return `reviewed ${shortDay(row.reviewed_at)}`.trim();
  if (row.narrated <= 0) return "none";
  if (row.narrated >= row.steps) return "written";
  return `${row.narrated} of ${row.steps}`;
}

/**
 * The Video column, as far as it got: "none", "rendered 17 Dec", "on Vimeo", "placed" - and "failed: …" when the
 * last thing that happened to it was a failure.
 */
export function videoLine(row: Pick<CourseVideosRow, "video" | "failure">): string {
  if (row.failure) return `failed: ${row.failure}`;
  const p = row.video;
  if (!p || !p.has_video) return "none";
  if (p.placed) return "placed";
  if (p.vimeo) return "on Vimeo";
  const when = shortDay(p.rendered_at ?? p.created_at);
  return when ? `rendered ${when}` : "rendered";
}

const n = (x: number) => x.toLocaleString("en-GB");
const plural = (count: number, one: string, many = `${one}s`) => `${n(count)} ${count === 1 ? one : many}`;

/** "35 workshops · 1,746 steps · 467 with a figure · narration written for 12 · 3 videos placed". */
export function summaryLine(rows: CourseVideosRow[]): string {
  const steps = rows.reduce((a, r) => a + r.steps, 0);
  const pictured = rows.reduce((a, r) => a + r.pictured, 0);
  const narrated = rows.filter((r) => r.walkthrough_id && r.narrated > 0).length;
  const placed = rows.filter((r) => r.video?.placed).length;
  return [plural(rows.length, "workshop"), plural(steps, "step"), `${n(pictured)} with a figure`, `narration written for ${n(narrated)}`, `${plural(placed, "video")} placed`].join(" · ");
}

/** The confirm line before a run: "35 workshops: 12 have narration, 23 will be read from the guide". */
export function confirmLine(rows: CourseVideosRow[]): string {
  const withNarration = rows.filter((r) => r.narrated > 0).length;
  const fromGuide = rows.length - withNarration;
  return `${plural(rows.length, "workshop")}: ${n(withNarration)} ${withNarration === 1 ? "has" : "have"} narration, ${n(fromGuide)} will be read from the guide`;
}

/** The workshops without a walkthrough: Import all's count (the button is greyed at 0). */
export function missingCount(rows: CourseVideosRow[]): number {
  return rows.filter((r) => !r.walkthrough_id).length;
}

/** The rows ticked at first: every workshop with a walkthrough. */
export function defaultTicked(rows: CourseVideosRow[]): Set<string> {
  return new Set(rows.filter((r) => r.walkthrough_id).map((r) => r.slug));
}

/** The ticked slugs in the course's order (the body's order is the course's whatever the author clicked). */
export function tickedInOrder(rows: CourseVideosRow[], ticked: Set<string>): string[] {
  return rows.filter((r) => ticked.has(r.slug)).map((r) => r.slug);
}

/** The body of `POST …/videos/run`. */
export function runBody(slugs: string[], mode: RunMode, options: { again?: boolean; notes?: boolean; zoom?: boolean; group?: boolean; privacy?: string } = {}): RunBody {
  const body: RunBody = { workshops: slugs, mode, again: options.again ?? false, notes: options.notes ?? false, zoom: options.zoom ?? true, group: options.group ?? true };
  if (options.privacy) body.privacy = options.privacy;
  return body;
}

export const IMPORT_FIRST = "Import all first: a workshop needs a walkthrough before its narration or its video.";
export const NO_TOKEN_RUN_LINE = "No Vimeo token: set one in Settings › Studio first. Render all needs none.";
export const EXPORT_OFF_LINE = "Allow export into the Courses folder is off: the videos go to Vimeo but the links are not placed in the guides.";

/** The toolbar's rules: what may be pressed, and why not. */
export interface ToolbarState { importAll: boolean; narrate: boolean; renderAll: boolean; publishAll: boolean; placeAgain: boolean; why: string | null }

export function toolbarState(rows: CourseVideosRow[], ticked: Set<string>, facts: { tokenSet: boolean; busy: boolean }): ToolbarState {
  const chosen = rows.filter((r) => ticked.has(r.slug) && r.walkthrough_id);
  const any = chosen.length > 0;
  const onVimeo = chosen.some((r) => r.video?.vimeo);
  const why = facts.busy ? "A job is running: wait for it, or cancel it." : !any ? IMPORT_FIRST : !facts.tokenSet ? NO_TOKEN_RUN_LINE : null;
  return {
    importAll: !facts.busy && missingCount(rows) > 0,
    narrate: !facts.busy && any,
    renderAll: !facts.busy && any,
    publishAll: !facts.busy && any && facts.tokenSet,
    placeAgain: !facts.busy && any && onVimeo,
    why,
  };
}

/** The progress line's heading when a job is followed: the server's own message, else the kind's verb. */
export function jobVerb(kind: string | undefined): string {
  return kind === NARRATE_JOB_KIND ? "Writing narration…" : kind === COURSE_VIDEOS_JOB_KIND ? "Running the course…" : "Working…";
}

/** The review panel's hint under an empty narration box. */
export const EMPTY_NARRATION_HINT = "Empty: the guide's words are read as they are.";

/** "Steps 4–6" / "Step 4" - a beat's title in the review panel (the server's `beat_title` wording). */
export function beatTitle(beat: Pick<BeatView, "steps">): string {
  const numbers = beat.steps.map((s) => s.number);
  if (numbers.length === 0) return "";
  if (numbers.length === 1) return `Step ${numbers[0]}`;
  return `Steps ${numbers[0]}\u2013${numbers[numbers.length - 1]}`;
}

/** The PATCH body from the panel's boxes: only the steps whose text changed. */
export function narrationChanges(beats: BeatView[], edited: Record<string, string>): { id: string; narration: string }[] {
  const out: { id: string; narration: string }[] = [];
  for (const b of beats) {
    for (const s of b.steps) {
      if (s.id in edited && edited[s.id] !== s.narration) out.push({ id: s.id, narration: edited[s.id] });
    }
  }
  return out;
}
