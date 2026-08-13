import {
  AlertTriangle,
  ArrowRight,
  BadgeDollarSign,
  Boxes,
  CheckCircle2,
  ClipboardCheck,
  FileStack,
  PackageCheck,
  RefreshCw,
  Warehouse,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { idempotencyKey, useShowra, type RawInquiry } from "./api";
import { Badge, Button, EmptyState, PageHeader } from "./components";
import { ownerProductIsReady } from "./owner-product-readiness";
import { Link } from "./router";

type CommandAction = {
  id: string;
  type:
    "APPROVAL" | "INQUIRY_OVERDUE" | "INQUIRY_UNASSIGNED" | "ORDER_EXCEPTION" | "INVENTORY_ALERT";
  severity: "CRITICAL" | "HIGH" | "MEDIUM";
  title: string;
  summary: string;
  amounts: Array<{ currency: string; value: string }>;
  owner: { id: string; name: string; email: string } | null;
  due_at: string | null;
  action_url: string;
  action_label: string;
};

type CommandCenter = {
  as_of?: string;
  range?: { from: string; to: string; timezone?: string };
  freshness?: { status: "LIVE" | "STALE"; checked_at: string };
  totals?: Partial<{
    pending_approvals: number;
    overdue_inquiries: number;
    unassigned_inquiries: number;
    exception_orders: number;
    open_inventory_alerts: number;
    new_inquiries: number;
    quotes_sent: number;
    orders_created: number;
    accepted_quote_amounts_by_currency: Record<string, string>;
  }>;
  action_items?: CommandAction[];
};

type InquiryAttention = {
  overdue: RawInquiry[];
  unassigned: RawInquiry[];
  due_today: RawInquiry[];
};

type OwnerSummary = {
  range: { from: string; to: string };
  metrics: {
    new_inquiries: number;
    outcomes: { won: number; lost: number };
    first_response: { on_time_rate: number | null };
  };
};

type OnboardingState = {
  is_complete: boolean;
  completed_steps: number;
  total_steps: number;
  steps: Array<{ key: string; actual_completed: boolean; resume_url?: string }>;
};

type OwnerInventoryAlert = {
  id: string;
  rule_name: string;
  sku: string | null;
  status: "OPEN" | "RESOLVED";
  opened_at: string;
  assigned_to_email: string | null;
  details: Record<string, unknown>;
};

type OwnerInventoryConnection = {
  status: "DRAFT" | "ACTIVE" | "PAUSED" | "ERROR";
  snapshot_count: number;
  last_success_at: string | null;
};

type ManagedInventoryStatus = {
  enabled: boolean;
  status: "NOT_ENABLED" | "READY" | "NEEDS_ATTENTION";
  connection_id: string | null;
  snapshot_count: number;
  mapped_sku_count: number;
  unmapped_sku_count: number;
  last_sync_at: string | null;
  last_success_at: string | null;
  error_summary: Record<string, unknown> | null;
  sync?: {
    status: string;
    received_rows: number;
    processed_rows: number;
    auto_mapped_skus: number;
    snapshot_count: number;
  };
};

type OwnerInventorySnapshot = {
  id: string;
  source_updated_at: string;
  external_sku_id: string;
  sku: string;
  warehouse_id: string;
  warehouse_name: string;
  location_id: string;
  location_name: string;
  on_hand_quantity: string;
  reserved_quantity: string;
  available_quantity: string;
  inventory_status: string;
};

type OwnerViewModel = {
  command: CommandCenter | null;
  pendingApprovals: number | null;
  overdueInquiries: number | null;
  unassignedInquiries: number | null;
  exceptionOrders: number | null;
  inventoryAlerts: number | null;
  newInquiries: number | null;
  quotesSent: number | null;
  ordersCreated: number | null;
  revenueByCurrency: Record<string, string> | null;
  actions: CommandAction[];
  onboarding: OnboardingState | null;
  partialFailure: boolean;
  decisionCount: number | null;
};

const emptyViewModel: OwnerViewModel = {
  command: null,
  pendingApprovals: null,
  overdueInquiries: null,
  unassignedInquiries: null,
  exceptionOrders: null,
  inventoryAlerts: null,
  newInquiries: null,
  quotesSent: null,
  ordersCreated: null,
  revenueByCurrency: null,
  actions: [],
  onboarding: null,
  partialFailure: false,
  decisionCount: null,
};

const settledValue = <T,>(result: PromiseSettledResult<T>): T | null =>
  result.status === "fulfilled" ? result.value : null;

const trustedInventoryConnection = (connections: OwnerInventoryConnection[] | null) =>
  connections
    ?.filter(
      (connection) =>
        connection.status === "ACTIVE" &&
        connection.snapshot_count > 0 &&
        Boolean(connection.last_success_at),
    )
    .sort((left, right) =>
      String(right.last_success_at).localeCompare(String(left.last_success_at)),
    )[0] || null;

const latestInventorySuccess = (connections: OwnerInventoryConnection[] | null) =>
  connections
    ?.filter((connection) => Boolean(connection.last_success_at))
    .sort((left, right) =>
      String(right.last_success_at).localeCompare(String(left.last_success_at)),
    )[0]?.last_success_at || null;

const safeNumber = (value: unknown, fallback = 0) => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
};

const moneyText = (amounts: Record<string, string> | null) => {
  if (!amounts) return "—";
  const entries = Object.entries(amounts);
  if (!entries.length) return "—";
  return entries
    .map(([currency, value]) =>
      new Intl.NumberFormat("zh-CN", {
        style: "currency",
        currency,
        maximumFractionDigits: 2,
      }).format(Number(value || 0)),
    )
    .join(" · ");
};

const technicalCopyPattern =
  /sandbox|mock|not_configured|api|webhook|token|secret|provider|connector|uuid|json|cohort|direct|accepted_quote_versions|hash|\b(?:sku|wms|erp|rfq|crm)\b/i;

const safeOwnerText = (value: string) =>
  technicalCopyPattern.test(value) ? "有一项系统事项需要管理员处理" : value;

function OwnerPanel({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <section className="panel owner-simple-panel">
      <header>
        <div>
          <h2>{title}</h2>
          {description && <p>{description}</p>}
        </div>
      </header>
      {children}
    </section>
  );
}

export function OwnerHomePage() {
  const ctx = useShowra();
  const [data, setData] = useState<OwnerViewModel>(emptyViewModel);
  const [loading, setLoading] = useState(true);

  const load = async () => {
    setLoading(true);
    const primary = await Promise.allSettled([
      ctx.api<CommandCenter>("/dashboard/owner-command-center"),
      ctx.api<OnboardingState>("/onboarding"),
      ctx.api<OwnerInventoryConnection[]>("/integrations"),
    ]);
    const command = settledValue(primary[0]);
    const onboarding = settledValue(primary[1]);
    const inventoryConnections = settledValue(primary[2]);
    if (command) {
      const totals = command.totals || {};
      const rawInventoryAlerts = safeNumber(totals.open_inventory_alerts);
      const inventoryAlerts =
        rawInventoryAlerts > 0 || trustedInventoryConnection(inventoryConnections)
          ? rawInventoryAlerts
          : null;
      setData({
        command,
        pendingApprovals: safeNumber(totals.pending_approvals),
        overdueInquiries: safeNumber(totals.overdue_inquiries),
        unassignedInquiries: safeNumber(totals.unassigned_inquiries),
        exceptionOrders: safeNumber(totals.exception_orders),
        inventoryAlerts,
        newInquiries: safeNumber(totals.new_inquiries),
        quotesSent: safeNumber(totals.quotes_sent),
        ordersCreated: safeNumber(totals.orders_created),
        revenueByCurrency: totals.accepted_quote_amounts_by_currency || {},
        actions: Array.isArray(command.action_items) ? command.action_items : [],
        onboarding,
        partialFailure: primary[2].status === "rejected",
        decisionCount:
          safeNumber(totals.pending_approvals) +
          safeNumber(totals.exception_orders) +
          rawInventoryAlerts +
          safeNumber(totals.overdue_inquiries) +
          safeNumber(totals.unassigned_inquiries),
      });
      setLoading(false);
      return;
    }
    const results = await Promise.allSettled([
      ctx.api<OwnerSummary>("/dashboard/owner-summary"),
      ctx.api<InquiryAttention>("/inquiries/attention"),
      ctx.api<{ results: unknown[] }>("/approvals?status=PENDING"),
      ctx.api<{
        results: Array<{
          order?: { status?: string };
          steps?: Array<{ status?: string }>;
        }>;
      }>("/orders"),
    ]);
    const summary = settledValue(results[0]);
    const attention = settledValue(results[1]);
    const approvals = settledValue(results[2]);
    const orders = settledValue(results[3]);
    const exceptionOrders =
      orders?.results.filter(
        (item) =>
          /FAILED|EXCEPTION|BLOCKED/.test(item.order?.status || "") ||
          item.steps?.some((step) => /FAILED|BLOCKED/.test(step.status || "")),
      ).length || 0;
    setData({
      command,
      pendingApprovals: approvals ? approvals.results.length : null,
      overdueInquiries: attention ? attention.overdue.length : null,
      unassignedInquiries: attention ? attention.unassigned.length : null,
      exceptionOrders: orders ? exceptionOrders : null,
      inventoryAlerts: null,
      newInquiries: summary ? summary.metrics.new_inquiries : null,
      quotesSent: null,
      ordersCreated: orders ? orders.results.length : null,
      revenueByCurrency: null,
      actions: [],
      onboarding,
      partialFailure: results.some((result) => result.status === "rejected"),
      decisionCount:
        approvals && attention && orders
          ? approvals.results.length +
            new Set([...attention.overdue, ...attention.unassigned].map((item) => item.id)).size +
            exceptionOrders
          : null,
    });
    setLoading(false);
  };

  useEffect(() => {
    void load();
  }, [ctx.organization?.id]);

  const decisionCount = data.decisionCount;
  const hasUnknownDecisions = [
    data.pendingApprovals,
    data.overdueInquiries,
    data.unassignedInquiries,
    data.exceptionOrders,
    data.inventoryAlerts,
  ].some((value) => value == null);
  const actionCards = [
    {
      label: "待审批报价",
      value: data.pendingApprovals,
      note: data.pendingApprovals == null ? "暂未更新" : "需要你决定是否放行",
      to: "/approvals",
      icon: BadgeDollarSign,
    },
    {
      label: "客户待跟进",
      value:
        data.overdueInquiries == null || data.unassignedInquiries == null
          ? null
          : data.overdueInquiries + data.unassignedInquiries,
      note:
        data.overdueInquiries == null || data.unassignedInquiries == null
          ? "暂未更新"
          : `逾期 ${data.overdueInquiries} · 未分配 ${data.unassignedInquiries}`,
      to: "/business",
      icon: ClipboardCheck,
    },
    {
      label: "订单异常",
      value: data.exceptionOrders,
      note: data.exceptionOrders == null ? "暂未更新" : "合同、收款或发货需关注",
      to: "/orders",
      icon: PackageCheck,
    },
    {
      label: "库存提醒",
      value: data.inventoryAlerts,
      note: data.inventoryAlerts == null ? "暂未更新" : "缺货或库存数据异常",
      to: "/inventory",
      icon: Warehouse,
    },
  ];

  return (
    <div className="owner-simple-page">
      <PageHeader
        eyebrow="今日待办"
        title={`你好，${ctx.me?.email.split("@")[0] || "老板"}`}
        description={
          loading
            ? "正在核对今天需要你决定的事项。"
            : decisionCount
              ? `今天有 ${decisionCount} 件事需要关注，先处理最上面的事项。`
              : hasUnknownDecisions
                ? "部分待办暂未更新，已读取的数据仍可正常处理。"
                : "今天没有紧急事项，可以查看本月经营结果。"
        }
        actions={
          <Button variant="secondary" disabled={loading} onClick={() => void load()}>
            <RefreshCw className={loading ? "spin" : ""} /> 刷新
          </Button>
        }
      />

      {data.partialFailure && (
        <p className="owner-simple-warning" role="alert">
          <AlertTriangle /> 部分数据暂未更新，已保留能正常读取的经营信息。
        </p>
      )}
      {!loading && !data.command && (
        <p className="owner-simple-note" role="status">
          综合汇总暂时不可用；下面标为“—”的数据尚未更新，其余数据来自兼容查询。
        </p>
      )}
      {data.command?.freshness?.status === "STALE" && (
        <p className="owner-simple-warning" role="status">
          <AlertTriangle /> 当前显示上次成功汇总的数据，系统正在继续更新。
        </p>
      )}

      <OwnerPanel title="今天需要你决定" description="已经按紧急程度排好顺序，先处理最上面的事项。">
        {loading ? (
          <p className="owner-simple-loading" role="status">
            正在汇总待办事项…
          </p>
        ) : decisionCount === 0 && !hasUnknownDecisions ? (
          <div className="owner-all-clear">
            <CheckCircle2 />
            <span>
              <strong>当前没有紧急事项</strong>
              <small>新问题出现后会集中显示在这里。</small>
            </span>
          </div>
        ) : data.actions.length === 0 ? (
          <div className="owner-decision-grid">
            {actionCards.map(({ label, value, note, to, icon: Icon }) => (
              <Link
                className={value ? "owner-decision-card needs-action" : "owner-decision-card"}
                to={to}
                key={label}
              >
                <Icon />
                <span>
                  <strong>{label}</strong>
                  <small>{note}</small>
                </span>
                <b>{value == null ? "—" : value}</b>
                <ArrowRight />
              </Link>
            ))}
          </div>
        ) : null}
        {data.actions.length > 0 && (
          <div className="owner-command-actions">
            {[...data.actions]
              .sort(
                (left, right) =>
                  ({ CRITICAL: 0, HIGH: 1, MEDIUM: 2 })[left.severity] -
                  { CRITICAL: 0, HIGH: 1, MEDIUM: 2 }[right.severity],
              )
              .slice(0, 5)
              .map((item) => (
                <Link to={item.action_url || "/"} key={`${item.type}-${item.id}`}>
                  <Badge tone={item.severity === "CRITICAL" ? "danger" : "warning"}>
                    {item.severity === "CRITICAL" ? "紧急" : "待处理"}
                  </Badge>
                  <span>
                    <strong>{safeOwnerText(item.title)}</strong>
                    <small>{safeOwnerText(item.summary)}</small>
                  </span>
                  <b>{safeOwnerText(item.action_label || "去处理")}</b>
                </Link>
              ))}
          </div>
        )}
        {decisionCount != null &&
          data.actions.length > 0 &&
          decisionCount > data.actions.length && (
            <p className="owner-simple-note">
              这里先显示最紧急的 {data.actions.length} 件，另外还有{" "}
              {decisionCount - data.actions.length}
              件可从上方分类入口继续查看。
            </p>
          )}
      </OwnerPanel>

      <OwnerPanel title="本月生意" description="金额只统计买家已接受的正式报价，并按币种分开。">
        <div className="owner-kpi-grid">
          <Link to="/business">
            <span>本月新询价</span>
            <strong>{loading || data.newInquiries == null ? "—" : data.newInquiries}</strong>
            <small>客户提交的真实采购需求</small>
          </Link>
          <Link to="/business">
            <span>已发送报价</span>
            <strong>{loading || data.quotesSent == null ? "—" : data.quotesSent}</strong>
            <small>正式发送给客户的报价</small>
          </Link>
          <Link to="/orders">
            <span>成交订单</span>
            <strong>{loading || data.ordersCreated == null ? "—" : data.ordersCreated}</strong>
            <small>买家接受后创建的订单</small>
          </Link>
          <Link to="/insights">
            <span>买家已接受报价额</span>
            <strong>{loading ? "—" : moneyText(data.revenueByCurrency)}</strong>
            <small>不同币种不合并</small>
          </Link>
        </div>
      </OwnerPanel>

      {data.onboarding && !data.onboarding.is_complete && (
        <details className="owner-onboarding-compact">
          <summary>
            首次设置还差 {data.onboarding.total_steps - data.onboarding.completed_steps} 步
          </summary>
          <p>补全企业资料、放入真实产品并发布第一份客户图册。</p>
          <Link className="button secondary" to="/settings">
            继续设置 <ArrowRight />
          </Link>
        </details>
      )}
    </div>
  );
}

function HubCard({
  icon: Icon,
  title,
  value,
  note,
  to,
  action,
}: {
  icon: typeof Boxes;
  title: string;
  value?: string | number;
  note: string;
  to: string;
  action: string;
}) {
  return (
    <Link className="owner-hub-card" to={to}>
      <Icon />
      <span>
        <strong>{title}</strong>
        <small>{note}</small>
      </span>
      {value !== undefined && <b>{value}</b>}
      <em>
        {action} <ArrowRight />
      </em>
    </Link>
  );
}

export function OwnerBusinessPage() {
  const ctx = useShowra();
  const submitted = ctx.inquiries.filter((item) => item.status === "SUBMITTED").length;
  return (
    <div className="owner-simple-page">
      <PageHeader
        eyebrow="客户与订单"
        title="客户、报价和订单"
        description="从客户询价到正式订单，按业务顺序查看。"
      />
      <div className="owner-hub-grid">
        <HubCard
          icon={ClipboardCheck}
          title="客户询价"
          value={submitted}
          note="查看待回复、逾期和未分配的客户"
          to="/inquiries"
          action="进入客户跟进"
        />
        <HubCard
          icon={BadgeDollarSign}
          title="待审批报价"
          note="只处理超过金额、折扣或毛利安全线的报价"
          to="/approvals"
          action="去审批"
        />
        <HubCard
          icon={PackageCheck}
          title="成交订单"
          note="查看客户已接受报价后的订单和发货进度"
          to="/orders"
          action="查看订单"
        />
      </div>
    </div>
  );
}

export function OwnerCatalogPage() {
  const ctx = useShowra();
  const publishedProducts = ctx.products.filter(ownerProductIsReady).length;
  const productsToOrganize = ctx.products.filter(
    (item) => (item.commercial_terms || {})._demo_data !== true && !ownerProductIsReady(item),
  ).length;
  const publishedPages = ctx.pages.filter((item) => item.status === "PUBLISHED").length;
  return (
    <div className="owner-simple-page">
      <PageHeader
        eyebrow="产品与图册"
        title="整理产品，发给客户"
        description="先把产品名称、说明和图片整理好，再用三步发一份客户图册。"
      />
      <div className="owner-hub-grid">
        <HubCard
          icon={Boxes}
          title="整理产品"
          value={productsToOrganize}
          note={`补齐产品说明和图片；已有 ${publishedProducts} 个可以发客户`}
          to="/products"
          action="开始整理"
        />
        <HubCard
          icon={FileStack}
          title="发新图册"
          note="选产品、写客户名称，生成可以直接发送的链接"
          to="/pages/new"
          action="三步发图册"
        />
        <HubCard
          icon={FileStack}
          title="已发图册"
          value={publishedPages}
          note="查看客户链接，或暂停、恢复已有图册"
          to="/pages"
          action="查看和分享"
        />
      </div>
    </div>
  );
}

export function OwnerInventoryPage() {
  const ctx = useShowra();
  const [inventory, setInventory] = useState<ManagedInventoryStatus | null>(null);
  const [snapshots, setSnapshots] = useState<OwnerInventorySnapshot[]>([]);
  const [alerts, setAlerts] = useState<OwnerInventoryAlert[]>([]);
  const [loading, setLoading] = useState(true);
  const [actionBusy, setActionBusy] = useState<"enable" | "sync" | "">("");
  const [error, setError] = useState("");
  const [errorAction, setErrorAction] = useState<"refresh" | "sync">("refresh");
  const [message, setMessage] = useState("");
  const canManage = ctx.organization?.role === "OWNER";
  const requestSequence = useRef(0);
  const activeOrganizationId = useRef(ctx.organization?.id);

  const load = async () => {
    const requestId = ++requestSequence.current;
    const organizationId = ctx.organization?.id;
    setLoading(true);
    setError("");
    setErrorAction("refresh");
    setInventory(null);
    setAlerts([]);
    setSnapshots([]);
    try {
      const status = await ctx.api<ManagedInventoryStatus>("/managed-inventory/status");
      if (requestId !== requestSequence.current || organizationId !== activeOrganizationId.current)
        return;
      setInventory(status);
      if (!status.connection_id) {
        return;
      }
      const connectionId = encodeURIComponent(status.connection_id);
      const details = await Promise.allSettled([
        ctx.api<OwnerInventoryAlert[]>(
          `/inventory-alerts?status=OPEN&connection_id=${connectionId}`,
        ),
        ctx.api<OwnerInventorySnapshot[]>(`/integrations/${connectionId}/inventory-snapshots`),
      ]);
      if (requestId !== requestSequence.current || organizationId !== activeOrganizationId.current)
        return;
      setAlerts(details[0].status === "fulfilled" ? details[0].value : []);
      setSnapshots(details[1].status === "fulfilled" ? details[1].value : []);
      if (details.some((result) => result.status === "rejected"))
        setError("部分库存明细暂时没有更新，请稍后刷新。上次成功数据仍会保留。");
    } catch {
      if (requestId !== requestSequence.current || organizationId !== activeOrganizationId.current)
        return;
      setInventory(null);
      setError("仓库状态暂时无法读取，请稍后重试。");
    } finally {
      if (requestId === requestSequence.current && organizationId === activeOrganizationId.current)
        setLoading(false);
    }
  };

  useEffect(() => {
    const organizationId = ctx.organization?.id;
    activeOrganizationId.current = organizationId;
    requestSequence.current += 1;
    setInventory(null);
    setAlerts([]);
    setSnapshots([]);
    setMessage("");
    setActionBusy("");
    setErrorAction("refresh");
    void load();
    return () => {
      requestSequence.current += 1;
      if (activeOrganizationId.current === organizationId) activeOrganizationId.current = undefined;
    };
  }, [ctx.organization?.id]);

  const runManagedAction = async (action: "enable" | "sync") => {
    if (!canManage) return;
    const organizationId = ctx.organization?.id;
    setActionBusy(action);
    setError("");
    setMessage("");
    try {
      const result = await ctx.api<ManagedInventoryStatus>(
        action === "enable" ? "/managed-inventory/enable" : "/managed-inventory/sync",
        {
          method: "POST",
          idempotencyKey: idempotencyKey(`managed-inventory-${action}`),
          body: "{}",
        },
      );
      if (organizationId !== activeOrganizationId.current) return;
      setInventory(result);
      await load();
      if (result.status === "NEEDS_ATTENTION") {
        setErrorAction("sync");
        setError(
          action === "enable"
            ? "仓库管理已启用，但第一次库存更新还没有完成。请点击“重试更新”。"
            : "这次库存没有更新成功，页面保留上次成功数据。请稍后重试更新。",
        );
      } else {
        const processed = result.sync?.processed_rows || 0;
        setMessage(
          action === "enable"
            ? `仓库管理已启用${processed ? `，已更新 ${processed} 条库存` : ""}。`
            : `库存已更新${processed ? `，本次处理 ${processed} 条` : ""}。`,
        );
      }
    } catch {
      if (organizationId !== activeOrganizationId.current) return;
      const actionError =
        action === "enable"
          ? "仓库管理暂时无法启用，请稍后重试。"
          : "库存暂时无法更新，上次成功数据仍会保留。请稍后重试。";
      await load();
      if (organizationId === activeOrganizationId.current) {
        setErrorAction(action === "sync" ? "sync" : "refresh");
        setError(actionError);
      }
    } finally {
      if (organizationId === activeOrganizationId.current) setActionBusy("");
    }
  };

  const statusTone =
    inventory?.status === "READY"
      ? "success"
      : inventory?.status === "NEEDS_ATTENTION"
        ? "warning"
        : "neutral";
  const statusLabel =
    inventory?.status === "READY"
      ? "运行正常"
      : inventory?.status === "NEEDS_ATTENTION"
        ? "需要更新"
        : "尚未启用";
  const latestSourceTime = snapshots
    .map((snapshot) => snapshot.source_updated_at)
    .filter(Boolean)
    .sort()
    .at(-1);

  return (
    <div className="owner-simple-page">
      <PageHeader
        eyebrow="仓库管理"
        title="库存"
        description="在这里启用仓库管理、更新库存，并查看各商品的在库与可用数量。"
        actions={
          <Button
            variant="secondary"
            disabled={loading || Boolean(actionBusy)}
            onClick={() => void load()}
          >
            <RefreshCw className={loading ? "spin" : ""} /> 刷新
          </Button>
        }
      />
      {message && (
        <p className="owner-inventory-feedback success" role="status" aria-live="polite">
          <CheckCircle2 /> {message}
        </p>
      )}
      {error && (
        <p className="owner-inventory-feedback warning" role="alert">
          <AlertTriangle /> <span>{error}</span>
          <Button
            variant="secondary"
            disabled={loading || Boolean(actionBusy)}
            onClick={() =>
              void (errorAction === "sync" && inventory?.status !== "NOT_ENABLED" && inventory
                ? runManagedAction("sync")
                : load())
            }
          >
            {errorAction === "sync" ? "重试更新" : "重试"}
          </Button>
        </p>
      )}

      <section className={`panel owner-inventory-hero ${statusTone}`}>
        {loading && !inventory ? (
          <p className="owner-simple-loading" role="status">
            正在读取仓库状态…
          </p>
        ) : (
          <>
            <div className="owner-inventory-hero-icon" aria-hidden="true">
              <Warehouse />
            </div>
            <div className="owner-inventory-hero-copy">
              <span>仓库管理</span>
              <h2>
                {inventory?.status === "READY"
                  ? "库存已接通"
                  : inventory?.status === "NEEDS_ATTENTION"
                    ? "库存需要更新"
                    : "一键启用仓库管理"}
              </h2>
              <p>
                {inventory?.status === "READY"
                  ? "库存已经可以使用。你可以随时点击“更新库存”获取最新数量。"
                  : inventory?.status === "NEEDS_ATTENTION"
                    ? "上次成功库存仍会保留；更新成功后会自动恢复正常。"
                    : "点击启用后，系统会自动接通仓库库存并完成第一次更新。"}
              </p>
            </div>
            <Badge tone={statusTone}>{statusLabel}</Badge>
            <div className="owner-inventory-hero-actions">
              {!inventory || inventory.status === "NOT_ENABLED" ? (
                canManage ? (
                  <Button
                    disabled={loading || Boolean(actionBusy)}
                    onClick={() => void runManagedAction("enable")}
                  >
                    {actionBusy === "enable" ? <RefreshCw className="spin" /> : <Warehouse />}
                    {actionBusy === "enable" ? "正在启用…" : "启用仓库管理"}
                  </Button>
                ) : (
                  <small>只有企业老板可以启用仓库管理。</small>
                )
              ) : (
                <Button
                  disabled={!canManage || loading || Boolean(actionBusy)}
                  onClick={() => void runManagedAction("sync")}
                >
                  <RefreshCw className={actionBusy === "sync" ? "spin" : ""} />
                  {actionBusy === "sync"
                    ? "正在更新…"
                    : inventory.status === "NEEDS_ATTENTION"
                      ? "重试更新"
                      : "更新库存"}
                </Button>
              )}
            </div>
          </>
        )}
      </section>

      {inventory && inventory.status !== "NOT_ENABLED" && (
        <>
          <div className="owner-inventory-summary" aria-label="库存概况">
            <article>
              <span>库存记录</span>
              <strong>{inventory.snapshot_count}</strong>
              <small>当前保存的库存明细</small>
            </article>
            <article>
              <span>已识别商品</span>
              <strong>{inventory.mapped_sku_count}</strong>
              <small>已关联到产品库</small>
            </article>
            <article>
              <span>最近更新</span>
              <strong>{ownerInventoryTime(inventory.last_success_at)}</strong>
              <small>{inventory.last_success_at ? "最后一次成功更新" : "等待第一次更新"}</small>
            </article>
          </div>

          {inventory.unmapped_sku_count > 0 && (
            <p className="owner-inventory-feedback warning" role="status">
              <AlertTriangle />有 {inventory.unmapped_sku_count}{" "}
              个仓库商品暂未关联到产品库，因此不会显示在客户页面。
            </p>
          )}

          <OwnerPanel
            title="当前库存"
            description={
              latestSourceTime
                ? `库存更新时间：${ownerInventoryTime(latestSourceTime)}`
                : "第一次更新完成后，这里会显示每个商品的库存数量。"
            }
          >
            {snapshots.length ? (
              <div className="owner-inventory-table-wrap">
                <table className="owner-inventory-table">
                  <thead>
                    <tr>
                      <th scope="col">商品编号</th>
                      <th scope="col">仓库 / 库位</th>
                      <th scope="col">在库</th>
                      <th scope="col">预留</th>
                      <th scope="col">可用</th>
                      <th scope="col">状态</th>
                      <th scope="col">更新时间</th>
                    </tr>
                  </thead>
                  <tbody>
                    {snapshots.map((snapshot) => (
                      <tr key={snapshot.id}>
                        <td data-label="商品编号">
                          <strong>{snapshot.sku || snapshot.external_sku_id}</strong>
                          {snapshot.sku && snapshot.sku !== snapshot.external_sku_id && (
                            <small>仓库编号：{snapshot.external_sku_id}</small>
                          )}
                        </td>
                        <td data-label="仓库 / 库位">
                          <strong>{snapshot.warehouse_name || "默认仓库"}</strong>
                          <small>{snapshot.location_name || "未指定库位"}</small>
                        </td>
                        <td data-label="在库" className="quantity">
                          {ownerInventoryQuantity(snapshot.on_hand_quantity)}
                        </td>
                        <td data-label="预留" className="quantity">
                          {ownerInventoryQuantity(snapshot.reserved_quantity)}
                        </td>
                        <td data-label="可用" className="quantity available">
                          {ownerInventoryQuantity(snapshot.available_quantity)}
                        </td>
                        <td data-label="状态">
                          <Badge tone={ownerInventoryStatusTone(snapshot.inventory_status)}>
                            {ownerInventoryStatusLabel(snapshot.inventory_status)}
                          </Badge>
                        </td>
                        <td data-label="更新时间">
                          <time dateTime={snapshot.source_updated_at}>
                            {ownerInventoryTime(snapshot.source_updated_at)}
                          </time>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                title="还没有库存数据"
                description="点击“更新库存”，系统会自动读取仓库中的商品和数量。"
              />
            )}
          </OwnerPanel>

          {alerts.length > 0 && (
            <OwnerPanel title={`库存提醒（${alerts.length}）`}>
              <div className="owner-inventory-alerts">
                {alerts.map((alert) => (
                  <article key={alert.id}>
                    <AlertTriangle />
                    <span>
                      <strong>{safeOwnerText(alert.rule_name || "库存需要关注")}</strong>
                      <small>
                        {alert.sku ? `商品编号 ${alert.sku} · ` : ""}
                        发现于 {ownerInventoryTime(alert.opened_at)}
                      </small>
                      <small>负责人：{alert.assigned_to_email || "等待分配"}</small>
                    </span>
                    <Badge tone="warning">待处理</Badge>
                  </article>
                ))}
              </div>
            </OwnerPanel>
          )}
        </>
      )}
    </div>
  );
}

function ownerInventoryTime(value: string | null) {
  if (!value) return "—";
  return new Date(value).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function ownerInventoryQuantity(value: string) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return value || "—";
  return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 4 }).format(parsed);
}

function ownerInventoryStatusLabel(value: string) {
  return (
    {
      IN_STOCK: "有货",
      LOW_STOCK: "库存较少",
      OUT_OF_STOCK: "缺货",
      BACKORDER: "可预订",
      UNKNOWN: "待确认",
    }[value] || "待确认"
  );
}

function ownerInventoryStatusTone(value: string): "success" | "warning" | "danger" | "neutral" {
  if (value === "IN_STOCK") return "success";
  if (["LOW_STOCK", "BACKORDER"].includes(value)) return "warning";
  if (value === "OUT_OF_STOCK") return "danger";
  return "neutral";
}

export function OwnerInsightsPage() {
  const ctx = useShowra();
  const [summary, setSummary] = useState<CommandCenter | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    void ctx
      .api<CommandCenter>("/dashboard/owner-command-center")
      .then(setSummary)
      .catch(() => setError("经营报表暂时加载失败，请稍后重试。"));
  }, [ctx.organization?.id]);
  const totals = summary?.totals;
  const rangeText = summary?.range
    ? `${new Date(summary.range.from).toLocaleDateString("zh-CN")}—${new Date(summary.range.to).toLocaleDateString("zh-CN")}`
    : "本月";
  return (
    <div className="owner-simple-page">
      <PageHeader
        eyebrow="经营报表"
        title="本月经营结果"
        description={`${rangeText}，金额按买家正式接受报价的时间统计。`}
      />
      {error && (
        <p className="owner-simple-warning" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      <div className="owner-kpi-grid owner-report-grid">
        <Link to="/business">
          <span>本月新询价</span>
          <strong>{totals?.new_inquiries ?? "—"}</strong>
          <small>真实采购需求</small>
        </Link>
        <Link to="/business">
          <span>已发送报价</span>
          <strong>{totals?.quotes_sent ?? "—"}</strong>
          <small>正式发送给客户的报价</small>
        </Link>
        <Link to="/orders">
          <span>成交订单</span>
          <strong>{totals?.orders_created ?? "—"}</strong>
          <small>客户接受后创建的订单</small>
        </Link>
        <Link to="/orders">
          <span>买家已接受报价额</span>
          <strong>{moneyText(totals?.accepted_quote_amounts_by_currency || null)}</strong>
          <small>不同币种不合并</small>
        </Link>
      </div>
      <p className="owner-simple-note">
        需要按来源、负责人或活动核对时，可从头像菜单进入高级经营分析。
      </p>
    </div>
  );
}
