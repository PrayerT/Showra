import type { LucideIcon } from "lucide-react";
import {
  Bell,
  BadgeDollarSign,
  Boxes,
  BriefcaseBusiness,
  ChevronDown,
  CircleGauge,
  ChartNoAxesCombined,
  FileStack,
  HelpCircle,
  Plug,
  ListTodo,
  LogOut,
  Menu,
  MessageSquareText,
  PackageCheck,
  Search,
  Send,
  Settings,
  ShieldAlert,
  Sparkles,
  X,
  Warehouse,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, navigate } from "./router";
import { useShowra } from "./api";
import { canAccessSupplierPath, canAdministerOrganization } from "./permissions";

const supplierNav = [
  ["概览", "/", CircleGauge],
  ["来源效果", "/attribution", ChartNoAxesCombined],
  ["产品资产", "/products", Boxes],
  ["导入与库存", "/integrations", Plug],
  ["渠道中心", "/channels", Send],
  ["销售页面", "/pages", FileStack],
  ["询价与线索", "/inquiries", MessageSquareText],
  ["报价审批", "/approvals", BadgeDollarSign],
  ["订单履约", "/orders", PackageCheck],
  ["任务中心", "/jobs", ListTodo],
] as const;

const ownerNav = [
  ["今日待办", "/", CircleGauge],
  ["客户与订单", "/business", BriefcaseBusiness],
  ["产品与图册", "/catalog", FileStack],
  ["库存", "/inventory", Warehouse],
  ["经营报表", "/insights", ChartNoAxesCombined],
] as const;

const ownerNotificationTypes = new Set([
  "NEW_INQUIRY",
  "HIGH_INTENT",
  "IMPORTANT_DOWNLOAD",
  "INVENTORY_ALERT",
]);

const technicalNotificationPattern =
  /sandbox|mock|not_configured|api|webhook|token|secret|provider|connector|uuid|json|cohort|direct|accepted_quote_versions|hash|任务中心|生成任务|采集任务|数据采集|\b(?:sku|wms|erp|rfq|crm)\b|\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b/i;

export function AppShell({ path, children }: { path: string; children: ReactNode }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [notificationsOpen, setNotificationsOpen] = useState(false);
  const [search, setSearch] = useState("");
  const ctx = useShowra();
  const owner = ctx.organization?.role === "OWNER";
  const notifications = owner
    ? ctx.notifications.filter(
        (item) =>
          ownerNotificationTypes.has(String(item.type || "")) &&
          !technicalNotificationPattern.test(`${String(item.title)} ${String(item.message)}`),
      )
    : ctx.notifications;
  const unread = notifications.filter((item) => !item.read_at);
  const operator = path.startsWith("/ops");
  const nav = operator
    ? ([
        ["异常任务", "/ops/exceptions", ShieldAlert],
        [
          "模型运行",
          ctx.modelRuns[0] ? `/ops/runs/${ctx.modelRuns[0].id}` : "/ops/exceptions",
          Sparkles,
        ],
        ["成本与配置", "/ops/costs", CircleGauge],
      ] as const)
    : owner
      ? ownerNav
      : supplierNav.filter(([, href]) => canAccessSupplierPath(ctx.organization?.role, href));
  useEffect(() => {
    setMenuOpen(false);
    setNotificationsOpen(false);
    document.querySelector<HTMLDetailsElement>(".owner-account-menu")?.removeAttribute("open");
    window.requestAnimationFrame(() =>
      document.getElementById("main-content")?.focus({ preventScroll: true }),
    );
  }, [path]);
  useEffect(() => {
    const closeTransientMenus = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setMenuOpen(false);
      setNotificationsOpen(false);
      document.querySelector<HTMLDetailsElement>(".owner-account-menu")?.removeAttribute("open");
    };
    document.addEventListener("keydown", closeTransientMenus);
    return () => document.removeEventListener("keydown", closeTransientMenus);
  }, []);
  return (
    <div className={`app-shell ${operator ? "operator-shell" : ""}`}>
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>
      <aside className={`sidebar ${menuOpen ? "open" : ""}`}>
        <div className="brand-row">
          <Link to="/" className="brand">
            <span className="brand-mark">S</span>
            <span>Showra</span>
          </Link>
          <button
            className="icon-button close-menu"
            onClick={() => setMenuOpen(false)}
            aria-label="关闭菜单"
          >
            <X size={20} />
          </button>
        </div>
        <button
          className="workspace-switcher"
          onClick={() => {
            if (ctx.organizations.length < 2) return;
            const index = ctx.organizations.findIndex((item) => item.id === ctx.organization?.id);
            const next = ctx.organizations[(index + 1) % ctx.organizations.length];
            void ctx.selectOrganization(next.id);
          }}
        >
          <span className="avatar">
            {(ctx.organization?.name || "S").slice(0, 2).toUpperCase()}
          </span>
          <span>
            <strong>{operator ? "Showra Platform" : ctx.organization?.name || "工作空间"}</strong>
            <small>
              {operator ? "平台运营中心" : owner ? "老板简洁工作台" : "仓库产品资产工作台"}
            </small>
          </span>
          <ChevronDown size={16} />
        </button>
        <nav className="side-nav" aria-label="主导航">
          {nav.map(([label, href, Icon]) => {
            const active = owner ? isOwnerActive(path, href) : isActive(path, href);
            return (
              <Link
                key={href}
                to={href}
                className={active ? "active" : ""}
                ariaCurrent={active ? "page" : undefined}
              >
                <Icon size={18} />
                <span>{label}</span>
                {label === "询价与线索" &&
                  ctx.inquiries.filter((item) => item.status === "SUBMITTED").length > 0 && (
                    <b>{ctx.inquiries.filter((item) => item.status === "SUBMITTED").length}</b>
                  )}
              </Link>
            );
          })}
        </nav>
        <div className="sidebar-bottom">
          {!operator && !owner && canAdministerOrganization(ctx.organization?.role) && (
            <Link to="/settings" className={path === "/settings" ? "active" : ""}>
              <Settings size={18} />
              <span>企业设置</span>
            </Link>
          )}
          {(operator || ctx.organizations.some((item) => item.role === "PLATFORM_OPERATOR")) && (
            <button
              onClick={() => {
                const target = ctx.organizations.find((item) =>
                  operator ? item.role !== "PLATFORM_OPERATOR" : item.role === "PLATFORM_OPERATOR",
                );
                if (target)
                  void ctx
                    .selectOrganization(target.id)
                    .then(() => navigate(operator ? "/" : "/ops/exceptions"));
              }}
            >
              <ShieldAlert size={18} />
              <span>{operator ? "返回供应商端" : "平台运营端"}</span>
            </button>
          )}
          {!owner && (
            <a href="mailto:support@showra.ai">
              <HelpCircle size={18} />
              <span>帮助与反馈</span>
            </a>
          )}
          {!owner && (
            <button
              onClick={() => {
                ctx.logout();
                navigate("/login");
              }}
            >
              <LogOut size={18} />
              <span>退出登录</span>
            </button>
          )}
        </div>
      </aside>
      <div className="main-area">
        <header className="topbar">
          <button
            className="mobile-menu"
            onClick={() => setMenuOpen(true)}
            aria-label="打开菜单"
            aria-expanded={menuOpen}
          >
            <Menu size={20} />
          </button>
          {!operator && ctx.organization?.role !== "SALES" && (
            <div className="global-search">
              <Search size={17} />
              <input
                aria-label="全局搜索"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && search.trim())
                    navigate(`/products?q=${encodeURIComponent(search.trim())}`);
                }}
                placeholder={owner ? "搜索产品名称或型号…" : "搜索产品名称、型号或 SKU…"}
              />
              <kbd>↵</kbd>
            </div>
          )}
          <div className="top-actions">
            <button
              className="icon-button"
              aria-label={`通知，${unread.length} 条未读`}
              onClick={() => setNotificationsOpen((value) => !value)}
              aria-expanded={notificationsOpen}
            >
              <Bell size={19} />
              {unread.length > 0 && <i />}
            </button>
            {owner ? (
              <details className="owner-account-menu">
                <summary aria-label="打开头像与管理菜单">
                  <span className="user-avatar">
                    {(ctx.me?.email || "S").slice(0, 2).toUpperCase()}
                  </span>
                  <span className="user-name">
                    {ctx.me?.email || "Showra 用户"}
                    <small>老板</small>
                  </span>
                  <ChevronDown />
                </summary>
                <div>
                  <strong>更多管理</strong>
                  <Link to="/settings">
                    <Settings />
                    企业设置
                  </Link>
                  <Link to="/integrations">
                    <Plug />
                    系统接入
                  </Link>
                  <Link to="/jobs">
                    <ListTodo />
                    任务日志
                  </Link>
                  <Link to="/channels">
                    <Send />
                    渠道管理
                  </Link>
                  <Link to="/attribution">
                    <ChartNoAxesCombined />
                    高级经营分析
                  </Link>
                  <a href="mailto:support@showra.ai">
                    <HelpCircle />
                    帮助与反馈
                  </a>
                  <button
                    onClick={() => {
                      ctx.logout();
                      navigate("/login");
                    }}
                  >
                    <LogOut />
                    退出登录
                  </button>
                </div>
              </details>
            ) : (
              <>
                <span className="user-avatar">
                  {(ctx.me?.email || "S").slice(0, 2).toUpperCase()}
                </span>
                <span className="user-name">
                  {ctx.me?.email || "Showra 用户"} <small>{ctx.organization?.role || "成员"}</small>
                </span>
              </>
            )}
          </div>
          <div
            className={`notification-popover ${notificationsOpen ? "open" : ""}`}
            aria-hidden={!notificationsOpen}
          >
            <strong className="notification-title">通知</strong>
            {notifications.length ? (
              notifications.slice(0, 8).map((item) => (
                <button
                  key={String(item.id)}
                  onClick={() =>
                    void ctx
                      .api(`/notifications/${item.id}/read`, {
                        method: "POST",
                        body: "{}",
                      })
                      .then(ctx.refresh)
                  }
                >
                  <strong>{String(item.title)}</strong>
                  <small>{String(item.message)}</small>
                </button>
              ))
            ) : (
              <p>暂无通知</p>
            )}
          </div>
        </header>
        <main className="content" id="main-content" tabIndex={-1}>
          {children}
        </main>
      </div>
      <button
        className={`scrim ${menuOpen ? "open" : ""}`}
        onClick={() => setMenuOpen(false)}
        aria-label="关闭菜单遮罩"
        aria-hidden={!menuOpen}
        tabIndex={menuOpen ? 0 : -1}
      />
    </div>
  );
}

function isActive(path: string, href: string) {
  return href === "/" ? path === "/" : path.startsWith(href);
}

function isOwnerActive(path: string, href: string) {
  if (href === "/") return path === "/";
  if (href === "/business")
    return (
      path === href ||
      path.startsWith("/inquiries") ||
      path.startsWith("/approvals") ||
      path.startsWith("/orders")
    );
  if (href === "/catalog")
    return path === href || path.startsWith("/products") || path.startsWith("/pages");
  if (href === "/inventory") return path === href;
  if (href === "/insights") return path === href;
  return false;
}

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div>
        {eyebrow && <p className="eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="header-actions">{actions}</div>}
    </div>
  );
}

export function Button({
  children,
  variant = "primary",
  onClick,
  type = "button",
  disabled,
  title,
  "aria-describedby": ariaDescribedBy,
}: {
  children: ReactNode;
  variant?: "primary" | "secondary" | "ghost" | "danger";
  onClick?: () => void;
  type?: "button" | "submit";
  disabled?: boolean;
  title?: string;
  "aria-describedby"?: string;
}) {
  return (
    <button
      type={type}
      disabled={disabled}
      className={`button ${variant}`}
      onClick={onClick}
      title={title}
      aria-describedby={ariaDescribedBy}
    >
      {children}
    </button>
  );
}

export function Badge({ children, tone }: { children: ReactNode; tone?: string }) {
  return <span className={`badge ${tone || toneFor(String(children))}`}>{children}</span>;
}
function toneFor(value: string) {
  if (/已发布|已完成|高|正常|通过/.test(value)) return "success";
  if (/可发布|报价|处理中/.test(value)) return "info";
  if (/失败|异常|阻断/.test(value)) return "danger";
  if (/补充|重试|中/.test(value)) return "warning";
  return "neutral";
}

export function Progress({ value }: { value: number }) {
  return (
    <span className="progress">
      <i>
        <span
          style={{
            transform: `scaleX(${Math.max(0, Math.min(100, value)) / 100})`,
          }}
        />
      </i>
      <b>{value}%</b>
    </span>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <span className="empty-icon">
        <Boxes />
      </span>
      <h3>{title}</h3>
      <p>{description}</p>
      {action}
    </div>
  );
}

export function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  const [closing, setClosing] = useState(false);
  const closeTimer = useRef<number | undefined>(undefined);
  const modalRef = useRef<HTMLElement>(null);
  const closingRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const requestClose = () => {
    if (closingRef.current) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      onCloseRef.current();
      return;
    }
    closingRef.current = true;
    setClosing(true);
    closeTimer.current = window.setTimeout(() => onCloseRef.current(), 220);
  };
  useEffect(() => {
    const previouslyFocused =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const modal = modalRef.current;
    const focusableSelector =
      'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    const focusables = () =>
      Array.from(modal?.querySelectorAll<HTMLElement>(focusableSelector) || []);
    (focusables()[0] || modal)?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        requestClose();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusables();
      if (!items.length) {
        event.preventDefault();
        modal?.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      if (closeTimer.current) window.clearTimeout(closeTimer.current);
      previouslyFocused?.focus();
    };
  }, []);
  return (
    <div
      className={`modal-layer ${closing ? "closing" : ""}`}
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <button className="modal-scrim" onClick={requestClose} aria-label="关闭弹窗" />
      <section className="modal" ref={modalRef} tabIndex={-1}>
        <header>
          <h2>{title}</h2>
          <button className="icon-button" onClick={requestClose} aria-label="关闭">
            <X />
          </button>
        </header>
        {children}
      </section>
    </div>
  );
}

export function RecordProductModal({
  onClose,
  onCreate,
}: {
  onClose: () => void;
  onCreate?: () => void;
}) {
  return (
    <Modal title="录入新产品" onClose={onClose}>
      <p className="muted">
        当前网页端会创建一个空产品草稿；照片、视频与语音请在已登录同一工作空间的 iPhone App
        中完成采集。
      </p>
      <Button onClick={onCreate || (() => navigate("/products"))}>创建产品草稿</Button>
    </Modal>
  );
}
