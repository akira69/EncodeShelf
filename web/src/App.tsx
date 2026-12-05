import { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { LibraryBig, PanelsTopLeft, SlidersHorizontal, LogOut } from "lucide-react";
import "@fontsource/geist/latin-400.css";
import "@fontsource/geist/latin-500.css";
import "@fontsource/geist/latin-600.css";
import "@fontsource/geist/latin-700.css";
import "./styles.css";
import { api, ApiError, message, type SettingsData, type Job, type PageData } from "./data";
import { Library } from "./Library";
import { ReviewQueue } from "./ReviewQueue";
import { AppearancePicker, useAccent } from "./Appearance";
import { Settings } from "./Settings";

const navigation = [
  { id: "library", name: "Library", Icon: LibraryBig },
  { id: "queue", name: "Review Queue", Icon: PanelsTopLeft },
  { id: "settings", name: "Settings", Icon: SlidersHorizontal },
] as const;
type Screen = (typeof navigation)[number]["id"];

function Brand() {
  return (
    <div className="brand">
      <svg className="brand-mark" viewBox="0 0 128 128" aria-hidden="true" focusable="false">
        <use href="/encodeshelf.svg#mark" />
      </svg>
      EncodeShelf
    </div>
  );
}
function App() {
  const appearance = useAccent();
  const [settings, setSettings] = useState<SettingsData | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [screen, setScreen] = useState<Screen>("library");
  const [session, setSession] = useState<"loading" | "owner" | "guest" | "error">("loading");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const refresh = useCallback(async () => {
    const result = await api<PageData<Job>>("/jobs");
    setJobs(result.items);
    return result.items;
  }, []);
  const start = useCallback(async () => {
    setError("");
    try {
      const config = await api<SettingsData>("/settings");
      const rows = await refresh();
      setSettings(config);
      setScreen(
        config.opening_page === "auto"
          ? rows.some((row) => row.state === "ready")
            ? "queue"
            : "library"
          : config.opening_page,
      );
      setSession("owner");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setSession("guest");
      else {
        setError(message(e));
        setSession("error");
      }
    }
  }, [refresh]);
  useEffect(() => {
    const expire = () => {
      setSession("guest");
      setJobs([]);
      setSettings(null);
    };
    window.addEventListener("owner-session-expired", expire);
    void start();
    return () => window.removeEventListener("owner-session-expired", expire);
  }, [start]);
  useEffect(() => {
    if (session !== "owner") return;
    const timer = window.setInterval(() => {
      void refresh().catch((e) => setError(message(e)));
    }, 4000);
    return () => clearInterval(timer);
  }, [session, refresh]);
  async function login(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api("/session", "POST", { password });
      setPassword("");
      await start();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function logout() {
    try {
      await api("/session", "DELETE");
      setSession("guest");
      setJobs([]);
      setSettings(null);
      setError("");
    } catch (e) {
      setError(message(e));
    }
  }
  if (session !== "owner" || !settings)
    return (
      <main className="entry">
        <div className="login">
          <Brand />
          {session === "guest" ? (
            <form onSubmit={login}>
              <h1>Owner sign-in</h1>
              <label>
                Owner password
                <input
                  type="password"
                  required
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
              <button className="primary" disabled={busy}>
                Sign in
              </button>
            </form>
          ) : (
            <p>{session === "loading" ? "Opening your library…" : "Unable to open EncodeShelf."}</p>
          )}
          <AppearancePicker />
          {error && <p role="alert">{error}</p>}
          {session === "error" && <button onClick={start}>Try again</button>}
        </div>
      </main>
    );
  const pending = jobs.filter((j) => j.state === "ready").length;
  return (
    <div className="shell">
      <aside>
        <Brand />
        <nav aria-label="Main navigation">
          {navigation.map(({ id, name, Icon }) => (
            <button
              key={id}
              onClick={() => setScreen(id)}
              aria-current={screen === id ? "page" : undefined}
              aria-label={name}
            >
              <Icon />
              {name}
              {id === "queue" && pending > 0 && <span className="count">{pending}</span>}
            </button>
          ))}
        </nav>
        <AppearancePicker />
        <button className="logout" onClick={logout}>
          <LogOut />
          Sign out
        </button>
      </aside>
      <main className="workspace">
        {error && (
          <p role="alert">
            {error} <button onClick={() => setError("")}>Dismiss</button>
          </p>
        )}
        {screen === "queue" ? (
          <ReviewQueue jobs={jobs} refresh={refresh} services={settings.services} />
        ) : screen === "settings" ? (
          <Settings appearance={appearance} settings={settings} onSettings={setSettings} logout={logout} />
        ) : (
          <Library onQueue={refresh} />
        )}
      </main>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
