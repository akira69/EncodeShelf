import { Fragment, useEffect, useState } from "react";
import { TrackChecklist, RemovalSummary, type AudioTrack } from "./AudioTracks";
import { api, message, bytes, bitrate, timecode, type Film, type PageData } from "./data";
import {
  Film as FilmIcon,
  Search,
  Layers,
  Rows3,
  ArrowUp,
  ArrowDown,
  ChevronRight,
  ChevronDown,
  Folder,
  RefreshCw,
} from "lucide-react";
export function Poster({ id }: { id?: string }) {
  return id ? (
    <img className="poster" src={"/api/artwork/" + encodeURIComponent(id)} alt="" />
  ) : (
    <span className="poster placeholder" aria-hidden="true">
      <FilmIcon size={20} />
    </span>
  );
}
interface EncodePreset {
  id: string;
  label: string;
  advice: string;
  container: string;
  codec: string;
  crf: number;
  cq: number;
  max_mbps: number;
  max_bit_depth: number;
  level: string;
  limit: [number, number, number] | null;
}
interface Plan {
  profile_id: string;
  audio_policy: string;
  audio_tracks: AudioTrack[];
  presets: EncodePreset[];
  id: string;
  eligible: boolean;
  reason?: string;
  warnings: string[];
  target_extension?: string;
}
export function Convert({ film, onQueue }: { film: Film; onQueue: () => Promise<unknown> }) {
  const [plan, setPlan] = useState<Plan | null>(null),
    [busy, setBusy] = useState(false),
    [err, setErr] = useState(""),
    [profile, setProfile] = useState("preserve"),
    [audio, setAudio] = useState("all");
  const [queued, setQueued] = useState(false);
  const [selection, setSelection] = useState<number[]>([]);
  async function prepare(id: string, audioPolicy = audio, keep = selection) {
    setBusy(true);
    setErr("");
    try {
      setPlan(await api<Plan>("/encode-plans", "POST", { file_id: film.id, profile_id: id, audio_policy: audioPolicy,
        ...(audioPolicy === "custom" ? { selected_audio: keep, reference_plan: plan?.id } : {}) }));
    } catch (e) {
      setErr(message(e));
    } finally {
      setBusy(false);
    }
  }
  const current = plan?.profile_id === profile && plan.audio_policy === audio &&
    (audio !== "custom" || plan.audio_tracks.every(t => t.keep === selection.includes(t.index)));
  async function submit() {
    if (!plan?.eligible || !current) return;
    setBusy(true);
    try {
      await api("/jobs", "POST", { plan_id: plan.id });
      await onQueue();
      setPlan(null);
      setQueued(true);
    } catch (e) {
      setErr(message(e));
    } finally {
      setBusy(false);
    }
  }
  const preset = plan?.presets.find(option => option.id === profile);
  const displayedTracks = (plan?.audio_tracks ?? []).map(t =>
    audio === "custom" ? { ...t, keep: selection.includes(t.index) } : t);
  return (
    <div>
      <button className="outline" disabled={busy || queued} onClick={() => prepare(profile)}>
        {queued ? "Queued" : "Convert"}
      </button>
      {plan && (
        <section className="preflight">
          <strong>{film.title}</strong>
          <p className="path">{film.path}</p>
          <label>
            Playback preset
            <select
              disabled={busy}
              value={profile}
              onChange={(e) => {
                setProfile(e.target.value);
                void prepare(e.target.value);
              }}
            >
              {plan.presets.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}
            </select>
          </label>
          {preset && <div className="preset-details">
            <p>{preset.advice}</p>
            <p><strong>{preset.codec === "hevc" ? "HEVC" : "H.264"}{preset.level && " L" + preset.level}</strong>
              {" · "}{preset.container.startsWith(".") ? preset.container.slice(1).toUpperCase() : preset.container}
              {" · CPU CRF "}{preset.crf}{" · NVIDIA CQ "}{preset.cq}</p>
            {preset.limit && <p>{preset.max_bit_depth === 8 ? "8-bit SDR" : "8-bit or 10-bit SDR"} up to {preset.limit[0]} × {preset.limit[1]} at {preset.limit[2]} fps.
              {" "}{preset.max_mbps} Mbps video cap.</p>}
          </div>}
          <label>
            Audio tracks
            <select value={audio} disabled={busy} onChange={e => {
              setAudio(e.target.value);
              void prepare(profile, e.target.value);
            }}>
              <option value="all">Keep all audio</option>
              <option value="english">Keep English only</option>
              {audio === "custom" && <option value="custom">Custom selection</option>}
            </select>
          </label>
          <TrackChecklist tracks={displayedTracks} disabled={busy} onToggle={index => {
            const keep = displayedTracks.filter(t => t.index === index ? !t.keep : t.keep).map(t => t.index);
            setSelection(keep);
            setAudio("custom");
            void prepare(profile, "custom", keep);
          }} />
          {current && <RemovalSummary tracks={plan.audio_tracks} />}
          <p>Selected audio is copied. All subtitles are kept.</p>
          {current && plan.reason && <p>{plan.reason}</p>}
          {current && plan.warnings.map((w) => (
            <p key={w}>{w}</p>
          ))}
          <div className="buttons">
            <button disabled={busy} onClick={() => { setPlan(null); setAudio("all"); setSelection([]); }}>Cancel</button>
            <button className="primary" disabled={!plan.eligible || !current || busy} onClick={submit}>
              Queue conversion
            </button>
          </div>
        </section>
      )}
      {err && <p role="alert">{err}</p>}
    </div>
  );
}
interface Group {
  title: string;
  kind: string;
  files: Film[];
  total_bytes: number;
}
const columns = {
  title: "Title",
  year: "Year",
  size: "File size",
  video_bitrate: "Bitrate",
  resolution: "Resolution",
  video_codec: "Codec",
  duration: "Duration",
  first_seen: "Date added",
};
type Column = keyof typeof columns;
type Props = { onQueue: () => Promise<unknown> };

function FileRow({ file, onQueue, version = false }: { file: Film; version?: boolean } & Props) {
  return (
    <tr className={"media-row" + (version ? " duplicate-version" : "")}>
      <td>
        <div className="with-poster">
          <Poster id={file.artwork_id} />
          <div>
            <strong>{file.title}</strong>
            <small>
              {[file.root_id, file.edition, file.episode != null ? "Episode " + file.episode : null]
                .filter(Boolean)
                .join(" · ")}
            </small>
            {file.copy_label && <small>{file.copy_label}</small>}
            <details>
              <summary>File details</summary>
              <p className="path">{file.path}</p>
              <p>
                {file.year ?? "Unknown year"} ·{" "}
                {file.duration != null ? timecode(file.duration) : "Unknown duration"} ·{" "}
                {file.fps?.toFixed(2) ?? "Unknown"} fps
              </p>
              <p>Audio · {file.audio_codecs?.join(", ") || "Unknown"}</p>
              {file.hdr && <p>HDR · {file.hdr}</p>}
              <p>Added {new Date(file.first_seen * 1000).toLocaleDateString()}</p>
            </details>
          </div>
        </div>
      </td>
      <td className="file-format">
        <strong>{file.video_codec?.toUpperCase() ?? "Unknown"}</strong>
        <small>
          {file.width && file.height ? file.width + " × " + file.height : "Unknown resolution"}
        </small>
      </td>
      <td className="numeric file-rate" data-label="Bitrate">
        {bitrate(file.video_bitrate)}
      </td>
      <td className="numeric" data-label="File size">
        {bytes(file.size)}
      </td>
      <td className="actions">
        <Convert film={file} onQueue={onQueue} />
      </td>
    </tr>
  );
}
function SeriesRows({
  show,
  query,
  sort,
  direction,
  onQueue,
}: { show: string; query: string; sort: Column; direction: string } & Props) {
  const [open, setOpen] = useState(false),
    [episodes, setEpisodes] = useState<Film[]>([]),
    [seasons, setSeasons] = useState<Record<string, boolean>>({});
  const [error, setError] = useState(""),
    [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    async function list() {
      setLoading(true);
      setError("");
      setEpisodes([]);
      const rows: Film[] = [];
      do {
        const params = new URLSearchParams({
          show,
          q: query,
          sort,
          direction,
          limit: "200",
          offset: String(rows.length),
        });
        const page = await api<PageData<Film>>(
          "/library?" + params,
          "GET",
          undefined,
          controller.signal,
        );
        rows.push(...page.items);
        if (!page.items.length || rows.length >= page.total) break;
      } while (!controller.signal.aborted);
      if (!controller.signal.aborted) setEpisodes(rows);
    }
    void list()
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, show, query, sort, direction]);
  const groups = new Map<number | undefined, Film[]>();
  for (const file of episodes) {
    const rows = groups.get(file.season) ?? [];
    rows.push(file);
    groups.set(file.season, rows);
  }
  return (
    <>
      <tr className="group">
        <td colSpan={5}>
          <button
            aria-label={(open ? "Collapse " : "Expand ") + show}
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            {open ? <ChevronDown /> : <ChevronRight />}
            <Folder />
            <span>
              <strong>{show}</strong>
              <small>Series</small>
            </span>
          </button>
        </td>
      </tr>
      {open && loading && (
        <tr>
          <td colSpan={5} role="status">
            Loading seasons…
          </td>
        </tr>
      )}
      {open && error && (
        <tr>
          <td colSpan={5} role="alert">
            {error}
          </td>
        </tr>
      )}
      {open &&
        [...groups].map(([num, files]) => {
          const label = num == null ? "Unassigned season" : "Season " + num;
          return (
            <Fragment key={label}>
              <tr className="group level-1">
                <td colSpan={5}>
                  <button
                    aria-expanded={!!seasons[label]}
                    aria-label={(seasons[label] ? "Collapse " : "Expand ") + label}
                    onClick={() => setSeasons((v) => ({ ...v, [label]: !v[label] }))}
                  >
                    {seasons[label] ? <ChevronDown /> : <ChevronRight />}
                    <span>
                      <strong>{label}</strong>
                      <small>
                        {files.length} {files.length === 1 ? "episode" : "episodes"}
                      </small>
                    </span>
                  </button>
                </td>
              </tr>
              {seasons[label] &&
                files.map((file) => <FileRow key={file.id} file={file} onQueue={onQueue} />)}
            </Fragment>
          );
        })}
    </>
  );
}
export function Library({ onQueue }: Props) {
  const [q, setQ] = useState(""),
    [sort, setSort] = useState<Column>("title"),
    [direction, setDirection] = useState<"asc" | "desc">("asc");
  const [duplicates, setDuplicates] = useState(false),
    [offset, setOffset] = useState(0),
    [total, setTotal] = useState(0),
    [rows, setRows] = useState<Film[]>([]),
    [groups, setGroups] = useState<Group[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({}),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true),
    [revision, setRevision] = useState(0),
    [scanning, setScanning] = useState(false);
  const pageSize = 50;
  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({
      q,
      sort,
      direction,
      offset: String(offset),
      limit: String(pageSize),
    });
    setLoading(true);
    setError("");
    const run = async () => {
      if (duplicates) {
        const data = await api<PageData<Group>>(
          "/library/duplicates?" + params,
          "GET",
          undefined,
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setGroups(data.items);
          setTotal(data.total);
        }
      } else {
        const data = await api<PageData<Film>>(
          "/library?" + params,
          "GET",
          undefined,
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setRows(data.items);
          setTotal(data.total);
        }
      }
    };
    run()
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [q, sort, direction, offset, duplicates, revision]);
  async function scan() {
    setScanning(true);
    setError("");
    try {
      const result = await api<Record<string, { error?: string }>>("/library/scan", "POST", {});
      const failures = Object.entries(result).filter(([, row]) => row.error);
      if (failures.length)
        throw new Error(failures.map(([root, row]) => root + " · " + row.error).join(", "));
      setRevision((n) => n + 1);
    } catch (e) {
      setError(message(e));
    } finally {
      setScanning(false);
    }
  }
  function toggle(id: string) {
    setExpanded((prev) => ({ ...prev, [id]: !prev[id] }));
  }
  function changeSort(key: Column) {
    if (key === sort) setDirection(direction === "asc" ? "desc" : "asc");
    else {
      setSort(key);
      setDirection(key === "title" ? "asc" : "desc");
    }
    setOffset(0);
  }
  function groupRow(id: string, title: string, sub: string, level = 0) {
    return (
      <tr className={"group level-" + level}>
        <td colSpan={5}>
          <button
            aria-label={(expanded[id] ? "Collapse " : "Expand ") + title}
            aria-expanded={!!expanded[id]}
            onClick={() => toggle(id)}
          >
            {expanded[id] ? <ChevronDown /> : <ChevronRight />}
            {duplicates ? <Layers /> : <Folder />}
            <span>
              <strong>{title}</strong>
              <small>{sub}</small>
            </span>
          </button>
        </td>
      </tr>
    );
  }
  const seen = new Set<string>();
  return (
    <>
      <header className="page-head">
        <div>
          <h1>Library</h1>
          <p>
            {total}{" "}
            {duplicates
              ? total === 1
                ? "duplicate group"
                : "duplicate groups"
              : total === 1
                ? "media file"
                : "media files"}
          </p>
        </div>
        <button onClick={scan} disabled={scanning}>
          <RefreshCw className={scanning ? "spin" : ""} />
          {scanning ? "Scanning…" : "Scan folders"}
        </button>
      </header>
      <div className="library-tabs" aria-label="Library view">
        {[
          [false, "All files", Rows3],
          [true, "Duplicates", Layers],
        ].map((entry) => {
          const [value, label, Icon] = entry as [boolean, string, typeof Rows3];
          return (
            <button
              key={label}
              aria-pressed={duplicates === value}
              onClick={() => {
                setDuplicates(value);
                setOffset(0);
              }}
            >
              <Icon />
              {label}
            </button>
          );
        })}
      </div>
      <div className="toolbar">
        <label className="search">
          <Search />
          <input
            type="search"
            aria-label="Search library"
            placeholder="Search titles or filenames"
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setOffset(0);
            }}
          />
        </label>
        <label className="sort">
          Sort by
          <select
            aria-label="Library sort"
            value={sort}
            onChange={(e) => changeSort(e.target.value as Column)}
          >
            {Object.entries(columns).map(([key, name]) => (
              <option key={key} value={key}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <button
          className="icon"
          aria-label={direction === "asc" ? "Sort descending" : "Sort ascending"}
          onClick={() => {
            setDirection(direction === "asc" ? "desc" : "asc");
            setOffset(0);
          }}
        >
          {direction === "asc" ? <ArrowUp /> : <ArrowDown />}
        </button>
      </div>
      {error && (
        <p role="alert">
          {error} <button onClick={() => setRevision((n) => n + 1)}>Retry</button>
        </p>
      )}
      <div className="sheet" aria-busy={loading}>
        <table className="library-table">
          <thead>
            <tr>
              {(["title", "video_codec", "video_bitrate", "size"] as Column[]).map((key) => (
                <th
                  key={key}
                  aria-sort={
                    key === sort ? (direction === "asc" ? "ascending" : "descending") : undefined
                  }
                >
                  <button onClick={() => changeSort(key)}>
                    {columns[key]}
                    {sort === key && (direction === "asc" ? <ArrowUp /> : <ArrowDown />)}
                  </button>
                </th>
              ))}
              <th>
                <span className="sr">File action</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {duplicates
              ? groups.map((group) => {
                  const id = "dup:" + group.files.map((f) => f.id).join(",");
                  return (
                    <Fragment key={id}>
                      {groupRow(
                        id,
                        group.title,
                        [group.kind, group.files.length + " files", bytes(group.total_bytes)].join(
                          " · ",
                        ),
                      )}
                      {expanded[id] &&
                        group.files.map((f) => (
                          <FileRow key={f.id} file={f} onQueue={onQueue} version />
                        ))}
                    </Fragment>
                  );
                })
              : rows.map((file) => {
                  if (!file.show) return <FileRow key={file.id} file={file} onQueue={onQueue} />;
                  if (seen.has(file.show)) return null;
                  seen.add(file.show);
                  return (
                    <SeriesRows
                      key={file.show}
                      show={file.show}
                      query={q}
                      sort={sort}
                      direction={direction}
                      onQueue={onQueue}
                    />
                  );
                })}
          </tbody>
        </table>
        {!loading && !error && total === 0 && (
          <p className="empty">
            {q
              ? "No files match your search."
              : duplicates
                ? "No duplicate groups found."
                : "Scan your configured media folders to add files."}
          </p>
        )}
        {loading && (
          <p className="caption list-loading" role="status">
            Loading files…
          </p>
        )}
      </div>
      {total > pageSize && (
        <footer className="pagination">
          <span>
            {offset + 1}–{Math.min(offset + pageSize, total)} of {total}
          </span>
          <button disabled={!offset} onClick={() => setOffset(offset - pageSize)}>
            Previous
          </button>
          <button
            disabled={offset + pageSize >= total}
            onClick={() => setOffset(offset + pageSize)}
          >
            Next
          </button>
        </footer>
      )}
    </>
  );
}
