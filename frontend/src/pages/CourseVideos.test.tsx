// @vitest-environment jsdom
/**
 * Course videos (V6), the page: the course's rows with their two status lines and the summary line, the toolbar's
 * greying, Import all, a run through its confirm line to the one job followed to its end, and the review panel -
 * Save (the PATCH with the changed boxes only), Rewrite this beat (the writer for that beat) and Mark reviewed.
 */
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { BeatsPayload, CourseVideosPayload } from "../lib/courseVideos";
import CourseVideosPage from "./CourseVideos";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../api/client", async (importOriginal) => {
  const real = await importOriginal<typeof import("../api/client")>();
  return { ...real, api: { ...real.api, get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() } };
});
vi.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "u1", username: "olive", display_name: "Olive", role: "editor" } }) }));

const COURSES = {
  configured: true, message: null,
  courses: [{ id: "pdi-2hr-lab", title: "PDI in 2 Hours", version: "0.1.23", description: "", sections: [] }],
};
const URL = "/api/courses/pdi-2hr-lab/videos";
const WID = "abc123abc123";
const vimeo = { id: "1", link: "https://vimeo.com/1/h", privacy: "unlisted", published_at: null, previous: [] };
const payload = (): CourseVideosPayload => ({
  course: { id: "pdi-2hr-lab", title: "PDI in 2 Hours", version: "0.1.23" },
  sections: [
    { title: "Part one", workshops: [
      { slug: "01-first-win", title: "Your First Win", walkthrough_id: WID, steps: 45, pictured: 12, beats: 13, narrated: 12, reviewed_at: null, video: { id: "p1", name: "Your First Win", created_at: "2026-12-17T09:00:00Z", rendered_at: "2026-12-17T10:02:00Z", has_video: true, vimeo, placed: true, guide: "g" }, failure: null, guide_error: null },
      { slug: "02-build", title: "Build the Pipeline", walkthrough_id: "def456def456", steps: 23, pictured: 9, beats: 7, narrated: 0, reviewed_at: null, video: null, failure: "Rendering the video failed: ffmpeg was not found", guide_error: null },
    ] },
    { title: "Part two", workshops: [
      { slug: "03-serve", title: "Serve It", walkthrough_id: null, steps: 10, pictured: 2, beats: 4, narrated: 0, reviewed_at: null, video: null, failure: null, guide_error: null },
    ] },
  ],
  jobs: { narrate: null, course_videos: null },
  token_set: true,
  allowed: true,
  privacy: "unlisted",
});
const beats = (): BeatsPayload => ({
  id: WID, name: "Your First Win", revision: 3, reviewed_at: null,
  beats: [
    { kind: "picture", chapter: "1. Open it", anchor: "s1", lead: "s1", steps: [{ id: "s1", number: 1, text: "Open it", instruction: "Open the User Console.", note: "", narration: "You open the User Console." }] },
    { kind: "card", chapter: "", anchor: null, lead: "s2", steps: [
      { id: "s2", number: 2, text: "Press Run", instruction: "Press Run.", note: "The preview reads the first rows.", narration: "" },
      { id: "s3", number: 3, text: "Watch", instruction: "Watch the grid.", note: "", narration: "Old line." },
    ] },
  ],
});

const server: { payload: CourseVideosPayload; beats: BeatsPayload; jobs: Record<string, Record<string, unknown>>; posts: { path: string; body: unknown }[]; patches: { path: string; body: unknown }[] } = {
  payload: payload(), beats: beats(), jobs: {}, posts: [], patches: [],
};

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function mount() {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root!.render(
      createElement(QueryClientProvider, { client: qc },
        createElement(MemoryRouter, { initialEntries: ["/courses/videos"] },
          createElement(Routes, null, createElement(Route, { path: "/courses/videos", element: createElement(CourseVideosPage) })),
        ),
      ),
    );
  });
  await settle();
  await settle();
}
const settle = (ms = 40) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });
const q = (sel: string) => document.querySelector(sel) as HTMLElement | null;
const qa = (sel: string) => [...document.querySelectorAll(sel)] as HTMLElement[];
const button = (text: string) => [...document.querySelectorAll("button")].find((b) => (b.textContent || "").trim() === text) ?? null;
const setValue = async (el: HTMLInputElement | HTMLTextAreaElement, value: string) => {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
};

beforeEach(() => {
  server.payload = payload();
  server.beats = beats();
  server.jobs = {};
  server.posts = [];
  server.patches = [];
  vi.mocked(api.get).mockReset();
  vi.mocked(api.post).mockReset();
  vi.mocked(api.patch).mockReset();
  vi.mocked(api.get).mockImplementation(async (path: string) => {
    if (path === "/api/courses") return COURSES as never;
    if (path === URL) return server.payload as never;
    if (path === `/api/walkthroughs/${WID}/beats`) return server.beats as never;
    if (path.startsWith("/api/jobs/")) {
      const id = path.slice("/api/jobs/".length);
      return (server.jobs[id] ?? { id, kind: "course_videos", status: "done", progress: 1, message: "PDI in 2 Hours: 2 placed (publish)", result: {} }) as never;
    }
    return {} as never;
  });
  vi.mocked(api.post).mockImplementation(async (path: string, body?: unknown) => {
    server.posts.push({ path, body });
    if (path === `${URL}/import`) return { imported: 1, kept: 2, errors: [] } as never;
    if (path === `${URL}/run`) return { job_id: "J1" } as never;
    if (path === `${URL}/narrate`) return { job_id: "J2" } as never;
    if (path === `/api/walkthroughs/${WID}/narrate`) return { job_id: "J3" } as never;
    return {} as never;
  });
  vi.mocked(api.patch).mockImplementation(async (path: string, body?: unknown) => {
    server.patches.push({ path, body });
    return { revision: 4, reviewed_at: (body as { reviewed?: boolean }).reviewed ? "2026-12-17T11:00:00Z" : null } as never;
  });
});

afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  root = null;
  host = null;
  document.body.innerHTML = "";
});

describe("the rows and the toolbar", () => {
  it("shows the course's rows by section with their two lines, the summary and the ticks", async () => {
    await mount();
    expect((q("[data-cv-course]") as HTMLSelectElement).value).toBe("pdi-2hr-lab");
    expect(q("[data-cv-summary]")!.textContent).toBe("3 workshops · 78 steps · 23 with a figure · narration written for 1 · 1 video placed");
    expect(qa("[data-cv-section]").map((el) => el.getAttribute("data-cv-section"))).toEqual(["Part one", "Part two"]);
    const rows = qa("[data-cv-row]");
    expect(rows.map((r) => r.getAttribute("data-cv-row"))).toEqual(["01-first-win", "02-build", "03-serve"]);
    expect(rows.map((r) => r.querySelector("[data-cv-narration-line]")!.textContent)).toEqual(["12 of 45", "none", "none"]);
    expect(rows.map((r) => r.querySelector("[data-cv-video-line]")!.textContent)).toEqual(["placed", "failed: Rendering the video failed: ffmpeg was not found", "none"]);
    expect(rows[0].querySelector("[data-cv-video-line] a")!.getAttribute("href")).toBe("https://vimeo.com/1/h");
    expect(qa("[data-cv-tick]").map((el) => (el as HTMLInputElement).checked)).toEqual([true, true, false]);
    expect((q('[data-cv-review="03-serve"]') as HTMLButtonElement).disabled).toBe(true);
    expect((q('[data-cv-review="01-first-win"]') as HTMLButtonElement).disabled).toBe(false);
    expect(qa("[data-cv-canvas]")).toHaveLength(3);
    // The toolbar: Import all counts the one without a walkthrough; everything else is open with a token.
    expect(button("Import all (1)")).not.toBeNull();
    expect((button("Import all (1)") as HTMLButtonElement).disabled).toBe(false);
    expect((q("[data-cv-publish-all]") as HTMLButtonElement).disabled).toBe(false);
    expect((q("[data-cv-place]") as HTMLButtonElement).disabled).toBe(false);
    expect(q("[data-cv-why]")).toBeNull();
    expect(q("[data-cv-progress]")).toBeNull();
    expect((q("[data-cv-group]") as HTMLInputElement).checked).toBe(true);
  });

  it("greys Import all at 0, the publish button without a token, and everything with nothing ticked", async () => {
    server.payload = { ...payload(), token_set: false };
    server.payload.sections[1].workshops[0].walkthrough_id = "zzz";
    await mount();
    expect((button("Import all (0)") as HTMLButtonElement).disabled).toBe(true);
    expect((q("[data-cv-publish-all]") as HTMLButtonElement).disabled).toBe(true);
    expect((q("[data-cv-render]") as HTMLButtonElement).disabled).toBe(false);
    expect(q("[data-cv-why]")!.textContent).toContain("No Vimeo token");
    for (const tick of qa("[data-cv-tick]")) await act(async () => { (tick as HTMLInputElement).click(); });
    expect((q("[data-cv-render]") as HTMLButtonElement).disabled).toBe(true);
    expect((q("[data-cv-narrate]") as HTMLButtonElement).disabled).toBe(true);
    expect(q("[data-cv-why]")!.textContent).toContain("Import all first");
  });

  it("Import all posts and says what it did; Write narration posts the scope and the ticked workshops", async () => {
    await mount();
    await act(async () => { (q("[data-cv-import]") as HTMLButtonElement).click(); });
    await settle();
    expect(server.posts).toEqual([{ path: `${URL}/import`, body: undefined }]);
    expect(q("[data-cv-notice]")!.textContent).toContain("Imported 1 workshop; 2 already had a walkthrough.");
    await act(async () => { (q("[data-cv-scope]") as HTMLSelectElement).value = "all"; q("[data-cv-scope]")!.dispatchEvent(new Event("change", { bubbles: true })); });
    server.jobs.J2 = { id: "J2", kind: "narrate", status: "done", progress: 1, message: "Narration written for 2 of 2 workshops: 68 steps", result: {} };
    await act(async () => { (q("[data-cv-narrate]") as HTMLButtonElement).click(); });
    await settle();
    await settle();
    expect(server.posts[1]).toEqual({ path: `${URL}/narrate`, body: { scope: "all", workshops: ["01-first-win", "02-build"] } });
    expect(q("[data-cv-notice]")!.textContent).toContain("Narration written for 2 of 2 workshops: 68 steps");
  });

  it("a run asks first with the confirm line, posts the body in the course's order and follows the job to its end", async () => {
    server.jobs.J1 = { id: "J1", kind: "course_videos", status: "running", progress: 0.4, message: "Workshop 2 of 2 · Build the Pipeline: Rendering the video… 3 of 7", result: null, user_id: "u1" };
    await mount();
    await act(async () => { (q("[data-cv-notes]") as HTMLInputElement).click(); });
    await act(async () => { (q("[data-cv-publish-all]") as HTMLButtonElement).click(); });
    await settle();
    const confirmButton = [...document.querySelectorAll("button")].find((b) => (b.textContent || "").trim() === "Render, publish and place all" && !b.hasAttribute("data-cv-publish-all"))!;
    expect(document.body.textContent).toContain("2 workshops: 1 has narration, 1 will be read from the guide");
    await act(async () => { confirmButton.click(); });
    await settle();
    expect(server.posts).toEqual([{ path: `${URL}/run`, body: { workshops: ["01-first-win", "02-build"], mode: "publish", again: false, notes: false, zoom: true, group: true } }]);
    await settle();
    expect(q("[data-cv-progress]")!.textContent).toContain("Workshop 2 of 2 · Build the Pipeline: Rendering the video… 3 of 7");
    expect((q("[data-cv-publish-all]") as HTMLButtonElement).disabled).toBe(true);
    expect(button("Cancel")).not.toBeNull();
    server.jobs.J1 = { ...server.jobs.J1, status: "done", progress: 1, message: "PDI in 2 Hours: 2 placed (publish)" };
    await settle(1200);
    await settle(1200);
    expect(q("[data-cv-progress]")).toBeNull();
    expect(q("[data-cv-notice]")!.textContent).toContain("PDI in 2 Hours: 2 placed (publish)");
  });

  it("a reload follows the job the server says is running", async () => {
    server.payload = { ...payload(), jobs: { narrate: null, course_videos: "J9" } };
    server.jobs.J9 = { id: "J9", kind: "course_videos", status: "running", progress: 0.1, message: "Workshop 1 of 2 · Your First Win: starting…", result: null, user_id: "u2" };
    await mount();
    await settle();
    expect(q("[data-cv-progress]")!.textContent).toContain("Workshop 1 of 2 · Your First Win: starting…");
    expect(button("Cancel")).toBeNull();
  });
});

describe("the review panel", () => {
  async function open() {
    await mount();
    await act(async () => { (q('[data-cv-review="01-first-win"]') as HTMLButtonElement).click(); });
    await settle();
    await settle();
  }

  it("shows the beats with the still, the guide's words and a box per step; Save sends the changed boxes only", async () => {
    await open();
    expect(vi.mocked(api.get)).toHaveBeenCalledWith(`/api/walkthroughs/${WID}/beats`);
    const panelBeats = qa("[data-cv-beat]");
    expect(panelBeats.map((b) => b.getAttribute("data-cv-beat-kind"))).toEqual(["picture", "card"]);
    expect(panelBeats[0].querySelector("[data-cv-beat-still]")!.getAttribute("src")).toBe(`/api/walkthroughs/${WID}/steps/s1/image?v=3`);
    expect(panelBeats[1].querySelector("[data-cv-beat-still]")).toBeNull();
    expect(panelBeats[1].textContent).toContain("Steps 2–3");
    expect(panelBeats[1].textContent).toContain("Why, from the guide: The preview reads the first rows.");
    const boxes = qa("[data-cv-narration]") as HTMLTextAreaElement[];
    expect(boxes.map((b) => b.value)).toEqual(["You open the User Console.", "", "Old line."]);
    expect(boxes[1].getAttribute("placeholder")).toBe("Empty: the guide's words are read as they are.");
    expect((q("[data-cv-save]") as HTMLButtonElement).disabled).toBe(true);
    await setValue(boxes[1], "You press Run.");
    await setValue(boxes[2], "");
    expect(q("[data-cv-save]")!.textContent).toBe("Save (2)");
    await act(async () => { (q("[data-cv-save]") as HTMLButtonElement).click(); });
    await settle();
    expect(server.patches).toEqual([{ path: `/api/walkthroughs/${WID}/narration`, body: { steps: [{ id: "s2", narration: "You press Run." }, { id: "s3", narration: "" }] } }]);
    expect(q("[data-cv-notice]")!.textContent).toContain("Your First Win: narration of 2 steps saved.");
  });

  it("Rewrite this beat asks the writer for that beat alone; Mark reviewed saves with the flag", async () => {
    server.jobs.J3 = { id: "J3", kind: "narrate", status: "done", progress: 1, message: "Your First Win: 2 of 2 steps written", result: {} };
    await open();
    await act(async () => { (q('[data-cv-rewrite="s2"]') as HTMLButtonElement).click(); });
    await settle();
    expect(server.posts).toEqual([{ path: `/api/walkthroughs/${WID}/narrate`, body: { scope: "beats", beats: ["s2"] } }]);
    await settle();
    expect(q("[data-cv-notice]")!.textContent).toContain("Your First Win: 2 of 2 steps written");
    await act(async () => { (q("[data-cv-mark-reviewed]") as HTMLButtonElement).click(); });
    await settle();
    expect(server.patches).toEqual([{ path: `/api/walkthroughs/${WID}/narration`, body: { steps: [], reviewed: true } }]);
    expect(q("[data-cv-notice]")!.textContent).toContain("narration saved and marked reviewed");
  });
});
