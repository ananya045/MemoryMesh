import { useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { api, describeApiBase, getUserId, setUserId } from "./api/client";
import type { HealthResponse } from "./api/types";
import {
  IconAlert,
  IconChat,
  IconClock,
  IconDatabase,
  IconGauge,
  IconGraph,
  IconMoon,
  IconPlus,
  IconRefresh,
  IconSettings,
  IconSun,
} from "./components/icons";
import { Spinner } from "./components/ui";
import { cn } from "./lib/cn";
import { useTheme } from "./lib/theme";
import Overview from "./pages/Overview";
import MemoryExplorer from "./pages/MemoryExplorer";
import MemoryGraph from "./pages/MemoryGraph";
import ConflictCenter from "./pages/ConflictCenter";
import Timeline from "./pages/Timeline";
import Chat from "./pages/Chat";
import AddMemory from "./pages/AddMemory";
import Settings from "./pages/Settings";

const NAV = [
  { to: "/overview", label: "Overview", icon: IconGauge },
  { to: "/memories", label: "Memory Explorer", icon: IconDatabase },
  { to: "/graph", label: "Memory Graph", icon: IconGraph },
  { to: "/conflicts", label: "Conflict Center", icon: IconAlert },
  { to: "/timeline", label: "Timeline", icon: IconClock },
  { to: "/chat", label: "Memory Chat", icon: IconChat },
  { to: "/add", label: "Add Memory", icon: IconPlus },
];

const TITLES: Record<string, { title: string; sub: string }> = {
  "/overview": { title: "Overview", sub: "Memory health, conflicts and resolution mix" },
  "/memories": { title: "Memory Explorer", sub: "Search, filter and inspect stored memories" },
  "/graph": { title: "Memory Graph", sub: "Entities, attributes and memory relationships" },
  "/conflicts": { title: "Conflict Center", sub: "Review contradictions and decide" },
  "/timeline": { title: "Memory Timeline", sub: "Valid time vs. transaction time" },
  "/chat": { title: "AI Memory Chat", sub: "Ask about current and historical facts" },
  "/add": { title: "Add Memory", sub: "Submit a statement and watch conflict resolution" },
  "/settings": { title: "Settings", sub: "API connection and workspace" },
};

function HealthDot({ health, loading }: { health: HealthResponse | null; loading: boolean }) {
  if (loading) return <Spinner className="h-3 w-3" />;
  const ok = health?.status === "ok";
  const degraded = health && !ok;
  return (
    <span
      title={
        health
          ? Object.entries(health.checks)
              .map(([k, v]) => `${k}: ${v.ok ? "ok" : "down"}${v.detail ? ` (${v.detail})` : ""}`)
              .join("\n")
          : "API unreachable"
      }
      className="inline-flex items-center gap-1.5 rounded-full border border-line bg-raised px-2 py-1 text-2xs font-medium text-muted"
    >
      <span
        className={cn(
          "h-1.5 w-1.5 rounded-full",
          !health && "bg-rose-500",
          degraded && "bg-amber-500",
          ok && "bg-emerald-500",
        )}
      />
      {!health ? "API offline" : ok ? "All services ok" : "Degraded"}
    </span>
  );
}

export default function App() {
  const { theme, toggle } = useTheme();
  const location = useLocation();
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [user, setUser] = useState(() => getUserId());
  const [editingUser, setEditingUser] = useState(false);
  const [pinging, setPinging] = useState(false);

  const section = "/" + (location.pathname.split("/")[1] || "overview");
  const meta = TITLES[section] ?? TITLES["/overview"];

  const ping = async () => {
    setHealthLoading(true);
    setPinging(true);
    try {
      setHealth(await api.health());
    } catch {
      setHealth(null);
    } finally {
      setHealthLoading(false);
      setPinging(false);
    }
  };

  useEffect(() => {
    void ping();
    const t = setInterval(() => void ping(), 30_000);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="flex min-h-screen">
      {/* ------------------------------------------------------------ sidebar */}
      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-line bg-surface lg:flex">
        <div className="flex items-center gap-2.5 border-b border-line px-4 py-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-accent text-white dark:text-[#07211e]">
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <circle cx="12" cy="12" r="3" />
              <circle cx="5" cy="6" r="1.8" />
              <circle cx="19" cy="6" r="1.8" />
              <circle cx="5" cy="18" r="1.8" />
              <circle cx="19" cy="18" r="1.8" />
              <path d="M6.6 7.2 9.6 10.4M17.4 7.2 14.4 10.4M6.6 16.8 9.6 13.6M17.4 16.8 14.4 13.6" />
            </svg>
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold">MemoryMesh</div>
            <div className="text-2xs text-faint">Conflict-aware memory</div>
          </div>
        </div>

        <nav className="flex-1 space-y-0.5 overflow-y-auto p-2.5">
          {NAV.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              className={({ isActive }) =>
                cn(
                  "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition",
                  isActive
                    ? "bg-accent-soft font-medium text-accent-ink dark:text-accent-ink"
                    : "text-muted hover:bg-raised hover:text-ink",
                )
              }
            >
              <Icon size={16} />
              {label}
            </NavLink>
          ))}
        </nav>

        <div className="border-t border-line p-2.5">
          <NavLink
            to="/settings"
            className={({ isActive }) =>
              cn(
                "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition",
                isActive
                  ? "bg-accent-soft font-medium text-accent-ink"
                  : "text-muted hover:bg-raised hover:text-ink",
              )
            }
          >
            <IconSettings size={16} />
            Settings
          </NavLink>
          <div className="mt-2 flex items-center justify-between gap-2 px-2.5 pb-1 text-2xs text-faint">
            <span className="truncate" title={describeApiBase()}>
              {describeApiBase().replace(/^https?:\/\//, "")}
            </span>
            <span>{health?.version ? `v${health.version}` : "—"}</span>
          </div>
        </div>
      </aside>

      {/* ---------------------------------------------------------------- main */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 border-b border-line bg-surface/85 backdrop-blur">
          <div className="flex items-center justify-between gap-3 px-4 py-3 sm:px-6">
            <div className="min-w-0">
              <h1 className="truncate text-base font-semibold">{meta.title}</h1>
              <p className="truncate text-xs text-muted">{meta.sub}</p>
            </div>

            <div className="flex shrink-0 items-center gap-2">
              <HealthDot health={health} loading={healthLoading} />
              <button className="btn-ghost px-2 py-1.5" title="Re-check health" onClick={ping}>
                {pinging ? <Spinner className="h-3.5 w-3.5" /> : <IconRefresh size={14} />}
              </button>

              {editingUser ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    setUserId(user);
                    setEditingUser(false);
                    void ping();
                  }}
                  className="flex items-center gap-1.5"
                >
                  <input
                    autoFocus
                    value={user}
                    onChange={(e) => setUser(e.target.value)}
                    className="field w-32 py-1 text-xs"
                    aria-label="User id"
                  />
                  <button className="btn-primary px-2 py-1 text-xs">Save</button>
                </form>
              ) : (
                <button
                  className="rounded-full border border-line bg-raised px-2.5 py-1 text-2xs font-medium text-muted hover:text-ink"
                  onClick={() => setEditingUser(true)}
                  title="Switch workspace (X-User-Id)"
                >
                  user: {user || "demo"}
                </button>
              )}

              <button className="btn-ghost px-2 py-1.5" onClick={toggle} title="Toggle theme">
                {theme === "dark" ? <IconSun size={14} /> : <IconMoon size={14} />}
              </button>
            </div>
          </div>

          {/* mobile nav */}
          <nav className="flex gap-1 overflow-x-auto border-t border-line px-3 py-1.5 lg:hidden">
            {[...NAV, { to: "/settings", label: "Settings", icon: IconSettings }].map(
              ({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  className={({ isActive }) =>
                    cn(
                      "flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs",
                      isActive ? "bg-accent-soft text-accent-ink" : "text-muted",
                    )
                  }
                >
                  <Icon size={13} />
                  {label}
                </NavLink>
              ),
            )}
          </nav>
        </header>

        <main className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-5 sm:px-6">
          <Routes>
            <Route path="/" element={<Navigate to="/overview" replace />} />
            <Route path="/overview" element={<Overview />} />
            <Route path="/memories" element={<MemoryExplorer />} />
            <Route path="/graph" element={<MemoryGraph />} />
            <Route path="/conflicts" element={<ConflictCenter />} />
            <Route path="/timeline" element={<Timeline />} />
            <Route path="/chat" element={<Chat />} />
            <Route path="/add" element={<AddMemory />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="*" element={<Navigate to="/overview" replace />} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
