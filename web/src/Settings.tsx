import { useEffect, useState } from "react";
import { ArchiveRestore, Check, CircleAlert, Cpu, Database, Film, FolderSync, HardDrive, Layers, RefreshCw, Save, SlidersHorizontal, Cable } from "lucide-react";
import { api, message, bytes, type SettingsData, type Opening } from "./data";
import { AccentPicker, type useAccent } from "./Appearance";

interface Location {
  id: string;
  label: string;
  path: string;
  roles: string[];
  worker_id?: string;
  free_bytes: number | null;
  status: string;
}
interface Volume {
  id: string;
  locations: string[];
  free_bytes: number;
  reserved_bytes: number;
  retained_bytes: number;
  reserve_bytes: number;
}
interface Storage {
  replacement_mounts?: { root_id: string; path: string; available: boolean; status: string }[];
  locations: Location[];
  filesystems: Volume[];
  selections: Record<string, string>;
  reserves: Record<string, number>;
}
const roles = [
  ["scratch", "Tdarr scratch", "Temporary encoder work", Cpu],
  ["staging", "Staged files", "Source copies and encodes awaiting review", Layers],
  ["preview", "Preview cache", "Comparison clips", Film],
  ["recovery", "Original backups", "Recovery copies held through verification", ArchiveRestore],
] as const;
export function Settings({
  appearance,
  settings,
  onSettings,
  logout,
}: {
  appearance: ReturnType<typeof useAccent>;
  settings: SettingsData;
  onSettings: (v: SettingsData) => void;
  logout: () => void;
}) {
  const [storage, setStorage] = useState<Storage>(),
    [selected, setSelected] = useState<Record<string, string>>({}),
    [reserves, setReserves] = useState<Record<string, number>>({});
  const [status, setStatus] = useState(""),
    [err, setErr] = useState(""),
    [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<Storage>();
  function accept(data: Storage) {
    setSaved(data);
    setStorage(data);
    setSelected(data.selections);
    setReserves(data.reserves);
  }
  useEffect(() => {
    api<Storage>("/storage")
      .then(accept)
      .catch((e) => setErr(message(e)));
  }, []);
  async function save(check: boolean) {
    setBusy(true);
    setErr("");
    setStatus("");
    try {
      const result = await api<Storage>(
        check ? "/storage/check" : "/storage/selections",
        check ? "POST" : "PUT",
        { selections: selected, reserves },
      );
      if (check) {
        setStorage(result);
        setStatus("Storage checked.");
      } else {
        accept(result);
        setStatus("Storage selections saved.");
      }
    } catch (e) {
      setErr(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function preference(page: Opening) {
    setErr("");
    setStatus("");
    try {
      await api("/preferences", "PATCH", { opening_page: page });
      onSettings({ ...settings, opening_page: page });
      setStatus("Opening page saved.");
    } catch (e) {
      setErr(message(e));
    }
  }
  const dirty = saved && (
    roles.some(([key]) => saved.selections[key] !== selected[key]) ||
    Object.keys(reserves).some(key => (saved.reserves[key] ?? 0) !== reserves[key])
  );
  function clearMessage() {
    setErr("");
    setStatus("");
  }
  return (
    <div className="settings-page">
      <header className="settings-head">
        <h1>Settings</h1>
        <div className="buttons">
          <button disabled={busy || !storage} onClick={() => save(true)}><RefreshCw />Check storage</button>
          <button className="primary" disabled={busy || !storage || !dirty} onClick={() => save(false)}>
            <Save />Save storage
          </button>
        </div>
      </header>
      {err && <p role="alert">{err}</p>}
      <p role="status" className="settings-message">{[status, dirty && "Unsaved storage changes"].filter(Boolean).join(" ")}</p>
      <div className="settings-layout">
        <div className="storage-column">
          <section className="settings-section">
            <header className="panel-heading"><HardDrive /><h2>Storage locations</h2></header>
            <div className="locations-grid">
              {roles.map(([key, title, help, Icon]) => {
                const options = storage?.locations.filter(loc => loc.roles.includes(key)) ?? [];
                const loc = options.find(l => l.id === selected[key]);
                return (
                  <div key={key} className="storage-location">
                    <div className="role-heading"><Icon /><label htmlFor={"role-" + key}>{title}</label></div>
                    <small id={key + "-help"}>{help}</small>
                    <select id={"role-" + key} value={selected[key] ?? ""} disabled={!storage || busy}
                      aria-describedby={key + "-help " + key + "-detail"}
                      onChange={e => { clearMessage(); setSelected({ ...selected, [key]: e.target.value }); }}>
                      <option value="" disabled>Select location</option>
                      {options.map(l => <option key={l.id} value={l.id} disabled={l.status !== "Ready"}>
                        {l.label}{l.status !== "Ready" ? " · " + l.status : ""}
                      </option>)}
                    </select>
                    {loc && <div id={key + "-detail"}>
                      <small className="path">{loc.path}</small>
                      <div className="location-state">
                        <span className={loc.status === "Ready" ? "healthy" : "warn"}>
                          {loc.status === "Ready" ? <Check /> : <CircleAlert />}{loc.status}
                        </span>
                        {loc.free_bytes != null && <span>{bytes(loc.free_bytes)} free</span>}
                        {key === "scratch" && loc.worker_id && <span>Worker {loc.worker_id}</span>}
                      </div>
                    </div>}
                  </div>
                );
              })}
            </div>
          </section>
          <section className="settings-section">
            <header className="panel-heading"><Database /><h2>Filesystem capacity</h2></header>
            <div className="volume-labels" aria-hidden="true">
              <span>Filesystem</span><span>Free</span><span>Reserved</span><span>Retained</span><span>Min. free (GiB)</span>
            </div>
            {storage?.filesystems.map(volume => (
              <div className="volume-line" key={volume.id}>
                <div className="volume-name">
                  <strong>{volume.locations.length === 1 ? volume.locations[0] : "Shared filesystem"}</strong>
                  <small>{volume.id}</small>
                  <details><summary>{volume.locations.length} {volume.locations.length === 1 ? "location" : "locations"}</summary>
                    <ul>{volume.locations.map(location => <li key={location}>{location}</li>)}</ul>
                  </details>
                </div>
                {([["Free", volume.free_bytes], ["Reserved", volume.reserved_bytes], ["Retained", volume.retained_bytes]] as const).map(([label, value]) =>
                  <div className="volume-number" key={label}><span>{label}</span>{bytes(value)}</div>
                )}
                <label className="reserve"><span>Minimum free space (GiB)</span>
                  <input type="number" min="0" step="any" disabled={busy} aria-label={"Minimum free space (GiB) for " + volume.id}
                    value={(reserves[volume.id] ?? 0) / 2 ** 30}
                    onChange={e => { clearMessage(); setReserves({ ...reserves, [volume.id]: Math.round(Number(e.target.value) * 2 ** 30) }); }} />
                </label>
              </div>
            ))}
          </section>
        </div>
        <div className="settings-side">
          <section className="settings-section">
            <header className="panel-heading"><SlidersHorizontal /><h2>Preferences</h2></header>
            <AccentPicker {...appearance} />
            <div className="preference-field">
              <label htmlFor="opening">Opening page</label>
              <select id="opening" value={settings.opening_page} onChange={e => preference(e.target.value as Opening)}>
                <option value="auto">Queue when ready, otherwise Library</option>
                <option value="library">Library</option><option value="queue">Review Queue</option>
              </select>
            </div>
          </section>
          <section className="settings-section">
            <header className="panel-heading"><Cable /><h2>Connections</h2></header>
            <dl className="service-list">{Object.entries(settings.services).map(([name, value]) =>
              <div key={name}><dt>{{ jellyfin: "Jellyfin", tdarr: "Tdarr", seerr: "Seerr", plex: "Plex" }[name] ?? name}</dt>
                <dd className={value === "configured" ? "configured" : ""}>{value}</dd></div>
            )}</dl>
          </section>
          {!!storage?.replacement_mounts?.length && <section className="settings-section">
            <header className="panel-heading"><FolderSync /><h2>Library mounts</h2></header>
            <div className="mounts">{storage.replacement_mounts.map(mount => (
              <details key={mount.root_id} open={!mount.available}>
                <summary><strong>{mount.root_id}</strong><span className={mount.available ? "healthy" : "warn"}>
                  {mount.available ? <Check /> : <CircleAlert />}{mount.available ? "Supported" : "Unavailable"}
                </span></summary>
                <p>{mount.status}</p><small className="path">{mount.path}</small>
              </details>
            ))}</div>
          </section>}
        </div>
      </div>
      <button className="phone-logout" onClick={logout}>Sign out</button>
    </div>
  );
}
