/**
 * Course videos (V6): `/courses/videos`, inside the Shell - every workshop of a course on one page: import, write the
 * narration, review it, render, publish, place. Works in the browser edition as in the desktop app: it touches no
 * screen. The rules are `lib/courseVideos.ts`; this page is the wiring.
 *
 * - **The course** (the Courses folder setting's list) and its summary line ("35 workshops · 1,746 steps · 467 with a
 *   figure · narration written for 12 · 3 videos placed").
 * - **The toolbar**: **Import all** (how many workshops have no walkthrough; greyed at 0) · **Write narration** over
 *   the ticked workshops (Missing: the steps with none; All: every step again) · **Render all** · **Render, publish
 *   and place all** · **Just place again** · **Publish the course…** (the canvas's Publish stage pieces, the message
 *   "Course videos: <course title>") · the progress line of the one job in flight with **Cancel**; a reload follows
 *   the job again from the server's `jobs`.
 * - **The table**, grouped by section: a tick per row (every workshop with a walkthrough ticked at first), Workshop,
 *   Steps, Figures, Beats, Narration ("none", "12 of 45", "written", "reviewed 17 Dec"), Video ("none", "rendered
 *   17 Dec", "on Vimeo", "placed", "failed: …"), **Review**, and the Workshop video canvas.
 * - **The review panel**: the walkthrough's beats, each with its still (a picture beat) and its steps - the guide's
 *   words small, a narration box per step (empty: the guide's words are read as they are) - **Rewrite this beat**
 *   (the writer, for that beat alone), **Save** (`PATCH /api/walkthroughs/{wid}/narration`) and **Mark reviewed**.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Clapperboard, Download, Link2, PenLine, RefreshCw, Route as RouteIcon, Upload } from "lucide-react";
import { api, errorMessage } from "../api/client";
import { useConfirm } from "../components/ConfirmDialog";
import { type Job, CancelJobButton, JobNotice, JobProgress } from "../components/project/JobProgress";
import { Button, Card, ErrorBox, Field, Input, Modal, PageHeader, Select, Spinner, Textarea } from "../components/ui";
import { useAuth } from "../context/AuthContext";
import {
  type BeatsPayload, COURSE_VIDEOS_JOB_KIND, type CourseVideosPayload, type CourseVideosRow, EMPTY_NARRATION_HINT, EXPORT_OFF_LINE, NARRATE_JOB_KIND, type NarrateScope,
  type RunMode, beatTitle, beatsQueryKey, beatsUrl, confirmLine, courseVideosImportUrl, courseVideosNarrateUrl, courseVideosPublishMessage, courseVideosQueryKey,
  courseVideosRunUrl, courseVideosUrl, defaultTicked, jobVerb, missingCount, narrationChanges, narrationLine, narrationUrl, narrateUrl, rowsOf, runBody,
  summaryLine, tickedInOrder, toolbarState, videoLine,
} from "../lib/courseVideos";
import { useFollowedJob } from "../lib/useFollowedJob";
import { GROUP_LABEL, MAX_NARRATION_CHARS, stepImageUrl } from "../lib/walkthrough";
import { type CoursesPayload, courseLabel, coursesQueryKey } from "../lib/workshops";
import {
  type PublishAnswer, type PublishConfig, type PublishDiff, type Published, canPublish, editorLine, publishConfigQueryKey, publishConfigUrl, publishCourseUrl,
  publishDiffQueryKey, publishDiffUrl, publishedLine,
} from "../lib/workshopVideo";

const RUN_TITLES: Record<RunMode, string> = { render: "Render all", publish: "Render, publish and place all", place: "Just place again" };

export default function CourseVideosPage() {
  const qc = useQueryClient();
  const { user } = useAuth();
  const location = useLocation();
  const { confirm, dialog } = useConfirm();
  const fromState = (location.state as { course?: string } | null)?.course;
  const [courseId, setCourseId] = useState(fromState ?? "");
  const [ticked, setTicked] = useState<Set<string> | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [scope, setScope] = useState<NarrateScope>("missing");
  const [notes, setNotes] = useState(true);
  const [zoom, setZoom] = useState(true);
  const [group, setGroup] = useState(true);
  const [again, setAgain] = useState(false);
  const [reviewing, setReviewing] = useState<CourseVideosRow | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [published, setPublished] = useState<Published | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const courses = useQuery({ queryKey: coursesQueryKey, queryFn: () => api.get<CoursesPayload>("/api/courses") });
  const list = useMemo(() => courses.data?.courses ?? [], [courses.data]);
  useEffect(() => {
    if (!courseId && list.length) setCourseId(list[0].id);
  }, [courseId, list]);
  const payload = useQuery({
    queryKey: courseVideosQueryKey(courseId),
    queryFn: () => api.get<CourseVideosPayload>(courseVideosUrl(courseId)),
    enabled: !!courseId,
    retry: false,
  });
  const rows = useMemo(() => rowsOf(payload.data), [payload.data]);
  const tickedNow = ticked ?? defaultTicked(rows);
  const refresh = useCallback(() => {
    if (courseId) void qc.invalidateQueries({ queryKey: courseVideosQueryKey(courseId) });
  }, [qc, courseId]);

  // -- the one job in flight ------------------------------------------------------------------------------------
  const job = useFollowedJob({
    activeUrl: null,
    viewer: user,
    onEnded: (ended: Job) => {
      if (ended.status === "done") setNotice(ended.message || `${jobVerb(ended.kind)} done.`);
      refresh();
      if (reviewing?.walkthrough_id) void qc.invalidateQueries({ queryKey: beatsQueryKey(reviewing.walkthrough_id) });
    },
  });
  // A reload follows the job the server says is running (the course's run first, else the writer).
  const serverJobs = payload.data?.jobs;
  useEffect(() => {
    if (!serverJobs) return;
    const id = serverJobs.course_videos ?? serverJobs.narrate;
    if (id && id !== job.jobId) job.follow(id, serverJobs.course_videos ? COURSE_VIDEOS_JOB_KIND : NARRATE_JOB_KIND);
  }, [serverJobs, job]);
  const busy = job.jobActive;

  // -- the toolbar's acts ---------------------------------------------------------------------------------------
  const importAll = useMutation({
    mutationFn: () => api.post<{ imported: number; kept: number; errors: { slug: string; message: string }[] }>(courseVideosImportUrl(courseId)),
    onSuccess: (r) => {
      const errors = r.errors.length ? ` ${r.errors.length} could not be read: ${r.errors.map((e) => e.slug).join(", ")}.` : "";
      setNotice(`Imported ${r.imported} workshop${r.imported === 1 ? "" : "s"}; ${r.kept} already had a walkthrough.${errors}`);
      setTicked(null);
      refresh();
    },
  });
  const narrate = useMutation({
    mutationFn: () => api.post<{ job_id: string }>(courseVideosNarrateUrl(courseId), { scope, workshops: tickedInOrder(rows, tickedNow) }),
    onSuccess: (r) => { setNotice(null); job.follow(r.job_id, NARRATE_JOB_KIND); },
  });
  const run = useMutation({
    mutationFn: (mode: RunMode) => api.post<{ job_id: string }>(courseVideosRunUrl(courseId), runBody(tickedInOrder(rows, tickedNow), mode, { again: mode === "place" ? true : again, notes, zoom, group })),
    onSuccess: (r) => { setNotice(null); job.follow(r.job_id, COURSE_VIDEOS_JOB_KIND); },
  });
  const startRun = async (mode: RunMode) => {
    const chosen = rows.filter((r) => tickedNow.has(r.slug) && r.walkthrough_id);
    const ok = await confirm({ title: RUN_TITLES[mode], message: confirmLine(chosen), confirmLabel: RUN_TITLES[mode] });
    if (ok) run.mutate(mode);
  };

  // -- Publish the course… (the canvas's Publish stage pieces) --------------------------------------------------
  const config = useQuery({ queryKey: publishConfigQueryKey, queryFn: () => api.get<PublishConfig>(publishConfigUrl), enabled: publishing, retry: false, staleTime: 0 });
  const diff = useQuery({
    queryKey: publishDiffQueryKey(courseId),
    queryFn: () => api.get<PublishDiff>(publishDiffUrl(courseId)),
    enabled: publishing && !!courseId && !!config.data?.reachable,
    retry: false,
    staleTime: 0,
  });
  const courseTitle = payload.data?.course.title ?? list.find((c) => c.id === courseId)?.title ?? courseId;
  const publish = useMutation({
    mutationFn: () => api.post<PublishAnswer>(publishCourseUrl(courseId), { message: (message ?? courseVideosPublishMessage(courseTitle)).trim() }),
    onSuccess: (r) => { setPublished({ when: new Date().toISOString(), summary: r.summary }); void diff.refetch(); },
  });

  const toolbar = toolbarState(rows, tickedNow, { tokenSet: payload.data?.token_set ?? false, busy: busy || run.isPending || narrate.isPending || importAll.isPending });
  const missing = missingCount(rows);
  const actError = importAll.error ?? narrate.error ?? run.error;
  const toggle = (slug: string, on: boolean) => setTicked((t) => {
    const next = new Set(t ?? defaultTicked(rows));
    if (on) next.add(slug); else next.delete(slug);
    return next;
  });

  return (
    <>
      <PageHeader
        title="Course videos"
        subtitle="Every workshop of a course: import, write the narration, review it, render, publish, place - one page, one job at a time."
        actions={<Link to="/walkthroughs/workshop" className="os-btn os-btn-secondary os-btn-sm" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}><ArrowLeft size={14} /> Workshop video</Link>}
      />
      {dialog}
      {notice && (
        <div className="os-card" role="status" aria-live="polite" style={{ padding: "10px 14px", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }} data-cv-notice="">
          <span>{notice}</span>
          <button className="os-icon-btn" onClick={() => setNotice(null)} title="Dismiss" aria-label="Dismiss">×</button>
        </div>
      )}
      {job.notice && <JobNotice text={job.notice.text} onDismiss={job.dismissNotice} />}
      <Card style={{ display: "grid", gap: 12 }}>
        {courses.isLoading && <Spinner label="Loading the courses…" />}
        {courses.isError && <ErrorBox message={errorMessage(courses.error)} />}
        {courses.data && !courses.data.configured && <p className="os-muted" style={{ margin: 0 }} data-cv-unset="">{courses.data.message || "Set the Courses folder on the Settings page first."}</p>}
        {list.length > 0 && (
          <div className="os-row" style={{ gap: 14, alignItems: "end", flexWrap: "wrap" }}>
            <Field label="Course">
              <Select value={courseId} onChange={(e) => { setCourseId(e.target.value); setTicked(null); setPublished(null); setMessage(null); }} aria-label="Course" data-cv-course="">
                {list.map((c) => <option key={c.id} value={c.id}>{courseLabel(c)}</option>)}
              </Select>
            </Field>
            {payload.data && <span className="os-muted" data-cv-summary="">{summaryLine(rows)}</span>}
          </div>
        )}
        {payload.isLoading && <Spinner label="Reading the course…" />}
        {payload.isError && <ErrorBox message={errorMessage(payload.error)} />}
        {payload.data && (
          <>
            <div className="os-row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }} data-cv-toolbar="">
              <Button size="sm" icon={<Download size={14} />} disabled={!toolbar.importAll || importAll.isPending} onClick={() => importAll.mutate()} title="Import every workshop that has no walkthrough yet: every chapter, the default name" data-cv-import="">
                {importAll.isPending ? "Importing…" : `Import all (${missing})`}
              </Button>
              <span className="os-row" style={{ gap: 6, alignItems: "center" }}>
                <Button size="sm" icon={<PenLine size={14} />} disabled={!toolbar.narrate || narrate.isPending} onClick={() => narrate.mutate()} title="The AI writes what the voice says, one call per beat, over the ticked workshops" data-cv-narrate="">Write narration</Button>
                <Select value={scope} onChange={(e) => setScope(e.target.value as NarrateScope)} aria-label="Which steps" data-cv-scope="" style={{ width: "auto" }}>
                  <option value="missing">Missing</option>
                  <option value="all">All</option>
                </Select>
              </span>
              <Button size="sm" icon={<Clapperboard size={14} />} disabled={!toolbar.renderAll || run.isPending} onClick={() => void startRun("render")} title="Render the ticked workshops' videos; nothing goes to Vimeo" data-cv-render="">Render all</Button>
              <Button size="sm" variant="primary" icon={<Upload size={14} />} disabled={!toolbar.publishAll || run.isPending} onClick={() => void startRun("publish")} title="Render each video, publish it to Vimeo and place the link in the guide" data-cv-publish-all="">Render, publish and place all</Button>
              <Button size="sm" icon={<Link2 size={14} />} disabled={!toolbar.placeAgain || run.isPending} onClick={() => void startRun("place")} title="Write the existing Vimeo links into the guides again" data-cv-place="">Just place again</Button>
              <Button size="sm" icon={<Upload size={14} />} disabled={!courseId} onClick={() => setPublishing(true)} title="Publish the course through the Content Editor's own publish" data-cv-publish-course="">Publish the course…</Button>
              <Button size="sm" icon={<RefreshCw size={14} />} disabled={payload.isFetching} onClick={() => refresh()} title="Read the records again" data-cv-refresh="">Refresh</Button>
            </div>
            <div className="os-row" style={{ gap: 14, flexWrap: "wrap" }} data-cv-options="">
              <label className="os-checkbox os-small"><input type="checkbox" checked={notes} onChange={(e) => setNotes(e.target.checked)} data-cv-notes="" /> Narrate the Under-the-hood notes too</label>
              <label className="os-checkbox os-small"><input type="checkbox" checked={zoom} onChange={(e) => setZoom(e.target.checked)} data-cv-zoom="" /> Zoom to the hotspot</label>
              <label className="os-checkbox os-small"><input type="checkbox" checked={group} onChange={(e) => setGroup(e.target.checked)} data-cv-group="" /> {GROUP_LABEL}</label>
              <label className="os-checkbox os-small"><input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} data-cv-again="" /> Run the ones already done again</label>
            </div>
            {toolbar.why && !busy && <p className="os-muted os-small" style={{ margin: 0 }} data-cv-why="">{toolbar.why}</p>}
            {!payload.data.allowed && <p className="os-muted os-small" style={{ margin: 0 }} data-cv-export-off="">{EXPORT_OFF_LINE}</p>}
            {actError ? <ErrorBox message={errorMessage(actError)} /> : null}
            {busy && job.job && (
              <div style={{ display: "grid", gap: 8 }} data-cv-progress="">
                <strong className="os-small">{jobVerb(job.activeKind)}</strong>
                <JobProgress job={job.job} />
                {job.mayCancel && <CancelJobButton job={job.job} pending={job.cancelPending} title="Stop after the current step; what is done stays" onCancel={job.cancel} />}
                {job.cancelError ? <ErrorBox message={errorMessage(job.cancelError)} /> : null}
              </div>
            )}
            <div className="os-table-wrap">
              <table className="os-table" data-cv-table="">
                <thead>
                  <tr>
                    <th aria-label="Ticked" />
                    <th>Workshop</th>
                    <th className="num">Steps</th>
                    <th className="num">Figures</th>
                    <th className="num">Beats</th>
                    <th>Narration</th>
                    <th>Video</th>
                    <th>Review</th>
                    <th>Workshop video</th>
                  </tr>
                </thead>
                {payload.data.sections.map((section) => (
                  <tbody key={section.title || "(workshops)"} data-cv-section={section.title}>
                    <tr><td colSpan={9} style={{ background: "var(--surface-2)", fontWeight: 600 }}>{section.title || "Workshops"}</td></tr>
                    {section.workshops.map((w) => (
                      <tr key={w.slug} data-cv-row={w.slug} data-cv-has-walkthrough={w.walkthrough_id ? "yes" : "no"}>
                        <td><input type="checkbox" className="os-checkbox" checked={tickedNow.has(w.slug)} onChange={(e) => toggle(w.slug, e.target.checked)} aria-label={`Include ${w.title}`} data-cv-tick={w.slug} /></td>
                        <td>
                          <div style={{ display: "grid" }}>
                            <span>{w.title}</span>
                            {w.guide_error && <span className="os-xs" style={{ color: "var(--bad)" }} data-cv-guide-error="">{w.guide_error}</span>}
                          </div>
                        </td>
                        <td className="num">{w.steps}</td>
                        <td className="num">{w.pictured}</td>
                        <td className="num">{w.beats}</td>
                        <td data-cv-narration-line="">{narrationLine(w)}</td>
                        <td data-cv-video-line="" style={{ maxWidth: 280, overflowWrap: "anywhere" }}>
                          {w.video?.vimeo ? <a href={w.video.vimeo.link} target="_blank" rel="noreferrer">{videoLine(w)}</a> : videoLine(w)}
                        </td>
                        <td>
                          <Button size="sm" icon={<PenLine size={14} />} disabled={!w.walkthrough_id} onClick={() => setReviewing(w)} data-cv-review={w.slug}>Review</Button>
                        </td>
                        <td>
                          <Link to="/walkthroughs/workshop" state={{ course: courseId, slug: w.slug }} className="os-small" data-cv-canvas={w.slug}><RouteIcon size={12} style={{ verticalAlign: "-2px" }} /> Workshop video</Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                ))}
              </table>
            </div>
          </>
        )}
      </Card>

      {reviewing?.walkthrough_id && (
        <ReviewPanel
          wid={reviewing.walkthrough_id}
          title={reviewing.title}
          busy={busy}
          onFollow={(id) => { setNotice(null); job.follow(id, NARRATE_JOB_KIND); }}
          onSaved={(line) => { setNotice(line); refresh(); }}
          onClose={() => setReviewing(null)}
        />
      )}

      <Modal open={publishing} onClose={() => setPublishing(false)} title={`Publish the course: ${courseTitle}`} width={620}
        footer={
          <>
            <Button onClick={() => setPublishing(false)}>Close</Button>
            <Button variant="primary" icon={<Upload size={16} />} disabled={!canPublish(config.data, courseId, publish.isPending) || (diff.data?.upToDate ?? false)} onClick={() => publish.mutate()} title={diff.data?.upToDate ? "Nothing to publish: the repository already holds the course as it is." : undefined} data-cv-publish="">
              {publish.isPending ? "Publishing…" : "Publish the course"}
            </Button>
          </>
        }
      >
        <div style={{ display: "grid", gap: 12 }}>
          <p style={{ margin: 0 }}>The course is published through the Content Editor's own publish: it copies the course into its clone of the courses repository, commits and pushes. Media Studio runs no git itself.</p>
          {config.isLoading && <Spinner label="Asking the Content Editor…" />}
          {config.isError && <ErrorBox message={errorMessage(config.error)} />}
          {config.data && <p className={config.data.reachable ? "os-muted os-small" : ""} style={{ margin: 0, color: config.data.reachable ? undefined : "var(--bad)" }} data-cv-editor="">{editorLine(config.data)}</p>}
          {diff.isLoading && <Spinner label="Reading what would change…" />}
          {diff.isError && <ErrorBox message={errorMessage(diff.error)} />}
          {diff.data && <p style={{ margin: 0 }} data-cv-diff="">{diff.data.summary}</p>}
          <Field label="Commit message">
            <Input value={message ?? courseVideosPublishMessage(courseTitle)} maxLength={500} onChange={(e) => setMessage(e.target.value)} data-cv-message="" />
          </Field>
          {config.data && !config.data.reachable && <div><Button size="sm" onClick={() => void config.refetch()} data-cv-editor-again="">Ask again</Button></div>}
          {publish.isError && <ErrorBox message={errorMessage(publish.error)} />}
          {published && <p style={{ margin: 0, color: "var(--good)", fontWeight: 500 }} role="status" data-cv-published="">{publishedLine(published)}</p>}
        </div>
      </Modal>
    </>
  );
}

/** The review panel (V6): one walkthrough's beats and the narration box per step. */
function ReviewPanel({ wid, title, busy, onFollow, onSaved, onClose }: {
  wid: string; title: string; busy: boolean; onFollow: (jobId: string) => void; onSaved: (line: string) => void; onClose: () => void;
}) {
  const qc = useQueryClient();
  const beats = useQuery({ queryKey: beatsQueryKey(wid), queryFn: () => api.get<BeatsPayload>(beatsUrl(wid)), retry: false, staleTime: 0 });
  const [edited, setEdited] = useState<Record<string, string>>({});
  // A fresh read (the writer ran, a save landed) drops the boxes' drafts: the record's words are the newest.
  const revision = beats.data?.revision;
  useEffect(() => { setEdited({}); }, [revision]);
  const changes = beats.data ? narrationChanges(beats.data.beats, edited) : [];
  const save = useMutation({
    mutationFn: (reviewed: boolean | undefined) => api.patch<{ revision: number; reviewed_at: string | null }>(narrationUrl(wid), reviewed === undefined ? { steps: changes } : { steps: changes, reviewed }),
    onSuccess: (r, reviewed) => {
      void qc.invalidateQueries({ queryKey: beatsQueryKey(wid) });
      onSaved(reviewed ? `${title}: narration saved and marked reviewed.` : reviewed === false ? `${title}: review cleared.` : `${title}: narration of ${changes.length} step${changes.length === 1 ? "" : "s"} saved.`);
    },
  });
  const rewrite = useMutation({
    mutationFn: (lead: string) => api.post<{ job_id: string }>(narrateUrl(wid), { scope: "beats", beats: [lead] }),
    onSuccess: (r) => onFollow(r.job_id),
  });
  const valueOf = (sid: string, stored: string) => (sid in edited ? edited[sid] : stored);
  return (
    <Modal open onClose={onClose} title={`Review the narration: ${title}`} width={900}
      footer={
        <>
          <Button onClick={onClose}>Close</Button>
          {beats.data?.reviewed_at
            ? <Button icon={<Check size={14} />} disabled={save.isPending} onClick={() => save.mutate(false)} data-cv-unreview="">Clear the review</Button>
            : <Button icon={<Check size={14} />} disabled={save.isPending || busy} onClick={() => save.mutate(true)} title="Save the boxes and mark the walkthrough's narration reviewed" data-cv-mark-reviewed="">Mark reviewed</Button>}
          <Button variant="primary" disabled={!changes.length || save.isPending} onClick={() => save.mutate(undefined)} data-cv-save="">{save.isPending ? "Saving…" : `Save${changes.length ? ` (${changes.length})` : ""}`}</Button>
        </>
      }
    >
      <div style={{ display: "grid", gap: 14 }} data-cv-review-panel={wid}>
        <p className="os-muted os-small" style={{ margin: 0 }}>
          A beat is what one picture (or one card) shows while the voice reads its steps. Edit a box and press Save; Rewrite this beat asks the AI for the beat's lines again. {EMPTY_NARRATION_HINT}
          {beats.data?.reviewed_at && <> Reviewed {new Date(beats.data.reviewed_at).toLocaleString()}.</>}
        </p>
        {beats.isLoading && <Spinner label="Reading the beats…" />}
        {beats.isError && <ErrorBox message={errorMessage(beats.error)} />}
        {save.isError && <ErrorBox message={errorMessage(save.error)} />}
        {rewrite.isError && <ErrorBox message={errorMessage(rewrite.error)} />}
        {beats.data?.beats.map((b, i) => (
          <div key={b.lead} className="os-card" style={{ padding: 12, display: "grid", gridTemplateColumns: b.anchor ? "240px 1fr" : "1fr", gap: 12 }} data-cv-beat={b.lead} data-cv-beat-kind={b.kind}>
            {b.anchor && (
              <img src={stepImageUrl(wid, b.anchor, beats.data!.revision)} alt={`Step ${b.steps[0]?.number ?? i + 1}`} style={{ width: 240, maxHeight: 160, objectFit: "contain", background: "var(--surface-2)", borderRadius: 6 }} data-cv-beat-still="" />
            )}
            <div style={{ display: "grid", gap: 10, minWidth: 0 }}>
              <div className="os-row" style={{ gap: 8, alignItems: "baseline" }}>
                <strong>{beatTitle(b)}</strong>
                <span className="os-muted os-small">{b.kind === "picture" ? "picture" : "card"}{b.chapter ? ` · ${b.chapter}` : ""}</span>
                <span style={{ flex: 1 }} />
                <Button size="sm" icon={<PenLine size={12} />} disabled={busy || rewrite.isPending} onClick={() => rewrite.mutate(b.lead)} title="Ask the AI for this beat's lines again" data-cv-rewrite={b.lead}>Rewrite this beat</Button>
              </div>
              {b.steps.map((s) => (
                <div key={s.id} style={{ display: "grid", gap: 4 }} data-cv-step={s.id}>
                  <span className="os-small"><strong>{s.number}.</strong> {s.instruction || s.text}</span>
                  {s.note && <span className="os-xs os-muted">Why, from the guide: {s.note}</span>}
                  <Textarea rows={2} maxLength={MAX_NARRATION_CHARS} value={valueOf(s.id, s.narration)} placeholder={EMPTY_NARRATION_HINT} onChange={(e) => setEdited((d) => ({ ...d, [s.id]: e.target.value }))} aria-label={`Narration of step ${s.number}`} data-cv-narration={s.id} />
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </Modal>
  );
}
