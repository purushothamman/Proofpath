import { AuthProvider, useAuth } from "./auth/AuthContext";
import { AdminConsole } from "./views/AdminConsole";
import { LoginView } from "./views/LoginView";
import { OfficerConsole } from "./views/OfficerConsole";
import { PublicVerifyView } from "./views/PublicVerifyView";
import { StudentPortal } from "./views/StudentPortal";

function Shell() {
  const { me, logout } = useAuth();

  if (!me) {
    return <LoginView />;
  }

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-3">
          <div>
            <span className="text-base font-semibold text-slate-900">ProofPath</span>
            <span className="ml-2 text-xs text-slate-500">
              {me.tenant_name} · {me.full_name} ({me.role})
            </span>
          </div>
          <button
            type="button"
            onClick={logout}
            className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            Logout
          </button>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-4 py-6">
        {me.role === "student" && <StudentPortal />}
        {me.role === "placement_officer" && <OfficerConsole />}
        {me.role === "admin" && <AdminConsole />}
      </main>
    </div>
  );
}

export function App() {
  const verifyMatch = /^\/verify\/([A-Za-z0-9_-]+)\/?$/.exec(window.location.pathname);
  if (verifyMatch) {
    return <PublicVerifyView shareToken={verifyMatch[1]} />;
  }
  return (
    <AuthProvider>
      <Shell />
    </AuthProvider>
  );
}
