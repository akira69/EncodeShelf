export type Opening = "auto" | "queue" | "library";
export interface SettingsData {
  opening_page: Opening;
  services: Record<string, string>;
}
export interface Metrics {
  width?: number;
  height?: number;
  video_codec?: string;
  video_bitrate?: number;
  fps?: number;
  duration?: number;
  audio_codecs?: string[];
  hdr?: string;
}
export interface Film extends Metrics {
  id: string;
  title: string;
  path: string;
  relative_path: string;
  root_id: string;
  size: number;
  first_seen: number;
  year?: number;
  edition?: string;
  kind?: string;
  artwork_id?: string;
  copy_label?: string;
  show?: string;
  season?: number;
  episode?: number;
}
export interface Job {
  preset_label?: string;
  audio_policy?: string;
  id: string;
  file_id: string;
  state: string;
  revision: string;
  created_at: number;
  title: string;
  path: string;
  root_id?: string;
  original?: number[];
  candidate?: number[];
  original_size?: number;
  converted_size?: number;
  original_metrics?: Metrics;
  candidate_metrics?: Metrics;
  candidate_path?: string;
  reason?: string;
  report_id?: string;
  report_url?: string;
  cleanup_pending?: boolean;
  progress?: number;
  artwork_id?: string;
  phase?: string;
  recovery_paths?: Record<string, string>;
  jellyfin_verified?: boolean;
}
export interface PageData<T> {
  items: T[];
  total: number;
}
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch("/api" + path, {
    method,
    signal,
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    if (response.status === 401 && path !== "/session")
      window.dispatchEvent(new Event("owner-session-expired"));
    throw new ApiError(
      response.status,
      typeof data.detail === "string" ? data.detail : "Request failed (" + response.status + ")",
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}
export function message(error: unknown) {
  return error instanceof Error ? error.message : "Request failed";
}
export function bytes(n?: number | null) {
  if (n == null) return "Unknown";
  const i = Math.max(0, Math.min(4, Math.floor(Math.log(Math.max(n, 1)) / Math.log(1024))));
  return (
    new Intl.NumberFormat(undefined, { maximumFractionDigits: i === 0 ? 0 : 1 }).format(
      n / 1024 ** i,
    ) +
    " " +
    ["B", "KiB", "MiB", "GiB", "TiB"][i]
  );
}
export function timecode(seconds: number) {
  const s = Math.max(0, Math.floor(seconds || 0));
  return (
    (s >= 3600 ? Math.floor(s / 3600) + ":" : "") +
    String(Math.floor(s / 60) % 60).padStart(2, "0") +
    ":" +
    String(s % 60).padStart(2, "0")
  );
}
export function bitrate(rate?: number) {
  return rate
    ? (rate / 1e6).toLocaleString(undefined, { maximumFractionDigits: 2 }) + " Mbps"
    : "Unknown";
}
export function folderOf(path: string) {
  return path.split("/").at(-2) || path;
}
export const stateNames: Record<string, string> = {
  ready: "Ready to review",
  waiting_space: "Waiting for space",
  queued: "Queued",
  encoding: "Encoding",
  failed: "Failed",
  replacing: "Replacing",
  verifying: "Verifying in Jellyfin",
  verification_pending: "Jellyfin verification pending",
  discarded: "Discarded",
  no_savings: "No savings",
  complete: "Complete",
};
