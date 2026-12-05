import { Fragment, useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUp, Columns2, Search, ListFilter, LoaderCircle } from "lucide-react";
import {
  api,
  ApiError,
  message,
  bytes,
  bitrate,
  folderOf,
  stateNames,
  type Job,
  type Metrics,
} from "./data";
import { ComparePanel } from "./ComparePanel";
import { Poster } from "./Library";
import { RemovalSummary, readableAudioSummary, type AudioTrack } from "./AudioTracks";

const sorts = {
  title: "Title",
  state: "Status",
  original: "Original size",
  candidate: "Converted size",
  savings: "Savings",
  bitrate: "Bitrate",
  created_at: "Date queued",
};
type Sort = keyof typeof sorts;

interface Confirmation {
  confirmation_id: string;
  title: string;
  source: string;
  destination: string;
  hardlink_warning?: string;
  audio_summary?: string[];
  audio_tracks?: AudioTrack[] | null;
}
const original = (j: Job) => j.original_size ?? j.original?.[2];
const candidate = (j: Job) => j.converted_size ?? j.candidate?.[2];
const saved = (j: Job) =>
  original(j) != null && candidate(j) != null ? original(j)! - candidate(j)! : undefined;
function sortVal(j: Job, key: Sort) {
  switch (key) {
    case "title":
      return j.title;
    case "state":
      return j.cleanup_pending ? "Cleanup pending" : (stateNames[j.state] ?? j.state);
    case "original":
      return original(j);
    case "candidate":
      return candidate(j);
    case "savings":
      return saved(j);
    case "bitrate":
      return j.original_metrics?.video_bitrate;
    default:
      return j.created_at;
  }
}
function metric(m?: Metrics) {
  return m
    ? [
        m.width && m.height ? m.width + " × " + m.height : null,
        m.fps ? m.fps.toFixed(2) + " fps" : null,
        m.video_codec?.toUpperCase(),
        m.audio_codecs?.join(", ").toUpperCase(),
        bitrate(m.video_bitrate),
      ]
        .filter(Boolean)
        .join(" · ")
    : "Unknown";
}
export function ReviewQueue({
  jobs,
  refresh,
  services,
}: {
  jobs: Job[];
  refresh: () => Promise<unknown>;
  services: Record<string, string>;
}) {
  const [filter, setFilter] = useState("all"),
    [search, setSearch] = useState(""),
    [sort, setSort] = useState<Sort>("created_at"),
    [asc, setAsc] = useState(false);
  const [open, setOpen] = useState<string | null>(null),
    [reviewed, setReviewed] = useState(false),
    [err, setErr] = useState(""),
    [busy, setBusy] = useState(false),
    [reload, setReload] = useState(0);
  const [plan, setPlan] = useState<Confirmation | null>(null),
    [notice, setNotice] = useState("");
  const dialog = useRef<HTMLDialogElement>(null),
    cancel = useRef<HTMLButtonElement>(null),
    replace = useRef<HTMLButtonElement>(null),
    compare = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (plan) {
      dialog.current?.showModal();
      cancel.current?.focus();
    }
  }, [plan]);
  function closePlan() {
    dialog.current?.close();
    setPlan(null);
    replace.current?.focus();
  }
  function close() {
    setOpen(null);
    setReviewed(false);
    compare.current?.focus();
  }
  async function act(j: Job, action: string) {
    setErr("");
    setBusy(true);
    try {
      if (action === "replacement-plan") {
        setPlan(
          await api<Confirmation>("/jobs/" + j.id + "/" + action, "POST", { revision: j.revision }),
        );
        return;
      }
      await api(
        "/jobs/" + j.id + "/" + action,
        "POST",
        action === "replace" ? { confirmation_id: plan?.confirmation_id } : {},
      );
      closePlan();
      await refresh();
      if (action !== "sync-seerr") close();
      else setNotice("Seerr sync requested.");
    } catch (e) {
      setErr(message(e));
      if (e instanceof ApiError && e.status === 409) {
        closePlan();
        setReviewed(false);
        setReload((n) => n + 1);
        await refresh();
      }
    } finally {
      setBusy(false);
    }
  }
  function changeSort(key: Sort) {
    if (key === sort) setAsc(!asc);
    else {
      setSort(key);
      setAsc(key === "title" || key === "state");
    }
  }
  const rows = jobs
    .filter(
      (j) =>
        (filter === "all" || j.state === filter) &&
        (j.title + " " + j.path).toLowerCase().includes(search.toLowerCase()),
    )
    .sort((a, b) => {
      const x = sortVal(a, sort),
        y = sortVal(b, sort);
      if (x == null) return y == null ? 0 : 1;
      if (y == null) return -1;
      return (
        (typeof x === "number" && typeof y === "number"
          ? x - y
          : String(x).localeCompare(String(y), undefined, { numeric: true })) * (asc ? 1 : -1) ||
        a.id.localeCompare(b.id)
      );
    });
  const active = jobs.find(j => j.id === open);
  const ready = jobs.filter(j => j.state === "ready");
  const availableSavings = ready.reduce((total, job) => total + Math.max(0, saved(job) ?? 0), 0);
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Review Queue</h1>
          <p>
            {jobs.length} {jobs.length === 1 ? "conversion" : "conversions"}
            <span className="middot">·</span>
            {ready.length} ready to review
          </p>
        </div>
        {availableSavings > 0 && <div className="queue-savings">
          <span>Potential savings</span><strong>{bytes(availableSavings)}</strong>
        </div>}
      </header>
      {err && <p role="alert">{err}</p>}
      {notice && <p role="status">{notice}</p>}
      <div className="toolbar">
        <label className="search">
          <Search />
          <input
            type="search"
            aria-label="Search queue"
            placeholder="Search queue"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        <label className="filter">
          <ListFilter />
          <select
            aria-label="Filter by status"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="all">All statuses</option>
            {Object.entries(stateNames).map(([key, name]) => (
              <option key={key} value={key}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label className="sort">
          Sort by
          <select value={sort} onChange={(e) => changeSort(e.target.value as Sort)}>
            {Object.entries(sorts).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <button
          className="icon"
          aria-label={asc ? "Sort descending" : "Sort ascending"}
          onClick={() => setAsc(!asc)}
        >
          {asc ? <ArrowUp /> : <ArrowDown />}
        </button>
      </div>
      <div className="sheet">
        <table className="review-table">
          <thead>
            <tr>
              {(["title", "state", "original", "candidate", "savings"] as Sort[]).map((key) => (
                <th
                  key={key}
                  aria-sort={key === sort ? (asc ? "ascending" : "descending") : undefined}
                >
                  <button onClick={() => changeSort(key)}>
                    {sorts[key]}
                    {key === sort && (asc ? <ArrowUp /> : <ArrowDown />)}
                  </button>
                </th>
              ))}
              <th>
                <span className="sr">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((j) => (
              <Fragment key={j.id}>
                <tr className={"job-row " + (open === j.id ? "selected" : "")}>
                  <td className="title-cell">
                    <div className="with-poster">
                      <Poster id={j.artwork_id} />
                      <div>
                        <strong>{j.title}</strong>
                        <small>
                          {j.root_id ?? folderOf(j.path)} ·{" "}
                          {j.path?.split(".").at(-1)?.toUpperCase()}
                        </small>
                        <details>
                          <summary>File details</summary>
                          <p className="path">{j.path}</p>
                          {j.preset_label && <p>Playback preset · {j.preset_label}</p>}
                          {j.audio_policy === "english" && <p>Audio tracks · English only</p>}
                          {j.audio_policy === "custom" && <p>Audio tracks · Custom selection</p>}
                          <p>Original · {metric(j.original_metrics)}</p>
                          <p>Converted · {metric(j.candidate_metrics)}</p>
                          <p>Queued {new Date(j.created_at * 1000).toLocaleString()}</p>
                          {j.report_url && /^https?:\/\//.test(j.report_url) ? (
                            <a href={j.report_url} rel="noreferrer" target="_blank">
                              Tdarr report
                            </a>
                          ) : (
                            j.report_id && (
                              <a
                                href={"/api/jobs/" + encodeURIComponent(j.id) + "/report"}
                                target="_blank"
                                rel="noreferrer"
                              >
                                Tdarr report · {j.report_id}
                              </a>
                            )
                          )}
                        </details>
                      </div>
                    </div>
                  </td>
                  <td className="status-cell">
                    <span className={"state " + j.state}>
                      {j.state === "replacing" && j.phase !== "conflict" ? (
                        <LoaderCircle className="spin" />
                      ) : (
                        <i />
                      )}
                      {j.phase === "conflict"
                        ? "Recovery conflict"
                        : j.cleanup_pending ? "Cleanup pending" : (stateNames[j.state] ?? j.state)}
                    </span>
                    {j.phase && <small>{j.phase.replaceAll("_", " ")}</small>}
                    {j.reason && <small className="job-reason">{j.reason}</small>}
                    {j.progress != null && (
                      <progress value={j.progress} max="100" aria-label="Encode progress" />
                    )}
                    {j.phase === "conflict" &&
                      Object.values(j.recovery_paths ?? {}).map((p) => (
                        <small className="path" key={p}>
                          {p}
                        </small>
                      ))}
                  </td>
                  <td className="numeric" data-label="Original">
                    {bytes(original(j))}
                  </td>
                  <td className="numeric" data-label="Converted">
                    {bytes(candidate(j))}
                  </td>
                  <td className="numeric saved" data-label="Savings">
                    {saved(j) != null ? (
                      <>
                        {bytes(saved(j))}
                        {Number(original(j)) > 0 && <span className="savings-track" aria-hidden="true"><i
                          style={{ width: Math.min(100, Math.max(0, 100 * saved(j)! / original(j)!)) + "%" }}
                        /></span>}
                        <small>
                          {original(j) ? Math.round((100 * saved(j)!) / original(j)!) + "%" : ""}
                        </small>
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="actions">
                    {j.state === "ready" && (
                      <button
                        className="outline"
                        aria-expanded={open === j.id}
                        onClick={(e) => {
                          compare.current = e.currentTarget;
                          if (open === j.id) close();
                          else {
                            setReviewed(false);
                            setOpen(j.id);
                            setErr("");
                          }
                        }}
                      >
                        <Columns2 />
                        Compare
                      </button>
                    )}
                    {j.state === "failed" && (j as Job & { can_retry?: boolean }).can_retry && (
                      <button disabled={busy} onClick={() => act(j, "retry-encode")}>
                        Retry encode
                      </button>
                    )}
                    {j.state === "discarded" && j.cleanup_pending && (
                      <button disabled={busy} onClick={() => act(j, "discard")}>
                        Retry cleanup
                      </button>
                    )}
                    {j.state === "verification_pending" && (
                      <button disabled={busy} onClick={() => act(j, "retry-verification")}>
                        Retry verification
                      </button>
                    )}
                    {["no_savings", "failed"].includes(j.state) && j.phase !== "conflict" && (
                      <button disabled={busy} onClick={() => act(j, "discard")}>
                        Discard conversion
                      </button>
                    )}
                    {j.state === "complete" &&
                      j.jellyfin_verified &&
                      services.seerr === "configured" && (
                        <button disabled={busy} onClick={() => act(j, "sync-seerr")}>
                          Sync Seerr
                        </button>
                      )}
                  </td>
                </tr>
                {open === j.id && j.state === "ready" && (
                  <tr className="expanded">
                    <td colSpan={6}>
                      <ComparePanel
                        key={j.revision + "-" + reload}
                        job={j}
                        close={close}
                        onReady={setReviewed}
                        refresh={refresh}
                      />
                      <div className="decision">
                        <span className="path">{j.path}</span>
                        <div className="buttons">
                          <button disabled={busy} onClick={() => act(j, "discard")}>
                            Discard conversion
                          </button>
                          <button
                            className="primary"
                            ref={replace}
                            disabled={!reviewed || busy}
                            onClick={() => act(j, "replacement-plan")}
                          >
                            Replace original
                          </button>
                        </div>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
        {!rows.length && (
          <p className="empty">
            {jobs.length
              ? "No conversions match these filters."
              : "Conversions you queue from the Library will appear here."}
          </p>
        )}
      </div>
      {plan && (
        <dialog
          ref={dialog}
          onCancel={(e) => {
            e.preventDefault();
            closePlan();
          }}
          aria-labelledby="confirm-title"
        >
          <h2 id="confirm-title">Replace original?</h2>
          <p>{plan.title}</p>
          <dl>
            <dt>Original file</dt>
            <dd className="path">{plan.source}</dd>
            <dt>Replacement path</dt>
            <dd className="path">{plan.destination}</dd>
          </dl>
          {plan.hardlink_warning && <p className="warn">{plan.hardlink_warning}</p>}
          {plan.audio_tracks ? <RemovalSummary tracks={plan.audio_tracks} showKept /> :
            plan.audio_summary?.map(line => <p key={line}>{readableAudioSummary(line)}</p>)}
          <div className="buttons">
            <button ref={cancel} onClick={closePlan}>
              Cancel
            </button>
            <button
              className="danger"
              disabled={!active || busy}
              onClick={() => active && act(active, "replace")}
            >
              Replace original
            </button>
          </div>
        </dialog>
      )}
    </>
  );
}
