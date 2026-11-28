import { useCallback, useEffect, useState } from "react";
import {
  getSession,
  signIn,
  signOut,
  runEngine,
  type Session,
} from "./tanchi-client";
import PipelinePage from "./pages/PipelinePage";
import LeadPage from "./pages/LeadPage";
import MessagesPage from "./pages/MessagesPage";
import SettingsPage from "./pages/SettingsPage";

type AuthState =
  | { kind: "loading" }
  | { kind: "anon"; message?: string }
  | { kind: "authed"; session: Session };

type Route =
  | { page: "pipeline" }
  | { page: "lead"; id: string }
  | { page: "messages" }
  | { page: "settings" };

function routeFromHash(): Route {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const [head, ...rest] = hash.split("/");
  if (head === "lead" && rest[0]) return { page: "lead", id: rest[0] };
  if (head === "messages") return { page: "messages" };
  if (head === "settings") return { page: "settings" };
  return { page: "pipeline" };
}

function testFactoryDefaults(): { email: string; password: string } {
  const email = import.meta.env.VITE_GROWTH_TEST_FACTORY_EMAIL ?? "";
  const password = import.meta.env.VITE_GROWTH_TEST_FACTORY_PASSWORD ?? "";
  if (email && password) return { email, password };
  return { email: "demo@showra.local", password: "showra-demo-2026" };
}

function unifiedRegistrationUrl(): string {
  const base =
    import.meta.env.VITE_SHOWRA_SIGNUP_URL ?? "https://tanchi.yisuitec.com/sign-up";
  const url = new URL(base, window.location.origin);
  url.searchParams.set("return_to", "growth");
  return url.toString();
}

function registrationReturnState(): { email: string; message?: string } {
  const params = new URLSearchParams(window.location.search);
  if (params.get("registered") !== "1") return { email: "" };
  return {
    email: params.get("email") ?? "",
    message: "统一账号已创建，正在进入 Showra 获客。",
  };
}

function useHashRoute(): Route {
  const [route, setRoute] = useState<Route>(routeFromHash);
  useEffect(() => {
    const onChange = () => setRoute(routeFromHash());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return route;
}

function LoginPage({
  message,
  onLogin,
}: {
  message?: string;
  onLogin: (email: string, password: string) => Promise<void>;
}) {
  const registration = registrationReturnState();
  const [email, setEmail] = useState(registration.email);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [demoStatus, setDemoStatus] = useState<string | null>(null);

  const fillDemo = () => {
    const defaults = testFactoryDefaults();
    setEmail(defaults.email);
    setPassword(defaults.password);
    setError(null);
    setDemoStatus("已填入演示账号");
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await onLogin(email.trim(), password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败，请重试。");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="auth-shell">
      <form className="auth-card" onSubmit={submit}>
        <div className="brand">
          <strong>Showra 获客</strong>
          <small>自动发现企业、研究、起草外联</small>
        </div>
        {(message || registration.message) && (
          <p className="notice" role="status">
            {message || registration.message}
          </p>
        )}
        <label>
          邮箱
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="username"
            required
          />
        </label>
        <label>
          密码
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            required
          />
        </label>
        {error && <p className="error">{error}</p>}
        <button type="submit" disabled={busy} className="primary">
          {busy ? "登录中…" : "登录"}
        </button>
        <button type="button" className="secondary" onClick={fillDemo} disabled={busy}>
          填入演示账号
        </button>
        {demoStatus && <p className="muted">{demoStatus}</p>}
        <p className="auth-register">
          还没有账号？ <a href={unifiedRegistrationUrl()}>创建统一账号</a>
        </p>
      </form>
    </main>
  );
}

function Shell({
  session,
  route,
  onLogout,
  onRunEngine,
}: {
  session: Session;
  route: Route;
  onLogout: () => void;
  onRunEngine: () => Promise<unknown>;
}) {
  const [running, setRunning] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const run = async () => {
    setRunning(true);
    setNotice(null);
    try {
      await onRunEngine();
      setNotice("已提交，正在后台运行。稍后刷新企业列表查看。");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "运行失败。");
    } finally {
      setRunning(false);
    }
  };

  const email = session.user.email;

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <strong>Showra 获客</strong>
        </div>
        <nav>
          <a className={route.page === "pipeline" ? "active" : ""} href="#/">
            企业
          </a>
          <a className={route.page === "messages" ? "active" : ""} href="#/messages">
            草稿
          </a>
          <a className={route.page === "settings" ? "active" : ""} href="#/settings">
            设置
          </a>
        </nav>
        <div className="sidebar-foot">
          <button className="primary block" onClick={run} disabled={running}>
            {running ? "运行中…" : "立即运行"}
          </button>
          <span className="muted">{email}</span>
          <button className="link" onClick={onLogout}>
            退出
          </button>
        </div>
      </aside>

      <main className="main">
        {notice && <p className="notice">{notice}</p>}
        {route.page === "pipeline" && <PipelinePage />}
        {route.page === "lead" && <LeadPage id={route.id} />}
        {route.page === "messages" && <MessagesPage />}
        {route.page === "settings" && <SettingsPage />}
      </main>
    </div>
  );
}

export default function App() {
  const [auth, setAuth] = useState<AuthState>({ kind: "loading" });
  const route = useHashRoute();

  const refresh = useCallback(async () => {
    try {
      const session = await getSession();
      setAuth(session === null ? { kind: "anon" } : { kind: "authed", session });
    } catch {
      setAuth({ kind: "anon", message: "无法连接服务，请确认网络后重试。" });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const handleLogin = useCallback(
    async (email: string, password: string) => {
      await signIn(email, password);
      const session = await getSession();
      if (session === null) throw new Error("登录未生效，请重试。");
      setAuth({ kind: "authed", session });
    },
    [],
  );

  const handleLogout = useCallback(async () => {
    await signOut();
    setAuth({ kind: "anon" });
  }, []);

  if (auth.kind === "loading") {
    return <div className="loading">加载中…</div>;
  }

  if (auth.kind === "anon") {
    return <LoginPage message={auth.message} onLogin={handleLogin} />;
  }

  return (
    <Shell
      session={auth.session}
      route={route}
      onLogout={handleLogout}
      onRunEngine={runEngine}
    />
  );
}
