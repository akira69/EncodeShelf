export interface AudioTrack {
  index: number;
  language: string;
  codec: string;
  channels?: number;
  title?: string;
  flags: string[];
  keep: boolean;
  new_default?: boolean;
}

const languages = new Intl.DisplayNames(["en"], { type: "language", fallback: "none" });
function languageName(tag: string) {
  if (!tag || tag === "und") return "Untagged audio";
  if (tag === "english") return "English";
  try {
    return languages.of(tag.replaceAll("_", "-")) ?? tag;
  } catch {
    return tag;
  }
}

function trackDetails(t: AudioTrack) {
  return [`Stream ${t.index}`, t.codec.toUpperCase(), t.channels && `${t.channels} ch`, t.title,
    t.flags.includes("comment") && "Commentary", t.flags.includes("default") && "Default"]
    .filter(Boolean).join(" · ");
}

export function TrackChecklist({ tracks, disabled, onToggle }: {
  tracks: AudioTrack[]; disabled: boolean; onToggle: (index: number) => void;
}) {
  if (!tracks.length) return null;
  return <fieldset className="track-checklist" disabled={disabled}>
    <legend>Tracks to keep</legend>
    {tracks.map(t => <label key={t.index}>
      <input type="checkbox" checked={t.keep} onChange={() => onToggle(t.index)} />
      <span><strong>{languageName(t.language)}</strong><small>{trackDetails(t)}</small></span>
    </label>)}
  </fieldset>;
}

export function RemovalSummary({ tracks, showKept = false }: { tracks: AudioTrack[]; showKept?: boolean }) {
  const removed = tracks.filter(t => !t.keep);
  const promoted = tracks.find(t => t.new_default);
  if (!tracks.length) return null;
  return <div className="audio-impact" aria-live="polite">
    {removed.length ? <>
      <strong>Audio to remove ({removed.length})</strong>
      <ul>{removed.map(t => <li key={t.index}>{languageName(t.language)} · {trackDetails(t)}</li>)}</ul>
    </> : <p>All audio tracks will be kept.</p>}
    {showKept && <><strong>Audio to keep</strong>
      <ul>{tracks.filter(t => t.keep).map(t => <li key={t.index}>{languageName(t.language)} · {trackDetails(t)}</li>)}</ul>
    </>}
    {promoted && <p>New default audio · {languageName(promoted.language)} · Stream {promoted.index}</p>}
  </div>;
}

// Earlier queued jobs stored the reviewed stream details as text.
export function readableAudioSummary(line: string) {
  return line.replace(/^(Keep|Remove) · (stream \d+) · ([^·]+) · /, (_, action, stream, tag) =>
    `${action} · ${tag === "untagged" ? "Untagged audio" : languageName(tag)} · ${stream} · `);
}
