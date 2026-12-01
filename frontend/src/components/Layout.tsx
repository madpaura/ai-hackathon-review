import { NavLink, Outlet } from "react-router-dom";
import { canReview, isAdmin, useAuth } from "../auth";

const NAV = [
  { to: "/", label: "Dashboard", icon: "◧", end: true },
  { to: "/ideas", label: "Shortlisting", icon: "☰", hint: "Phase 1" },
  { to: "/final", label: "Final Round", icon: "★", hint: "Phase 2" },
  { to: "/insights", label: "Insights", icon: "◔" },
  { to: "/compare", label: "Compare", icon: "⇆" },
  { to: "/prompts", label: "Prompt Studio", icon: "✎" },
  { to: "/runs", label: "Scoring Runs", icon: "⟳" },
  { to: "/external", label: "External Reviews", icon: "⇄" },
  { to: "/outbox", label: "Email Outbox", icon: "✉", ops: true },
  { to: "/import", label: "Import", icon: "⇪", ops: true },
  { to: "/jobs", label: "Jobs", icon: "≡", ops: true },
  { to: "/admin", label: "Admin", icon: "⚙", admin: true },
  { to: "/audit", label: "Audit Log", icon: "⏱" },
];

export default function Layout() {
  const { user, logout } = useAuth();
  return (
    <div className="flex h-full">
      <aside className="w-56 shrink-0 border-r border-line bg-white flex flex-col">
        <div className="px-4 py-4 border-b border-line">
          <div className="text-[15px] font-semibold leading-tight">Hackathon Review</div>
          <div className="text-xs text-muted">AI-assisted panel workspace</div>
        </div>
        <nav className="flex-1 p-2 space-y-0.5">
          {NAV.filter((n) => ("admin" in n && n.admin ? isAdmin(user) : "ops" in n && n.ops ? canReview(user) : true)).map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end}
              className={({ isActive }) => `flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm ${isActive ? "bg-brand-50 text-brand-700 font-semibold" : "text-slate-600 hover:bg-slate-50"}`}>
              <span className="w-4 text-center opacity-70">{n.icon}</span>
              <span className="flex-1">{n.label}</span>
              {n.hint && <span className="text-[10px] text-muted">{n.hint}</span>}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-line p-3 text-xs">
          <div className="font-semibold text-sm">{user?.full_name || user?.username}</div>
          <div className="text-muted mb-2 capitalize">{user?.role}</div>
          <button className="btn-ghost w-full justify-center" onClick={logout}>Sign out</button>
        </div>
      </aside>
      <main className="flex-1 min-w-0 overflow-auto"><Outlet /></main>
    </div>
  );
}
