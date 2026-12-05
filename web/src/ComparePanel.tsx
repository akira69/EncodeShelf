import { useEffect, useRef, useState } from "react";
import {
  Maximize,
  Minimize,
  X,
  GripHorizontal,
  Play,
  Pause,
  Volume2,
  VolumeX,
  ChevronsLeftRight,
} from "lucide-react";
import { api, ApiError, message, timecode, folderOf, type Job, type Metrics } from "./data";
interface Pair {
  original_url: string;
  converted_url: string;
  start_seconds: number;
  end_seconds: number;
  duration: number;
  mode: "preview" | "direct";
  note?: string;
}
function mediaStart(video: HTMLVideoElement) {
  return video.seekable.length ? video.seekable.start(0) : 0;
}

function canPlay(path: string, metrics?: Metrics) {
  const containers: Record<string, string> = {
    mp4: "video/mp4", m4v: "video/mp4", mov: "video/quicktime", mkv: "video/x-matroska",
  };
  const codecs: Record<string,string> = {
    h264: "avc1.42E01E", hevc: "hvc1.1.6.L93.B0", av1: "av01.0.05M.08", vp9: "vp9",
    aac: "mp4a.40.2", mp3: "mp3", opus: "opus", ac3: "ac-3", eac3: "ec-3", vorbis: "vorbis",
  };
  const mime = containers[path.split(".").pop()?.toLowerCase() ?? ""];
  const tracks = [metrics?.video_codec, ...(metrics?.audio_codecs ?? [])].map(codec => codecs[codec ?? ""]);
  if (!mime || tracks.some(codec => !codec)) return false;
  return Boolean(document.createElement("video").canPlayType(`${mime}; codecs="${tracks.join(", ")}"`));
}
export function ComparePanel({
  job,
  close,
  onReady,
  refresh,
}: {
  job: Job;
  close: () => void;
  onReady: (v: boolean) => void;
  refresh: () => Promise<unknown>;
}) {
  const left = useRef<HTMLVideoElement>(null),
    right = useRef<HTMLVideoElement>(null),
    panel = useRef<HTMLElement>(null);
  const [pair, setPair] = useState<Pair>(),
    [wipe, setWipe] = useState(50),
    [position, setPosition] = useState(0),
    [height, setHeight] = useState(340);
  const [err, setErr] = useState(""),
    [buffer, setBuffer] = useState(false),
    [playing, setPlaying] = useState(false),
    [muted, setMuted] = useState(true);
  const [start, setStart] = useState(0),
    [stamp, setStamp] = useState("0"),
    [mode, setMode] = useState<"preview" | "direct">(() =>
      canPlay(job.path,job.original_metrics) && canPlay(job.candidate_path ?? job.path,job.candidate_metrics)
        ? "direct" : "preview",
    );
  const [request, setRequest] = useState(0),
    [full, setFull] = useState(false),
    [fallback, setFallback] = useState(false);
  const intent = useRef(false),
    failed = useRef(false),
    autoRetried = useRef(false),
    drag = useRef({ y: 0, h: 0 }),
    readyVideos = useRef(new Set<string>());
  useEffect(() => {
    const abort = new AbortController();
    intent.current = false;
    failed.current = false;
    readyVideos.current.clear();
    setPlaying(false);
    onReady(false);
    setErr("");
    setPair(undefined);
    setBuffer(false);
    setPosition(0);
    api<Pair>(
      "/jobs/" + job.id + "/comparison",
      "POST",
      { revision: job.revision, mode, start_seconds: start },
      abort.signal,
    )
      .then((p) => {
        if (!abort.signal.aborted) setPair(p);
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setErr(message(e));
          if (e instanceof ApiError && e.status === 409) void refresh();
        }
      });
    return () => {
      abort.abort();
      intent.current = false;
    };
  }, [job.id, job.revision, mode, start, request, onReady, refresh]);
  useEffect(() => {
    const changed = () => setFull(document.fullscreenElement === panel.current);
    document.addEventListener("fullscreenchange", changed);
    return () => document.removeEventListener("fullscreenchange", changed);
  }, []);
  useEffect(() => {
    if (!fallback) return;
    const old = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setFallback(false);
    };
    window.addEventListener("keydown", esc);
    return () => {
      document.body.style.overflow = old;
      window.removeEventListener("keydown", esc);
    };
  }, [fallback]);
  useEffect(() => {
    if (!playing) return;
    let frame: number;
    function sync() {
      const a = left.current,
        b = right.current;
      if (!a || !b) return;
      const aTime = a.currentTime - mediaStart(a),
        bTime = b.currentTime - mediaStart(b);
      const drift = aTime - bTime;
      if (Math.abs(drift) > 0.18) b.currentTime = mediaStart(b) + aTime;
      b.playbackRate =
        Math.abs(drift) > 0.025 ? Math.max(0.95, Math.min(1.05, 1 + drift * 0.5)) : 1;
      setPosition(aTime);
      frame = requestAnimationFrame(sync);
    }
    frame = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(frame);
  }, [playing]);
  function pause() {
    left.current?.pause();
    right.current?.pause();
    setPlaying(false);
  }
  function resume() {
    const a = left.current,
      b = right.current;
    if (!a || !b || !intent.current) return;
    if (a.readyState < 3 || b.readyState < 3) {
      setBuffer(true);
      return;
    }
    setBuffer(false);
    void Promise.all([a.play(), b.play()])
      .then(() => {
        if (intent.current) setPlaying(true);
      })
      .catch((e) => {
        if (e.name !== "AbortError") {
          intent.current = false;
          pause();
          setErr("Playback could not start. Press Play to retry.");
        }
      });
  }
  function waiting() {
    if (intent.current) {
      pause();
      setBuffer(true);
    }
  }
  function seek(t: number) {
    if (left.current && right.current) {
      left.current.currentTime = mediaStart(left.current) + t;
      right.current.currentTime = mediaStart(right.current) + t;
      setPosition(t);
    }
  }
  async function fullscreen() {
    if (fallback) {
      setFallback(false);
      return;
    }
    if (full) {
      await document.exitFullscreen();
      return;
    }
    try {
      await panel.current!.requestFullscreen();
    } catch {
      setFallback(true);
    }
  }
  async function mediaError(url: string) {
    if (failed.current) return;
    failed.current = true;
    intent.current = false;
    pause();
    onReady(false);
    try {
      const response = await fetch(url, { headers: { Range: "bytes=0-0" } });
      await response.body?.cancel();
      if (response.status === 409) {
        setErr("Review expired. Reload comparison before replacing.");
        await refresh();
        if (!autoRetried.current) {
          autoRetried.current = true;
          setRequest((n) => n + 1);
        }
        return;
      }
    } catch {
      /* The browser reports playback failure below. */
    }
    if (mode === "direct") {
      setMode("preview");
      return;
    }
    setErr("The comparison could not play. Retry the preview or choose another timestamp.");
  }
  useEffect(() => {
    panel.current?.focus({ preventScroll: true });
    panel.current?.scrollIntoView({ block: "start" });
  }, [job.id]);
  const hasPair = Boolean(pair);
  useEffect(() => {
    if (hasPair && document.activeElement === panel.current) {
      panel.current?.scrollIntoView({ block: "start" });
    }
  }, [hasPair]);
  const offset = pair?.mode === "preview" ? pair.start_seconds : 0;
  const min = (pair?.start_seconds ?? 0) - offset,
    max = (pair?.end_seconds ?? 0) - offset;
  function video(name: string, url: string, ref: React.RefObject<HTMLVideoElement | null>) {
    return (
      <video
        ref={ref}
        src={url}
        muted={name === "Converted" || muted}
        playsInline
        preload="auto"
        aria-label={name + " video"}
        onLoadedMetadata={(e) => {
          if (min) e.currentTarget.currentTime = mediaStart(e.currentTarget) + min;
        }}
        onLoadedData={() => {
          readyVideos.current.add(name);
          if (readyVideos.current.size === 2) onReady(true);
        }}
        onCanPlay={resume}
        onWaiting={waiting}
        onStalled={waiting}
        onEnded={() => {
          intent.current = false;
          pause();
        }}
        onError={() => void mediaError(url)}
      />
    );
  }
  return (
    <section
      ref={panel}
      tabIndex={-1}
      className={"comparison" + (fallback ? " fullscreen-fallback" : "")}
      aria-label={"Compare " + job.title}
    >
      <div className="comparison-head">
        <div>
          <small>{job.root_id ?? folderOf(job.path)}</small>
          <h3>{job.title}</h3>
        </div>
        <div className="buttons">
          <button
            className="icon"
            aria-label={full || fallback ? "Exit fullscreen" : "Fullscreen comparison"}
            onClick={fullscreen}
          >
            {full || fallback ? <Minimize /> : <Maximize />}
          </button>
          <button className="icon" aria-label="Close comparison" onClick={close}>
            <X />
          </button>
        </div>
      </div>
      {pair && (
        <>
          <div
            className="stage"
            aria-label="Comparison videos"
            style={{ height: full || fallback ? undefined : height }}
          >
            {video("Converted", pair.converted_url, right)}
            <div className="original" style={{ clipPath: "inset(0 " + (100 - wipe) + "% 0 0)" }}>
              {video("Original", pair.original_url, left)}
            </div>
            <span className="overlay-label">Original</span>
            <span className="overlay-label after">Converted</span>
            <div className="divider" style={{ left: wipe + "%" }}>
              <b>
                <ChevronsLeftRight size={19} />
              </b>
            </div>
            <input
              aria-label="Comparison wipe"
              className="wipe"
              type="range"
              min="0"
              max="100"
              step="1"
              value={wipe}
              onChange={(e) => setWipe(Number(e.target.value))}
            />
          </div>
          <div className="playback">
            <button
              className="icon"
              aria-label={playing ? "Pause both videos" : "Play both videos"}
              onClick={() => {
                if (intent.current) {
                  intent.current = false;
                  pause();
                  setBuffer(false);
                } else {
                  if (left.current?.ended || position >= max) seek(min);
                  intent.current = true;
                  resume();
                }
              }}
            >
              {playing ? <Pause /> : <Play />}
            </button>
            <span>{timecode(offset + position)}</span>
            <input
              aria-label="Playback position"
              type="range"
              min={min}
              max={max}
              step=".01"
              value={Math.min(max, Math.max(min, position))}
              onChange={(e) => seek(Number(e.target.value))}
            />
            <span>{timecode(pair.end_seconds)}</span>
            <button
              className="icon"
              aria-label={muted ? "Unmute original audio" : "Mute original audio"}
              onClick={() => setMuted(!muted)}
            >
              {muted ? <VolumeX /> : <Volume2 />}
            </button>
          </div>
          <p className="caption">
            {pair.mode === "preview"
              ? "H.264 comparison preview · up to 960 px wide · 8-bit"
              : "Direct playback"}{" "}
            · {timecode(pair.start_seconds)} – {timecode(pair.end_seconds)}
            {pair.mode === "preview" && job.original_metrics?.hdr
              ? " · HDR rendered as an SDR preview"
              : ""}
            {pair.note ? " · " + pair.note : ""}
          </p>
          {!full && !fallback && (
            <button
              className="resize"
              aria-label="Resize comparison"
              title="Drag or use the up and down arrows"
              onPointerDown={(e) => {
                drag.current = { y: e.clientY, h: height };
                e.currentTarget.setPointerCapture(e.pointerId);
              }}
              onPointerMove={(e) => {
                if (e.currentTarget.hasPointerCapture(e.pointerId))
                  setHeight(
                    Math.max(140, Math.min(620, drag.current.h + e.clientY - drag.current.y)),
                  );
              }}
              onKeyDown={(e) => {
                if (["ArrowUp", "ArrowDown"].includes(e.key)) {
                  e.preventDefault();
                  setHeight((h) =>
                    Math.min(620, Math.max(140, h + (e.key === "ArrowUp" ? -24 : 24))),
                  );
                }
              }}
            >
              <GripHorizontal />
            </button>
          )}
        </>
      )}
      {!pair && !err && <p role="status">Preparing comparison…</p>}
      {buffer && <p role="status">Buffering both videos…</p>}
      {err && (
        <p role="alert">
          {err}{" "}
          <button
            onClick={() => {
              autoRetried.current = false;
              setRequest((n) => n + 1);
            }}
          >
            Reload comparison
          </button>
        </p>
      )}
      <form
        className="timestamp"
        onSubmit={(e) => {
          e.preventDefault();
          setStart(Number(stamp));
          setMode("preview");
          setRequest((n) => n + 1);
        }}
      >
        <label>
          Preview from (seconds)
          <input
            type="number"
            value={stamp}
            min="0"
            step=".1"
            onChange={(e) => setStamp(e.target.value)}
          />
        </label>
        <button>Load segment</button>
      </form>
    </section>
  );
}
