import {
  createElement,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type FormEvent,
  type ReactNode,
  type SetStateAction,
} from "react";
import { QRCodeSVG } from "qrcode.react";
import {
  AlertTriangle,
  Archive,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Columns3,
  Copy,
  Database,
  Download,
  ExternalLink,
  Eye,
  Factory,
  FileCheck2,
  FileImage,
  FileDown,
  FileUp,
  Filter,
  Globe2,
  Info,
  Images,
  Link2,
  LoaderCircle,
  Mail,
  MessageCircle,
  Monitor,
  MoreHorizontal,
  PackageCheck,
  PauseCircle,
  PencilLine,
  Pin,
  PlayCircle,
  Phone,
  Plus,
  QrCode,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Send,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Smartphone,
  Upload,
  UserCheck,
  UserRound,
  WandSparkles,
  XCircle,
} from "lucide-react";
import {
  Badge,
  Button,
  EmptyState,
  Modal,
  PageHeader,
  Progress,
  RecordProductModal,
} from "./components";
import { Link, navigate } from "./router";
import {
  assetBlob,
  ApiError,
  downloadApiFile,
  idempotencyKey,
  registerPersonalAgent,
  useShowra,
  type RawInquiry,
  type RawJob,
  type RawPage,
  type RawProduct,
  type RawRun,
  type FactField,
  type DynamicColumn,
  type ProductTableSchema,
  type Organization,
} from "./api";
import { canAdministerOrganization, canEditProducts, canManageSales } from "./permissions";
import { InquiryTransactionWorkspace, TransactionProviderPanel } from "./transaction-ui";

type Product = {
  id: string;
  name: string;
  model: string;
  category: string;
  status: "草稿" | "可发布" | "需处理" | "处理中" | "已发布" | "已暂停" | "已归档";
  completeness: number;
  mode: string;
  updated: string;
  tone: string;
  asset?: RawProduct["assets"][number];
  source: RawProduct;
};

const productStatus: Record<string, Product["status"]> = {
  NEEDS_REVIEW: "可发布",
  NEEDS_INPUT: "需处理",
  PROCESSING: "处理中",
  ACTIVE: "已发布",
  DRAFT: "草稿",
  PAUSED: "已暂停",
  ARCHIVED: "已归档",
};
const inquiryStatus: Record<string, string> = {
  SUBMITTED: "新询价",
  ACKNOWLEDGED: "待跟进",
  QUOTING: "报价中",
  NEGOTIATING: "洽谈中",
  WON: "已成交",
  LOST: "已流失",
  SPAM: "垃圾信息",
};
const jobStatus: Record<string, string> = {
  QUEUED: "等待重试",
  RUNNING: "处理中",
  SUCCEEDED: "已完成",
  FAILED_RETRYABLE: "等待重试",
  FAILED_FINAL: "需要处理",
  CANCELED: "已取消",
};
const tones = ["teal", "amber", "blue", "slate", "green"];
const commercialFactFields = [
  ["price", "参考价格", "number"],
  ["price_min", "最低参考价", "number"],
  ["price_max", "最高参考价", "number"],
  ["moq", "最小起订量", "number"],
  ["lead_time_days", "交付周期（天）", "number"],
  ["trade_terms", "贸易条款", "text"],
  ["certifications", "认证信息", "list"],
  ["selling_points", "销售卖点", "list"],
] as const;
type CommercialFactKey = (typeof commercialFactFields)[number][0];
const highRiskAttributeMarkers = [
  "price",
  "moq",
  "lead_time",
  "dimension",
  "length",
  "width",
  "height",
  "size",
  "certification",
  "价格",
  "起订",
  "交期",
  "尺寸",
  "长度",
  "宽度",
  "高度",
  "认证",
];
const SHOWROOM_BASE =
  import.meta.env.VITE_SHOWROOM_BASE_URL ||
  `${window.location.protocol}//${window.location.hostname}:3000`;
function formatResponseHours(value: number) {
  return value < 24 ? `预计 ${value} 小时内回复` : `预计约 ${Math.ceil(value / 24)} 天内回复`;
}
function uiProduct(p: RawProduct, index = 0): Product {
  return {
    id: p.id,
    name: p.name?.value || "未命名产品",
    model: p.model_number?.value || "型号待确认",
    category: p.category?.display_name || "待归类",
    status: productNeedsAttention(p) ? "需处理" : productStatus[p.status] || "处理中",
    completeness: Number(p.completeness?.total_score || 0),
    mode: p.capture_profile === "QUALITY" ? "精细" : "快速",
    updated: new Date(p.updated_at).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }),
    tone: tones[index % tones.length],
    asset: p.assets.find((asset) => asset.mime_type.startsWith("image/")),
    source: p,
  };
}

function productNeedsAttention(product: RawProduct) {
  const riskStatus = String(product.completeness?.risk_status || "");
  const missingIdentity =
    !String(product.name?.value || "").trim() &&
    !["DRAFT", "PROCESSING", "ARCHIVED"].includes(product.status);
  return (
    ["ATTENTION", "CRITICAL"].includes(riskStatus) ||
    product.status === "NEEDS_INPUT" ||
    missingIdentity
  );
}
function serverPublishBlockers(product: RawProduct) {
  const completeness = product.completeness || {};
  const candidates = [
    completeness.publish_blockers,
    completeness.blockers,
    completeness.blocking_reasons,
  ];
  return candidates
    .flatMap((value) => (Array.isArray(value) ? value : value ? [value] : []))
    .map((value) => {
      if (typeof value === "string") return value;
      if (value && typeof value === "object") {
        const item = value as Record<string, unknown>;
        return String(item.message || item.reason || item.label || item.code || "");
      }
      return String(value || "");
    })
    .filter(Boolean);
}
function productContractBlockers(product: RawProduct) {
  const confirmedCommercialFields = new Set(
    Array.isArray(product.commercial_terms?._confirmed_fields)
      ? product.commercial_terms._confirmed_fields.map(String)
      : [],
  );
  return [
    !String(product.name.value || "").trim()
      ? "商品名称不能为空。"
      : product.name.confirmation_status !== "confirmed"
        ? "商品名称尚未人工确认。"
        : "",
    String(product.model_number.value || "").trim() &&
    product.model_number.confirmation_status !== "confirmed"
      ? "产品型号尚未人工确认。"
      : "",
    ...(["price", "price_min", "price_max", "moq", "lead_time_days"] as const).map((key) =>
      product.commercial_terms[key] != null &&
      product.commercial_terms[key] !== "" &&
      !confirmedCommercialFields.has(key)
        ? `商业字段“${key}”尚未人工确认。`
        : "",
    ),
    product.certifications.length > 0 && !confirmedCommercialFields.has("certifications")
      ? "认证信息尚未人工确认。"
      : "",
    ...product.attributes.map((attribute) => {
      const identity = `${attribute.key} ${attribute.display_name}`.toLowerCase();
      return attribute.visibility === "PUBLIC" &&
        attribute.value_status === "PRESENT" &&
        highRiskAttributeMarkers.some((marker) => identity.includes(marker)) &&
        attribute.confirmation_status !== "confirmed"
        ? `公开字段“${attribute.display_name}”尚未人工确认。`
        : "";
    }),
    !product.assets.some(
      (asset) =>
        asset.type !== "ORIGINAL_IMAGE" &&
        String(asset.public_visibility) === "PUBLIC" &&
        asset.mime_type.startsWith("image/") &&
        asset.qa_status === "PASSED",
    )
      ? "至少需要一张已审核并允许公开的产品图片。"
      : "",
  ].filter(Boolean);
}
function uiInquiry(q: RawInquiry) {
  return {
    id: q.id,
    buyer: q.contact.name,
    company: q.contact.company,
    country: q.contact.country,
    items: q.items
      .map((i) => `${i.product.model_number?.value || i.product.name?.value} × ${i.quantity}`)
      .join(" · "),
    score: q.intent_score,
    status: inquiryStatus[q.status] || q.status,
    assignee: q.assigned_to_email || "未分配",
    number: q.number,
    source: q,
    time: new Date(q.updated_at).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }),
  };
}

type InquiryAttention = {
  unassigned: RawInquiry[];
  due_today: RawInquiry[];
  overdue: RawInquiry[];
};

type InquiryAttentionKind = "overdue" | "unassigned" | "due_today";

const emptyInquiryAttention: InquiryAttention = {
  unassigned: [],
  due_today: [],
  overdue: [],
};

const terminalInquiryStatuses = new Set(["WON", "LOST", "SPAM"]);
const scheduledFollowUpStatuses = new Set(["ACKNOWLEDGED", "QUOTING", "NEGOTIATING"]);
const inquiryStatusTransitions: Record<string, string[]> = {
  SUBMITTED: ["ACKNOWLEDGED", "SPAM"],
  ACKNOWLEDGED: ["QUOTING", "LOST", "SPAM"],
  QUOTING: ["NEGOTIATING", "WON", "LOST", "SPAM"],
  NEGOTIATING: ["WON", "LOST", "SPAM"],
  WON: [],
  LOST: [],
  SPAM: [],
};

function availableInquiryStatuses(current: string) {
  return [current, ...(inquiryStatusTransitions[current] || [])];
}

function formatInquiryDate(value?: string | null, fallback = "时间待确认") {
  if (!value) return fallback;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return fallback;
  return date.toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function countryName(value: string) {
  const names: Record<string, string> = {
    CN: "中国",
    US: "美国",
    KR: "韩国",
    DE: "德国",
    GB: "英国",
    FR: "法国",
    ES: "西班牙",
    IT: "意大利",
    JP: "日本",
  };
  return names[value.toUpperCase()] || value || "地区待确认";
}

function toLocalDateTimeInput(value?: string | null) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

function toApiDateTime(value: string) {
  return value ? new Date(value).toISOString() : null;
}

function inquiryAttentionFlags(inquiry: RawInquiry) {
  if (terminalInquiryStatuses.has(inquiry.status)) return [] as InquiryAttentionKind[];
  const now = new Date();
  const dueValue = inquiry.acknowledged_at
    ? inquiry.next_follow_up_at
    : inquiry.first_response_due_at;
  const due = dueValue ? new Date(dueValue) : null;
  const flags: InquiryAttentionKind[] = [];
  if (due && !Number.isNaN(due.getTime()) && due.getTime() < now.getTime()) flags.push("overdue");
  if (!inquiry.assigned_to_email) flags.push("unassigned");
  if (due && !Number.isNaN(due.getTime())) {
    const sameDay =
      due.getFullYear() === now.getFullYear() &&
      due.getMonth() === now.getMonth() &&
      due.getDate() === now.getDate();
    if (sameDay && due.getTime() >= now.getTime()) flags.push("due_today");
  }
  return flags;
}

function attentionLabel(kind: InquiryAttentionKind) {
  if (kind === "overdue") return "已逾期";
  if (kind === "unassigned") return "未认领";
  return "今天跟进";
}

function attentionReason(kind: InquiryAttentionKind, inquiry: RawInquiry) {
  if (kind === "overdue")
    return inquiry.acknowledged_at ? "已超过约定的下次联系时间" : "新询价还没有及时回复";
  if (kind === "unassigned") return "还没有负责人，容易漏掉";
  return inquiry.acknowledged_at ? "今天需要再次联系客户" : "今天需要首次回复客户";
}

function attentionTime(kind: InquiryAttentionKind, inquiry: RawInquiry) {
  const value = inquiry.acknowledged_at ? inquiry.next_follow_up_at : inquiry.first_response_due_at;
  const prefix = inquiry.acknowledged_at ? "下次联系" : "回复截止";
  return `${prefix}：${formatInquiryDate(value, kind === "unassigned" ? "认领后安排" : "待安排")}`;
}

function inquiryAttentionDueTime(inquiry: RawInquiry) {
  const value = inquiry.acknowledged_at ? inquiry.next_follow_up_at : inquiry.first_response_due_at;
  if (!value) return Number.POSITIVE_INFINITY;
  const time = new Date(value).getTime();
  return Number.isNaN(time) ? Number.POSITIVE_INFINITY : time;
}

function compareInquiryAttention(left: RawInquiry, right: RawInquiry) {
  return (
    inquiryAttentionDueTime(left) - inquiryAttentionDueTime(right) ||
    left.number.localeCompare(right.number)
  );
}
function uiJob(j: RawJob) {
  return {
    id: j.id,
    product: String(j.output_payload?.product_name || "关联产品"),
    task: j.logical_task,
    status: jobStatus[j.status] || j.status,
    duration: `尝试 ${j.attempt}/${j.max_attempts}`,
    created: new Date(j.created_at).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }),
  };
}
function uiPage(p: RawPage) {
  return {
    name: p.name,
    type: p.type === "PUBLIC_CATALOG" ? "公开目录" : "客户专属",
    products: p.product_count || p.page_products?.length || 0,
    views: "—",
    inquiries: 0,
    status:
      p.status === "PUBLISHED"
        ? "已发布"
        : p.status === "PAUSED"
          ? "已暂停"
          : p.status === "ARCHIVED"
            ? "已归档"
            : "草稿",
    updated: new Date(p.updated_at).toLocaleString("zh-CN", {
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }),
    id: p.id,
    slug: p.public_slug,
  };
}
function currentPathId() {
  return window.location.pathname.split("/").filter(Boolean).pop() || "";
}

function testFactoryDefaults(): { email: string; password: string } {
  const email = import.meta.env.VITE_ADMIN_TEST_FACTORY_EMAIL ?? "";
  const password = import.meta.env.VITE_ADMIN_TEST_FACTORY_PASSWORD ?? "";
  if (email && password) return { email, password };
  return { email: "admin@jiaguang.cn", password: "showra-demo" };
}

function unifiedRegistrationUrl(): string {
  const base = import.meta.env.VITE_SHOWRA_SIGNUP_URL ?? "/register";
  const url = new URL(base, window.location.origin);
  url.searchParams.set("return_to", "admin");
  return url.toString();
}

type RegistrationSource = "admin" | "capture" | "mobile";

function registrationReturnUrl(source: RegistrationSource, email: string): string {
  const destinations: Record<RegistrationSource, string> = {
    admin: `${window.location.origin}/login`,
    capture: "https://showra-capture.yisuitec.com/login",
    mobile: "showra://auth/registered",
  };
  const url = new URL(destinations[source], window.location.origin);
  url.searchParams.set("registered", "1");
  url.searchParams.set("email", email);
  return url.toString();
}

function registrationReturnState(): { email: string; message: string } {
  const params = new URLSearchParams(window.location.search);
  if (params.get("registered") !== "1") return { email: "", message: "" };
  return {
    email: params.get("email") ?? "",
    message: "统一账号已创建，请使用刚设置的密码登录。",
  };
}

export function LoginPage() {
  const registration = registrationReturnState();
  const [step, setStep] = useState<"login" | "org">("login");
  const [email, setEmail] = useState(registration.email);
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState(registration.message);
  const [testFactoryStatus, setTestFactoryStatus] = useState("");
  const { login, organizations, selectOrganization } = useShowra();
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setMessage("");
    try {
      await login(email, password);
      setStep("org");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "登录失败");
    } finally {
      setSubmitting(false);
    }
  };
  const fillTestFactoryAccount = () => {
    const defaults = testFactoryDefaults();
    setEmail(defaults.email);
    setPassword(defaults.password);
    setMessage("");
    setTestFactoryStatus("已填入测试账号");
  };
  const enter = async (id: string, role?: string) => {
    setSubmitting(true);
    try {
      await selectOrganization(id);
      navigate(role === "PLATFORM_OPERATOR" ? "/ops/exceptions" : "/");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "无法进入工作空间");
    } finally {
      setSubmitting(false);
    }
  };
  return (
    <main className="login-page">
      <section className="login-brand">
        <Link to="/login" className="brand">
          <span className="brand-mark">S</span>
          <span>Showra</span>
        </Link>
        <div>
          <p className="eyebrow light">WAREHOUSE PRODUCT ASSET WORKSPACE</p>
          <h1>把仓库实物，变成可销售的产品资产。</h1>
          <p>从现场采集、AI 处理到专业图册和客户页面，并连接企业已有库存系统。</p>
        </div>
        <footer>© 2026 Showra · 企业级产品数字化平台</footer>
      </section>
      <section className="login-panel">
        <div className="auth-stage" key={step}>
          {step === "login" ? (
            <form onSubmit={submit}>
              <p className="eyebrow">欢迎回来</p>
              <h2>登录 Showra</h2>
              <p className="muted">使用你的企业账号继续</p>
              {message && (
                <p className="form-error" role="alert">
                  {message}
                </p>
              )}
              <label>
                工作邮箱
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  autoComplete="email"
                  required
                />
              </label>
              <label>
                密码
                <div className="input-affix">
                  <input
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="current-password"
                    required
                  />
                  <Eye size={18} />
                </div>
              </label>
              <div className="form-row">
                <label className="check">
                  <input type="checkbox" defaultChecked /> 记住我
                </label>
                <a href="mailto:support@showra.ai?subject=Showra%20%E5%AF%86%E7%A0%81%E9%87%8D%E7%BD%AE">
                  忘记密码？
                </a>
              </div>
              <Button type="submit" disabled={submitting}>
                {submitting ? "正在登录…" : "登录"} <ArrowRight size={17} />
              </Button>
              <Button
                variant="secondary"
                onClick={fillTestFactoryAccount}
                disabled={submitting}
                aria-describedby="test-factory-status"
              >
                <Factory size={17} aria-hidden="true" /> 填入测试账号
              </Button>
              {testFactoryStatus && (
                <p className="test-factory-status" id="test-factory-status" role="status">
                  {testFactoryStatus}
                </p>
              )}
              <p className="form-help">
                还没有账号？ <a href={unifiedRegistrationUrl()}>创建统一账号</a>
              </p>
            </form>
          ) : (
            <div className="org-select">
              <button className="back-link" onClick={() => setStep("login")}>
                <ArrowLeft size={16} /> 返回
              </button>
              <p className="eyebrow">选择工作空间</p>
              <h2>你要进入哪个企业？</h2>
              {message && (
                <p className="form-error" role="alert">
                  {message}
                </p>
              )}
              {organizations.map((org, index) => (
                <button
                  className={`org-card ${index === 0 ? "selected" : ""}`}
                  key={org.id}
                  disabled={submitting}
                  onClick={() => void enter(org.id, org.role)}
                >
                  <span
                    className={`avatar large ${org.role === "PLATFORM_OPERATOR" ? "dark" : ""}`}
                  >
                    {org.name.slice(0, 2).toUpperCase()}
                  </span>
                  <span>
                    <strong>{org.name}</strong>
                    <small>{org.role}</small>
                  </span>
                  {index === 0 ? <CheckCircle2 /> : <ChevronRight />}
                </button>
              ))}
            </div>
          )}
        </div>
      </section>
    </main>
  );
}

export function RegistrationPage() {
  const params = new URLSearchParams(window.location.search);
  const requestedSource = params.get("return_to");
  const source: RegistrationSource =
    requestedSource === "capture" || requestedSource === "mobile" ? requestedSource : "admin";
  const [companyName, setCompanyName] = useState("");
  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [message, setMessage] = useState("");

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (password !== confirmation) {
      setMessage("两次输入的密码不一致。");
      return;
    }
    setSubmitting(true);
    setMessage("");
    try {
      const result = await registerPersonalAgent({
        email,
        password,
        companyName,
        firstName,
        lastName,
      });
      window.location.assign(registrationReturnUrl(source, result.email));
    } catch (error) {
      setMessage(error instanceof ApiError ? error.message : "注册失败，请稍后重试。");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="login-page">
      <section className="login-brand">
        <Link to="/login" className="brand">
          <span className="brand-mark">S</span>
          <span>Showra</span>
        </Link>
        <div>
          <p className="eyebrow light">PERSONAL AGENT IDENTITY</p>
          <h1>创建一个企业工作空间。</h1>
          <p>同一组 Personal Agent 身份可进入 Showra 的 Catalog 与采集入口。</p>
        </div>
        <footer>© 2026 Showra · 企业级产品数字化平台</footer>
      </section>
      <section className="login-panel">
        <form onSubmit={submit}>
          <p className="eyebrow">开始使用</p>
          <h2>创建统一账号</h2>
          <p className="muted">注册后会创建一个企业工作空间。</p>
          {message && (
            <p className="form-error" role="alert">
              {message}
            </p>
          )}
          <label>
            企业名称
            <input
              value={companyName}
              onChange={(event) => setCompanyName(event.target.value)}
              autoComplete="organization"
              required
            />
          </label>
          <label>
            联系人
            <div className="form-row registration-name-row">
              <input
                value={firstName}
                onChange={(event) => setFirstName(event.target.value)}
                placeholder="名"
                autoComplete="given-name"
              />
              <input
                value={lastName}
                onChange={(event) => setLastName(event.target.value)}
                placeholder="姓"
                autoComplete="family-name"
              />
            </div>
          </label>
          <label>
            工作邮箱
            <input
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              autoComplete="email"
              required
            />
          </label>
          <label>
            密码
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="new-password"
              minLength={12}
              required
            />
          </label>
          <label>
            确认密码
            <input
              type="password"
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
              autoComplete="new-password"
              minLength={12}
              required
            />
          </label>
          <Button type="submit" disabled={submitting}>
            {submitting ? "正在创建…" : "创建账号"} <ArrowRight size={17} />
          </Button>
          <p className="form-help">
            已有账号？ <Link to="/login">返回登录</Link>
          </p>
        </form>
      </section>
    </main>
  );
}

type OnboardingStep = {
  key: "company_profile" | "product" | "page" | "test_inquiry";
  actual_completed: boolean;
  status: "PENDING" | "COMPLETED" | "SKIPPED";
  resume_url: string;
};

type OnboardingState = {
  steps: OnboardingStep[];
  completed_steps: number;
  total_steps: number;
  is_complete: boolean;
  resume_url: string | null;
};

type OwnerSummary = {
  range: { from: string; to: string; timezone: string };
  definitions: Record<string, string | boolean>;
  metrics: {
    products_published: number;
    customer_pages: { created: number; published: number };
    new_inquiries: number;
    first_response: { eligible: number; on_time: number; on_time_rate: number | null };
    outcomes: { won: number; lost: number };
    top_lost_reasons: Array<{ reason: string; count: number }>;
    by_assignee: Array<{
      assignee_id: string | null;
      assignee_email: string | null;
      assignee_name: string;
      new_inquiries: number;
      first_response_eligible: number;
      first_response_on_time: number;
      first_response_on_time_rate: number | null;
      won: number;
      lost: number;
    }>;
  };
};

type PageAnalyticsState = {
  data?: { sessions: number; totals: Record<string, number> };
  error?: string;
};

export function OverviewPage() {
  const [record, setRecord] = useState(false);
  const ctx = useShowra();
  const canEdit = canEditProducts(ctx.organization?.role);
  const canWorkInquiries = canManageSales(ctx.organization?.role);
  const canViewProducts = ctx.organization?.role !== "SALES";
  const products = ctx.products.map(uiProduct);
  const visibleInquiries =
    ctx.organization?.role === "SALES"
      ? ctx.inquiries.filter(
          (inquiry) => !inquiry.assigned_to_email || inquiry.assigned_to_email === ctx.me?.email,
        )
      : ctx.inquiries;
  const inquiries = visibleInquiries.map(uiInquiry);
  const [attention, setAttention] = useState<InquiryAttention>(emptyInquiryAttention);
  const [attentionError, setAttentionError] = useState("");
  const [attentionLoading, setAttentionLoading] = useState(true);
  const [pageStats, setPageStats] = useState<Record<string, PageAnalyticsState>>({});
  const isOwnerView = canAdministerOrganization(ctx.organization?.role);
  const [onboarding, setOnboarding] = useState<OnboardingState | null>(null);
  const [onboardingBusy, setOnboardingBusy] = useState("");
  const [onboardingError, setOnboardingError] = useState("");
  const [ownerSummary, setOwnerSummary] = useState<OwnerSummary | null>(null);
  const [ownerSummaryLoading, setOwnerSummaryLoading] = useState(false);
  const [ownerSummaryError, setOwnerSummaryError] = useState("");
  const [summaryFrom, setSummaryFrom] = useState("");
  const [summaryTo, setSummaryTo] = useState("");

  const loadOnboarding = async () => {
    if (!isOwnerView) return;
    setOnboardingError("");
    try {
      setOnboarding(await ctx.api<OnboardingState>("/onboarding"));
    } catch (loadError) {
      setOnboardingError(loadError instanceof Error ? loadError.message : "上手进度加载失败");
    }
  };

  const loadOwnerSummary = async (from = summaryFrom, to = summaryTo) => {
    if (!isOwnerView) return;
    setOwnerSummaryLoading(true);
    setOwnerSummaryError("");
    try {
      const query =
        from && to ? `?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}` : "";
      const next = await ctx.api<OwnerSummary>(`/dashboard/owner-summary${query}`);
      setOwnerSummary(next);
      setSummaryFrom(next.range.from);
      setSummaryTo(next.range.to);
    } catch (loadError) {
      setOwnerSummaryError(loadError instanceof Error ? loadError.message : "经营数据加载失败");
    } finally {
      setOwnerSummaryLoading(false);
    }
  };

  useEffect(() => {
    if (!isOwnerView) return;
    void Promise.all([loadOnboarding(), loadOwnerSummary("", "")]);
  }, [ctx.organization?.id, isOwnerView]);

  const updateOnboarding = async (keys: OnboardingStep["key"][], status: "SKIPPED" | "PENDING") => {
    setOnboardingBusy(keys.join("-"));
    setOnboardingError("");
    try {
      for (const key of keys) {
        const step = onboarding?.steps.find((item) => item.key === key);
        if (!step?.actual_completed)
          await ctx.api("/onboarding", {
            method: "PATCH",
            body: JSON.stringify({ step: key, status }),
          });
      }
      await loadOnboarding();
    } catch (updateError) {
      setOnboardingError(updateError instanceof Error ? updateError.message : "上手进度更新失败");
    } finally {
      setOnboardingBusy("");
    }
  };
  const attentionCacheKey = `showra_inquiry_attention_${ctx.organization?.id || "unknown"}`;
  const loadAttention = async () => {
    if (!canWorkInquiries) {
      setAttention(emptyInquiryAttention);
      setAttentionLoading(false);
      return;
    }
    setAttentionLoading(true);
    setAttentionError("");
    try {
      const next = await ctx.api<InquiryAttention>("/inquiries/attention");
      setAttention(next);
      localStorage.setItem(attentionCacheKey, JSON.stringify(next));
    } catch (error) {
      const cached = localStorage.getItem(attentionCacheKey);
      if (cached) {
        try {
          setAttention(JSON.parse(cached) as InquiryAttention);
        } catch {
          // Keep the last in-memory result if the local cache is damaged.
        }
      }
      setAttentionError(
        error instanceof Error ? error.message : "跟进事项暂时加载失败，请重新尝试。",
      );
    } finally {
      setAttentionLoading(false);
    }
  };
  useEffect(() => {
    if (!canWorkInquiries) {
      setAttention(emptyInquiryAttention);
      setAttentionLoading(false);
      return;
    }
    const cached = localStorage.getItem(attentionCacheKey);
    if (cached) {
      try {
        setAttention(JSON.parse(cached) as InquiryAttention);
      } catch {
        setAttention(emptyInquiryAttention);
      }
    }
    void loadAttention();
  }, [ctx.organization?.id, canWorkInquiries]);
  const loadPageAnalytics = async (pageId: string) => {
    try {
      const data = await ctx.api<{ sessions: number; totals: Record<string, number> }>(
        `/pages/${pageId}/analytics`,
      );
      setPageStats((current) => ({ ...current, [pageId]: { data } }));
    } catch (loadError) {
      setPageStats((current) => ({
        ...current,
        [pageId]: {
          ...current[pageId],
          error: loadError instanceof Error ? loadError.message : "统计失败",
        },
      }));
    }
  };
  useEffect(() => {
    ctx.pages.forEach((page) => void loadPageAnalytics(page.id));
  }, [ctx.pages.map((page) => page.id).join(",")]);
  const pageAnalyticsIncomplete = ctx.pages.some((page) => !pageStats[page.id]?.data);
  const totalSessions = Object.values(pageStats).reduce(
    (sum, item) => sum + (item.data?.sessions || 0),
    0,
  );
  const totalCart = Object.values(pageStats).reduce(
    (sum, item) => sum + (item.data?.totals.inquiry_cart_add || 0),
    0,
  );
  const totalInquiries = Object.values(pageStats).reduce(
    (sum, item) => sum + (item.data?.totals.inquiry_submit || 0),
    0,
  );
  const attentionItems = [
    ...attention.overdue
      .slice()
      .sort(compareInquiryAttention)
      .map((inquiry) => ({ inquiry, kind: "overdue" as const })),
    ...attention.unassigned
      .slice()
      .sort(compareInquiryAttention)
      .map((inquiry) => ({ inquiry, kind: "unassigned" as const })),
    ...attention.due_today
      .slice()
      .sort(compareInquiryAttention)
      .map((inquiry) => ({ inquiry, kind: "due_today" as const })),
  ]
    .filter(
      (item) =>
        ctx.organization?.role !== "SALES" ||
        !item.inquiry.assigned_to_email ||
        item.inquiry.assigned_to_email === ctx.me?.email,
    )
    .filter(
      (item, index, items) =>
        items.findIndex((candidate) => candidate.inquiry.id === item.inquiry.id) === index,
    );
  const attentionProducts = products.filter((product) => productNeedsAttention(product.source));
  const createProduct = async () => {
    const product = await ctx.api<RawProduct>("/products", {
      method: "POST",
      idempotencyKey: idempotencyKey("product"),
      body: JSON.stringify({ capture_profile: "FAST" }),
    });
    await ctx.refresh();
    setRecord(false);
    navigate(`/products/${product.id}`);
  };
  const metrics = [
    {
      label: "异常待处理",
      value: String(ctx.products.filter(productNeedsAttention).length),
      note: "只显示需要人工决定的问题",
      tone: "warning",
      to: "/products?status=attention",
    },
    {
      label: "可发布产品",
      value: String(products.filter((p) => p.status === "可发布").length),
      note: "后台完善已经完成",
      tone: "info",
      to: "/products?status=ready",
    },
    {
      label: "处理中",
      value: String(
        ctx.jobs.filter((j) => ["QUEUED", "RUNNING", "FAILED_RETRYABLE"].includes(j.status)).length,
      ),
      note: "查看实时任务状态",
      tone: "neutral",
      to: "/jobs",
    },
    {
      label: "新询价",
      value: String(inquiries.filter((q) => q.status === "新询价").length),
      note: `${inquiries.filter((q) => q.score >= 80).length} 条高意向`,
      tone: "success",
      to: "/inquiries",
    },
  ].filter((metric) => {
    if (metric.to.startsWith("/inquiries")) return canWorkInquiries;
    if (metric.to.startsWith("/products") || metric.to.startsWith("/jobs")) return canViewProducts;
    return true;
  });
  const onboardingBuyerPage = ctx.pages.find(
    (page) =>
      page.status === "PUBLISHED" &&
      page.page_products.some((entry) => entry.product.commercial_terms._demo_data !== true) &&
      (!page.expires_at || new Date(page.expires_at).getTime() > Date.now()) &&
      ((page.type === "PUBLIC_CATALOG" && page.public_slug) ||
        page.share_links.some(
          (link) =>
            link.token &&
            link.is_active !== false &&
            (!link.expires_at || new Date(link.expires_at).getTime() > Date.now()),
        )),
  );
  const onboardingBuyerUrl = onboardingBuyerPage
    ? `${SHOWROOM_BASE}/${onboardingBuyerPage.type === "PUBLIC_CATALOG" ? `p/${onboardingBuyerPage.public_slug}` : `s/${onboardingBuyerPage.share_links.find((link) => link.token && link.is_active !== false && (!link.expires_at || new Date(link.expires_at).getTime() > Date.now()))?.token}`}`
    : "";
  const onboardingSections = onboarding
    ? [
        {
          key: "company",
          title: "补全企业资料",
          description: "填写品牌名称和客户能联系到你的方式。",
          keys: ["company_profile"] as OnboardingStep["key"][],
          actions: [
            {
              label: "去填写",
              to:
                onboarding.steps.find((item) => item.key === "company_profile")?.resume_url ||
                "/settings",
              external: false,
            },
          ],
        },
        {
          key: "product",
          title: "放入一个真实产品",
          description: "手机拍一个产品，或者从现有表格导入。",
          keys: ["product"] as OnboardingStep["key"][],
          actions: [
            {
              label: "手机录一个",
              to:
                onboarding.steps.find((item) => item.key === "product")?.resume_url || "/products",
              external: false,
            },
            { label: "从 CSV 导入", to: "/integrations", external: false },
          ],
        },
        {
          key: "sell",
          title: "走通一次接单",
          description: "发布测试图册，再像客户一样提交一条测试询价。",
          keys: ["page", "test_inquiry"] as OnboardingStep["key"][],
          actions: [
            {
              label: onboarding.steps.find((item) => item.key === "page")?.actual_completed
                ? onboardingBuyerUrl
                  ? "打开买家页并提交测试询价"
                  : "先创建可访问的页面"
                : "发布测试图册",
              to: onboarding.steps.find((item) => item.key === "page")?.actual_completed
                ? onboardingBuyerUrl || "/pages"
                : onboarding.steps.find((item) => item.key === "page")?.resume_url || "/pages/new",
              external: Boolean(onboardingBuyerUrl),
            },
          ],
        },
      ]
    : [];
  return (
    <>
      <PageHeader
        eyebrow="仓库产品资产工作台"
        title={`你好，${ctx.me?.email.split("@")[0] || "团队成员"}`}
        description={`这里是 ${ctx.organization?.name || "当前企业"} 最值得关注的事项。`}
        actions={
          canEdit ? (
            <Button onClick={() => setRecord(true)}>
              <Plus size={17} /> 录入产品
            </Button>
          ) : undefined
        }
      />
      {isOwnerView && (
        <section className="panel owner-onboarding" aria-labelledby="owner-onboarding-title">
          <div className="owner-section-head">
            <div>
              <p className="eyebrow">第一次使用</p>
              <h2 id="owner-onboarding-title">
                {onboarding?.is_complete ? "首次设置已处理" : "三步把第一份图册发给客户"}
              </h2>
              <p>
                {onboarding?.is_complete
                  ? "真实完成和暂时跳过会分开显示；以后仍可回来继续。"
                  : "进度会自动保存，今天做到哪，下次就从哪继续。"}
              </p>
            </div>
            {onboarding && (
              <Badge tone={onboarding.is_complete ? "success" : "info"}>
                {onboarding.completed_steps}/{onboarding.total_steps} 项已处理
              </Badge>
            )}
          </div>
          {onboardingError ? (
            <div className="attention-error" role="alert">
              <AlertTriangle />
              <span>
                <strong>上手进度暂时读不到</strong>
                <small>{onboardingError}</small>
              </span>
              <button onClick={() => void loadOnboarding()}>重试</button>
            </div>
          ) : onboarding ? (
            <div className="onboarding-steps">
              {onboardingSections.map((section, index) => {
                const steps = section.keys
                  .map((key) => onboarding.steps.find((item) => item.key === key))
                  .filter((item): item is OnboardingStep => Boolean(item));
                const complete = steps.every((item) => item.actual_completed);
                const skipped =
                  !complete &&
                  steps.every((item) => item.actual_completed || item.status === "SKIPPED");
                return (
                  <article
                    className={complete ? "complete" : skipped ? "skipped" : ""}
                    key={section.key}
                  >
                    <span className="onboarding-number">{complete ? <Check /> : index + 1}</span>
                    <div>
                      <strong>{section.title}</strong>
                      <small>{section.description}</small>
                      <div className="onboarding-actions">
                        {!complete &&
                          section.actions.map((action) =>
                            action.external ? (
                              <button
                                className="button secondary"
                                type="button"
                                key={action.label}
                                onClick={() =>
                                  window.open(action.to, "_blank", "noopener,noreferrer")
                                }
                              >
                                {action.label} <ExternalLink />
                              </button>
                            ) : (
                              <Link className="button secondary" to={action.to} key={action.label}>
                                {action.label} <ChevronRight />
                              </Link>
                            ),
                          )}
                        {!complete && (
                          <button
                            type="button"
                            disabled={Boolean(onboardingBusy)}
                            onClick={() =>
                              void updateOnboarding(section.keys, skipped ? "PENDING" : "SKIPPED")
                            }
                          >
                            {skipped ? "恢复这一步" : "暂时跳过"}
                          </button>
                        )}
                      </div>
                    </div>
                    <Badge tone={complete ? "success" : skipped ? "neutral" : "warning"}>
                      {complete ? "已完成" : skipped ? "已跳过" : "待完成"}
                    </Badge>
                  </article>
                );
              })}
            </div>
          ) : (
            <div className="integration-loading" role="status">
              <LoaderCircle className="spin" /> 正在读取上手进度…
            </div>
          )}
        </section>
      )}
      {isOwnerView && (
        <section className="owner-summary" aria-labelledby="owner-summary-title">
          <div className="owner-section-head">
            <div>
              <p className="eyebrow">经营总览</p>
              <h2 id="owner-summary-title">这段时间，产品有没有变成客户机会</h2>
              <p>只看真实业务记录，不拿访问次数凑经营成果。</p>
            </div>
            <div className="owner-date-range">
              <label>
                从{" "}
                <input
                  type="date"
                  value={summaryFrom}
                  onChange={(event) => setSummaryFrom(event.target.value)}
                />
              </label>
              <label>
                到{" "}
                <input
                  type="date"
                  value={summaryTo}
                  onChange={(event) => setSummaryTo(event.target.value)}
                />
              </label>
              <Button
                variant="secondary"
                disabled={ownerSummaryLoading || !summaryFrom || !summaryTo}
                onClick={() => void loadOwnerSummary()}
              >
                <RefreshCw className={ownerSummaryLoading ? "spin" : ""} /> 查看
              </Button>
            </div>
          </div>
          {ownerSummaryError && (
            <div className="owner-summary-error" role="alert">
              <AlertTriangle /> 数据没有加载成功，卡片暂显示“—”。
              <button onClick={() => void loadOwnerSummary()}>重试</button>
            </div>
          )}
          <div className="metric-grid four owner-metrics">
            {[
              {
                label: "真正发布的产品",
                value: ownerSummaryError
                  ? "—"
                  : ownerSummary
                    ? String(ownerSummary.metrics.products_published)
                    : "—",
                note: "按产品实际发布时间计算",
                to: `/products?published_from=${summaryFrom}&published_to=${summaryTo}`,
              },
              {
                label: "客户页面",
                value: ownerSummaryError
                  ? "—"
                  : ownerSummary
                    ? String(ownerSummary.metrics.customer_pages.published)
                    : "—",
                note: ownerSummary
                  ? `新建 ${ownerSummary.metrics.customer_pages.created} 个，发布 ${ownerSummary.metrics.customer_pages.published} 个`
                  : "—",
                to: `/pages?type=customer&published_from=${summaryFrom}&published_to=${summaryTo}`,
              },
              {
                label: "新询价 / 按时回复",
                value: ownerSummaryError
                  ? "—"
                  : ownerSummary
                    ? `${ownerSummary.metrics.new_inquiries} / ${ownerSummary.metrics.first_response.on_time_rate == null ? "—" : `${ownerSummary.metrics.first_response.on_time_rate}%`}`
                    : "—",
                note: ownerSummary
                  ? `${ownerSummary.metrics.first_response.on_time}/${ownerSummary.metrics.first_response.eligible} 条在承诺时间内首次回复`
                  : "—",
                to: `/inquiries?from=${summaryFrom}&to=${summaryTo}`,
              },
              {
                label: "成交 / 流失",
                value: ownerSummaryError
                  ? "—"
                  : ownerSummary
                    ? `${ownerSummary.metrics.outcomes.won} / ${ownerSummary.metrics.outcomes.lost}`
                    : "—",
                note: "按实际结案时间计算",
                to: `/inquiries?status=closed&from=${summaryFrom}&to=${summaryTo}`,
              },
            ].map((item) => (
              <Link className="metric-card" to={item.to} key={item.label}>
                <span>{item.label}</span>
                <strong>{item.value}</strong>
                <small>{item.note}</small>
                <ChevronRight />
              </Link>
            ))}
          </div>
          {ownerSummary && !ownerSummaryError && (
            <div className="owner-summary-details">
              <section className="panel">
                <PanelHead title="主要流失原因" />
                {ownerSummary.metrics.top_lost_reasons.length ? (
                  <ol>
                    {ownerSummary.metrics.top_lost_reasons.map((item) => (
                      <li key={item.reason}>
                        <span>{item.reason}</span>
                        <b>{item.count} 单</b>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="muted">这段时间没有填写流失原因。</p>
                )}
              </section>
              <section className="panel">
                <PanelHead title="按业务员查看" />
                {ownerSummary.metrics.by_assignee.length ? (
                  <div className="owner-assignee-list">
                    {ownerSummary.metrics.by_assignee.map((item) => (
                      <Link
                        to={`/inquiries?assignee=${encodeURIComponent(item.assignee_email || "unassigned")}&from=${summaryFrom}&to=${summaryTo}`}
                        key={item.assignee_id || "unassigned"}
                      >
                        <span>
                          <strong>{item.assignee_name}</strong>
                          <small>
                            新询价 {item.new_inquiries} · 按时回复{" "}
                            {item.first_response_on_time_rate == null
                              ? "—"
                              : `${item.first_response_on_time_rate}%`}
                          </small>
                        </span>
                        <b>
                          成交 {item.won} / 流失 {item.lost}
                        </b>
                        <ChevronRight />
                      </Link>
                    ))}
                  </div>
                ) : (
                  <p className="muted">这段时间还没有业务员记录。</p>
                )}
              </section>
            </div>
          )}
        </section>
      )}
      {canWorkInquiries && (
        <section className="panel inquiry-action-center" aria-labelledby="inquiry-action-title">
          <div className="inquiry-action-head">
            <div>
              <p className="eyebrow">客户跟进</p>
              <h2 id="inquiry-action-title">今天先处理这些询价</h2>
              <p>按“已逾期、未认领、今天要联系”的顺序排列，处理完一项就少一项。</p>
            </div>
            <Button
              variant="secondary"
              disabled={attentionLoading}
              onClick={() => void loadAttention()}
            >
              <RefreshCw className={attentionLoading ? "spin" : ""} />
              {attentionLoading ? "正在更新" : "重新检查"}
            </Button>
          </div>
          {attentionError && (
            <div className="attention-error" role="alert">
              <AlertTriangle />
              <span>
                <strong>跟进事项没有更新成功</strong>
                <small>
                  {attentionError}
                  {attentionItems.length
                    ? "。下面仍显示上次成功加载的结果。"
                    : "。请点击重新检查。"}
                </small>
              </span>
              <button onClick={() => void loadAttention()}>重试</button>
            </div>
          )}
          {attentionItems.length ? (
            <div className="inquiry-action-list">
              {attentionItems.slice(0, 8).map(({ inquiry, kind }) => {
                const display = uiInquiry(inquiry);
                return (
                  <Link
                    to={`/inquiries/${inquiry.id}`}
                    className={`inquiry-action-item ${kind.replace("_", "-")}`}
                    key={inquiry.id}
                  >
                    <Badge
                      tone={
                        kind === "overdue" ? "danger" : kind === "unassigned" ? "warning" : "info"
                      }
                    >
                      {attentionLabel(kind)}
                    </Badge>
                    <span className="inquiry-action-customer">
                      <strong>{display.company || display.buyer || "客户名称待补充"}</strong>
                      <small>联系人：{display.buyer || "待补充"}</small>
                      <small className={inquiry.assigned_to_email ? "" : "owner-unassigned"}>
                        负责人：{inquiry.assigned_to_email || "待认领"}
                      </small>
                    </span>
                    <span className="inquiry-action-request">
                      <strong>{display.items || "采购内容待确认"}</strong>
                      <small>{attentionReason(kind, inquiry)}</small>
                    </span>
                    <span className="inquiry-action-time">
                      <Clock3 /> {attentionTime(kind, inquiry)}
                    </span>
                    <span className="inquiry-action-link">
                      去处理 <ChevronRight />
                    </span>
                  </Link>
                );
              })}
            </div>
          ) : attentionLoading ? (
            <div className="attention-empty">正在检查今天的客户跟进事项…</div>
          ) : !attentionError ? (
            <div className="attention-empty success">
              <CheckCircle2 /> 当前没有逾期或待认领的询价
            </div>
          ) : null}
          {attentionItems.length > 8 && (
            <Link to="/inquiries" className="attention-more">
              还有 {attentionItems.length - 8} 项，查看全部询价 <ArrowRight />
            </Link>
          )}
        </section>
      )}
      <div className="metric-grid">
        {metrics.map((m) => (
          <Link to={m.to} className={`metric-card ${m.tone}`} key={m.label}>
            <span>{m.label}</span>
            <strong>{m.value}</strong>
            <small>{m.note}</small>
            <ChevronRight />
          </Link>
        ))}
      </div>
      <div className="dashboard-grid">
        {canViewProducts && (
          <section className="panel wide">
            <PanelHead
              title="产品异常待处理"
              action={<Link to="/products?status=attention">查看全部异常产品</Link>}
            />
            <div className="work-list">
              {attentionProducts.slice(0, 3).map((p) => (
                <Link to={`/products/${p.id}`} className="work-item" key={p.id}>
                  <ProductThumb tone={p.tone} asset={p.asset} />
                  <span>
                    <strong>{p.name}</strong>
                    <small>
                      {p.model} · {p.updated}
                    </small>
                  </span>
                  <Progress value={p.completeness} />
                  <Badge>{p.status}</Badge>
                  <ChevronRight />
                </Link>
              ))}
              {!attentionProducts.length && (
                <p className="work-list-empty">当前没有需要人工处理的产品异常。</p>
              )}
            </div>
          </section>
        )}
        <section className="panel">
          <PanelHead title="本周转化" action={<span className="muted">过去 7 天</span>} />
          <div className="funnel">
            <div>
              <strong>{pageAnalyticsIncomplete ? "—" : totalSessions.toLocaleString()}</strong>
              <span>页面访问</span>
            </div>
            <i />
            <div>
              <strong>{pageAnalyticsIncomplete ? "—" : totalCart.toLocaleString()}</strong>
              <span>加入清单</span>
            </div>
            <i />
            <div>
              <strong>{pageAnalyticsIncomplete ? "—" : totalInquiries.toLocaleString()}</strong>
              <span>提交询价</span>
            </div>
          </div>
          <p className="insight">
            <Sparkles size={17} /> 询价转化率{" "}
            {pageAnalyticsIncomplete
              ? "—"
              : totalSessions
                ? `${((totalInquiries / totalSessions) * 100).toFixed(1)}%`
                : "—"}
          </p>
        </section>
        {canWorkInquiries && (
          <section className="panel wide">
            <PanelHead title="最新询价" action={<Link to="/inquiries">进入线索中心</Link>} />
            <Table>
              <thead>
                <tr>
                  <th>买家</th>
                  <th>采购需求</th>
                  <th>意向</th>
                  <th>状态</th>
                  <th>时间</th>
                </tr>
              </thead>
              <tbody>
                {inquiries.slice(0, 3).map((q) => (
                  <tr key={q.id} onClick={() => navigate(`/inquiries/${q.id}`)}>
                    <td>
                      <strong>{q.buyer}</strong>
                      <small>
                        {q.company} · {q.country}
                      </small>
                    </td>
                    <td>{q.items}</td>
                    <td>
                      <b className="score">{q.score}</b>
                    </td>
                    <td>
                      <Badge>{q.status}</Badge>
                    </td>
                    <td>{q.time}</td>
                  </tr>
                ))}
              </tbody>
            </Table>
          </section>
        )}
        <section className="panel">
          <PanelHead title="页面表现" />
          <div className="page-performance">
            {ctx.pages.slice(0, 2).map((page) => (
              <div key={page.id}>
                <span>
                  {page.type === "PUBLIC_CATALOG" ? <Globe2 /> : <Link2 />}
                  <strong>{page.name}</strong>
                </span>
                <div>
                  <b>{pageStats[page.id]?.data?.sessions ?? "—"}</b>
                  <small>访问</small>
                  <b>{pageStats[page.id]?.data?.totals.inquiry_submit ?? "—"}</b>
                  <small>询价</small>
                  {pageStats[page.id]?.error && (
                    <button onClick={() => void loadPageAnalytics(page.id)}>统计失败 · 重试</button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      </div>
      {canEdit && record && (
        <RecordProductModal
          onClose={() => setRecord(false)}
          onCreate={() => void createProduct()}
        />
      )}
    </>
  );
}

type AttributionSummary = {
  range: { from: string; to: string; timezone?: string; cohort_cutoff_exclusive?: string | null };
  filters?: { metric_mode?: "period" | "cohort"; observation_window_days?: number };
  definitions: Record<string, string | boolean>;
  authoritative_revenue: {
    source: "accepted_quote_versions" | string;
    amounts_by_currency: Record<string, string>;
  };
  access_funnel: {
    attributed_sessions: number;
    page_views: number;
    product_views: number;
    cart_adds: number;
  };
  totals: {
    created_inquiries: number;
    created_and_eventually_won: number | null;
    cohort_win_rate: number | null;
    won_closed: number;
  };
  rows: Array<{
    key: string;
    label: string;
    date?: string | null;
    source?: string | null;
    page_id?: string | null;
    owner_id?: string | null;
    link_id?: string | null;
    campaign?: string | null;
    attributed_sessions: number;
    page_views: number;
    product_views: number;
    cart_adds: number;
    created_inquiries: number;
    created_and_eventually_won: number | null;
    cohort_win_rate: number | null;
    won_closed: number;
    accepted_quote_amounts: Record<string, string>;
  }>;
};
type AttributionDetail = {
  metric: AttributionMetric;
  event_at: string;
  inquiry: {
    id: string;
    number: string;
    status: string;
    created_at: string;
    closed_at?: string | null;
    buyer_name: string;
    buyer_company: string;
    attribution: {
      source: string;
      campaign?: string | null;
      owner_label?: string | null;
      link_id?: string | null;
      page_name?: string | null;
      captured_at: string;
    };
  } | null;
  buyer_session?: {
    id: string;
    anonymous_id: string;
    identity_level: string;
    attribution: {
      source: string;
      campaign?: string | null;
      owner_label?: string | null;
      page_name?: string | null;
      captured_at: string;
    };
  } | null;
  tracking_event?: { event_id: string; event_type: string; product_id?: string | null } | null;
  accepted_quote_version?: {
    quote_number: string;
    version: number;
    currency: string;
    total_amount: string;
    buyer_decided_at: string;
    snapshot_hash: string;
  } | null;
};
type AttributionMetric =
  | "attributed_sessions"
  | "page_views"
  | "product_views"
  | "cart_adds"
  | "created_inquiries"
  | "won_closed"
  | "accepted_revenue";
type AttributionDetailResponse = {
  count: number;
  next?: string | null;
  previous?: string | null;
  results: AttributionDetail[];
};

export function AttributionPage() {
  const ctx = useShowra();
  const [summary, setSummary] = useState<AttributionSummary | null>(null);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [groupBy, setGroupBy] = useState("source");
  const [source, setSource] = useState("");
  const [pageId, setPageId] = useState("");
  const [ownerId, setOwnerId] = useState("");
  const [campaign, setCampaign] = useState("");
  const [metricMode, setMetricMode] = useState<"period" | "cohort">("period");
  const [observationWindow, setObservationWindow] = useState("90");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [lastUpdatedAt, setLastUpdatedAt] = useState("");
  const [detailError, setDetailError] = useState("");
  const [exportError, setExportError] = useState("");
  const [detail, setDetail] = useState<AttributionDetailResponse | null>(null);
  const [detailMetric, setDetailMetric] = useState<AttributionMetric | "">("");
  const [detailTitle, setDetailTitle] = useState("");
  const [detailParams, setDetailParams] = useState("");
  const [detailLoading, setDetailLoading] = useState(false);
  const queryParams = (row?: AttributionSummary["rows"][number]) => {
    const params = new URLSearchParams({
      group_by: groupBy,
      metric_mode: metricMode,
      observation_window_days: observationWindow,
    });
    if (from) params.set("from", from);
    if (to) params.set("to", to);
    if (source) params.set("source", source);
    if (pageId) params.set("page_id", pageId);
    if (ownerId) params.set("owner_id", ownerId);
    if (campaign.trim()) params.set("campaign", campaign.trim());
    if (row) params.set("group_key", row.key);
    return params;
  };
  const load = async (initial = false) => {
    setLoading(true);
    setError("");
    try {
      const params = queryParams();
      if (initial) {
        params.delete("from");
        params.delete("to");
      }
      const next = await ctx.api<AttributionSummary>(`/dashboard/attribution?${params}`);
      setSummary(next);
      setFrom(next.range.from);
      setTo(next.range.to);
      setMetricMode(next.filters?.metric_mode || metricMode);
      setObservationWindow(String(next.filters?.observation_window_days ?? observationWindow));
      setLastUpdatedAt(new Date().toISOString());
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "来源效果加载失败");
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void load(true);
  }, [ctx.organization?.id]);
  const revenueEntries = Object.entries(summary?.authoritative_revenue.amounts_by_currency || {});
  const revenueText = (amounts: Record<string, string>) => {
    const entries = Object.entries(amounts);
    if (!entries.length) return "—";
    return entries
      .map(
        ([currency, amount]) =>
          `${currency} ${Number(amount).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`,
      )
      .join(" · ");
  };
  const openDetail = async (
    metric: AttributionMetric,
    title: string,
    row?: AttributionSummary["rows"][number],
    currency?: string,
  ) => {
    const params = queryParams(row);
    params.set("metric", metric);
    if (currency) params.set("currency", currency);
    setDetailMetric(metric);
    setDetailTitle(title);
    setDetailParams(params.toString());
    setDetail(null);
    setDetailLoading(true);
    setDetailError("");
    try {
      setDetail(
        await ctx.api<AttributionDetailResponse>(`/dashboard/attribution/details?${params}`),
      );
    } catch (detailError) {
      setDetailError(detailError instanceof Error ? detailError.message : "归因明细加载失败");
    } finally {
      setDetailLoading(false);
    }
  };
  const loadDetailPage = async (url?: string | null) => {
    if (!url) return;
    setDetailLoading(true);
    setDetailError("");
    try {
      const parsed = new URL(url, window.location.origin);
      setDetail(
        await ctx.api<AttributionDetailResponse>(
          `${parsed.pathname.replace(/^\/api\/v1/, "")}${parsed.search}`,
        ),
      );
    } catch (pageError) {
      setDetailError(pageError instanceof Error ? pageError.message : "明细翻页失败");
    } finally {
      setDetailLoading(false);
    }
  };
  const exportDetail = async () => {
    setExportError("");
    try {
      await downloadApiFile(
        `/dashboard/attribution/export?${detailParams}`,
        `showra-attribution-${detailMetric}.csv`,
      );
    } catch (downloadError) {
      setExportError(downloadError instanceof Error ? downloadError.message : "CSV 导出失败");
    }
  };
  return (
    <>
      <PageHeader
        eyebrow="询价来源归因"
        title="来源效果"
        description={
          metricMode === "cohort"
            ? "按询价创建批次追踪后续成交与收入，结果归回创建批次。"
            : "按所选期间内实际发生的访问、询价、成交与买家接受金额查看来源效果。"
        }
      />
      <section className="panel attribution-filters" aria-label="来源效果筛选">
        <label>
          从<input type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
        </label>
        <label>
          到<input type="date" value={to} onChange={(event) => setTo(event.target.value)} />
        </label>
        <label>
          按什么看
          <select value={groupBy} onChange={(event) => setGroupBy(event.target.value)}>
            <option value="source">来源</option>
            <option value="date">日期</option>
            <option value="page">页面</option>
            <option value="owner">负责人</option>
            <option value="campaign">活动</option>
            <option value="link">客户链接</option>
          </select>
        </label>
        <label>
          统计口径
          <select
            value={metricMode}
            onChange={(event) => setMetricMode(event.target.value as "period" | "cohort")}
          >
            <option value="period">期间发生</option>
            <option value="cohort">同批追踪</option>
          </select>
        </label>
        {metricMode === "cohort" && (
          <label>
            观察窗口
            <select
              value={observationWindow}
              onChange={(event) => setObservationWindow(event.target.value)}
            >
              <option value="30">30 天</option>
              <option value="60">60 天</option>
              <option value="90">90 天</option>
              <option value="180">180 天</option>
              <option value="365">365 天</option>
            </select>
          </label>
        )}
        <label>
          来源
          <select value={source} onChange={(event) => setSource(event.target.value)}>
            <option value="">全部</option>
            {[
              ["DIRECT", "直接访问"],
              ["EMAIL", "邮件"],
              ["WHATSAPP", "WhatsApp"],
              ["WECHAT", "微信"],
              ["TRADE_SHOW", "展会"],
              ["PARTNER", "合作伙伴"],
              ["OTHER", "其他"],
            ].map(([value, label]) => (
              <option value={value} key={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          页面
          <select value={pageId} onChange={(event) => setPageId(event.target.value)}>
            <option value="">全部页面</option>
            {ctx.pages.map((page) => (
              <option value={page.id} key={page.id}>
                {page.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          负责人
          <select value={ownerId} onChange={(event) => setOwnerId(event.target.value)}>
            <option value="">全部负责人</option>
            {ctx.members
              .filter((member) => member.is_active !== false)
              .map((member) => (
                <option value={String(member.user_id)} key={String(member.id)}>
                  {String(member.email)}
                </option>
              ))}
          </select>
        </label>
        <label>
          活动
          <input
            value={campaign}
            onChange={(event) => setCampaign(event.target.value)}
            placeholder="例如 autumn-2026"
          />
        </label>
        <Button disabled={loading || !from || !to} onClick={() => void load()}>
          {loading ? <LoaderCircle className="spin" /> : <RefreshCw />}查看
        </Button>
      </section>
      {error && (
        <div className="owner-summary-error" role="alert">
          <AlertTriangle />
          更新失败：{error}。
          {summary
            ? `仍显示上次成功数据（截至 ${new Date(lastUpdatedAt).toLocaleString("zh-CN")}）。`
            : "当前没有可保留的数据。"}
          <button onClick={() => void load()}>重试</button>
        </div>
      )}
      {metricMode === "cohort" && summary?.range.cohort_cutoff_exclusive && (
        <p className="insight" role="status">
          同批成交和收入均归回询价创建批次；固定观察截止（不含该时刻）：
          {new Date(summary.range.cohort_cutoff_exclusive).toLocaleString("zh-CN")}
        </p>
      )}
      <div className="metric-grid four attribution-funnel">
        {(
          ["attributed_sessions", "page_views", "product_views", "cart_adds"] as AttributionMetric[]
        ).map((metric) => {
          const labels: Record<string, string> = {
            attributed_sessions: "归因访问会话",
            page_views: "页面浏览",
            product_views: "产品浏览",
            cart_adds: "加入采购清单",
          };
          return (
            <button
              className="metric-card"
              key={metric}
              onClick={() => void openDetail(metric, `${labels[metric]}明细`)}
            >
              <span>{labels[metric]}</span>
              <strong>
                {summary
                  ? (summary.access_funnel[metric as keyof AttributionSummary["access_funnel"]] ??
                    "—")
                  : "—"}
              </strong>
              <small>真实访问事件，同一归因口径</small>
              <ChevronRight />
            </button>
          );
        })}
      </div>
      <div className="metric-grid four">
        <button
          className="metric-card"
          onClick={() => void openDetail("created_inquiries", "本期新询价明细")}
        >
          <span>{metricMode === "cohort" ? "创建批次询价" : "期间新询价"}</span>
          <strong>{!summary ? "—" : summary.totals.created_inquiries}</strong>
          <small>
            {metricMode === "cohort" ? "作为后续成交追踪的固定批次" : "按询价创建时间计入期间"}
          </small>
          <ChevronRight />
        </button>
        <button
          className="metric-card"
          disabled={metricMode !== "cohort"}
          onClick={() => void openDetail("won_closed", "同批成交明细")}
        >
          <span>同批窗口内成交</span>
          <strong>
            {!summary || summary.totals.created_and_eventually_won == null
              ? "—"
              : summary.totals.created_and_eventually_won}
          </strong>
          <small>
            {metricMode === "cohort"
              ? `截至固定观察窗口：${observationWindow} 天`
              : "切换同批追踪后计算"}
          </small>
          <ChevronRight />
        </button>
        <button
          className="metric-card"
          disabled={metricMode !== "cohort"}
          onClick={() => void openDetail("created_inquiries", "同批询价与成交状态核对")}
        >
          <span>同批成交率</span>
          <strong>
            {!summary
              ? "—"
              : summary.totals.cohort_win_rate == null
                ? "—"
                : `${summary.totals.cohort_win_rate}%`}
          </strong>
          <small>不是本期结案率</small>
          <ChevronRight />
        </button>
        <button
          className="metric-card"
          onClick={() =>
            void openDetail("won_closed", metricMode === "cohort" ? "同批成交明细" : "期间成交明细")
          }
        >
          <span>{metricMode === "cohort" ? "归回创建批次成交" : "期间成交"}</span>
          <strong>{!summary ? "—" : summary.totals.won_closed}</strong>
          <small>
            {metricMode === "cohort" ? "在固定窗口内成交，归回创建批次" : "按成交结案时间"}
          </small>
          <ChevronRight />
        </button>
      </div>
      <section className="panel authoritative-revenue">
        <div>
          <p className="eyebrow">已确认成交收入</p>
          <h2>买家接受的冻结报价</h2>
          <p>只认买家已接受的正式报价版本；不使用询价意向金额，也不把不同币种相加。</p>
        </div>
        <div className="revenue-currencies">
          {!summary ? (
            <strong>—</strong>
          ) : revenueEntries.length ? (
            revenueEntries.map(([currency, amount]) => (
              <button
                key={currency}
                onClick={() =>
                  void openDetail(
                    "accepted_revenue",
                    `${currency} 已接受报价明细`,
                    undefined,
                    currency,
                  )
                }
              >
                <small>{currency}</small>
                <strong>
                  {Number(amount).toLocaleString("zh-CN", {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2,
                  })}
                </strong>
                <ChevronRight />
              </button>
            ))
          ) : (
            <span>
              <small>本期</small>
              <strong>尚无已接受报价</strong>
            </span>
          )}
        </div>
        <small>
          权威来源：accepted_quote_versions ·{" "}
          {metricMode === "cohort" ? "窗口内接受金额归回询价创建批次" : "按买家决定时间计入期间"}
        </small>
      </section>
      <section className="panel table-panel">
        <PanelHead title="来源明细" />
        {summary?.rows.length ? (
          <Table>
            <thead>
              <tr>
                <th>分组</th>
                <th>访问漏斗</th>
                <th>{metricMode === "cohort" ? "创建批次询价" : "期间新询价"}</th>
                <th>{metricMode === "cohort" ? "归回创建批次成交" : "同批窗口内成交"}</th>
                <th>同批成交率</th>
                <th>{metricMode === "cohort" ? "归回创建批次成交" : "期间成交"}</th>
                <th>已接受报价金额</th>
              </tr>
            </thead>
            <tbody>
              {summary.rows.map((row) => (
                <tr key={row.key}>
                  <td>
                    <strong>{row.label}</strong>
                  </td>
                  <td>
                    <div className="attribution-row-funnel" aria-label={`${row.label} 访问漏斗`}>
                      {(
                        [
                          ["attributed_sessions", "会话"],
                          ["page_views", "页面"],
                          ["product_views", "产品"],
                          ["cart_adds", "加购"],
                        ] as Array<[AttributionMetric, string]>
                      ).map(([metric, label]) => (
                        <button
                          className="table-number"
                          key={metric}
                          onClick={() =>
                            void openDetail(metric, `${row.label} · ${label}明细`, row)
                          }
                        >
                          <small>{label}</small>
                          {row[metric as keyof typeof row] as number}
                        </button>
                      ))}
                    </div>
                  </td>
                  <td>
                    <button
                      className="table-number"
                      onClick={() =>
                        void openDetail("created_inquiries", `${row.label} · 新询价`, row)
                      }
                    >
                      {row.created_inquiries}
                    </button>
                  </td>
                  <td>
                    {row.created_and_eventually_won == null ? (
                      "—"
                    ) : (
                      <button
                        className="table-number"
                        onClick={() =>
                          void openDetail("won_closed", `${row.label} · 同批成交`, row)
                        }
                      >
                        {row.created_and_eventually_won}
                      </button>
                    )}
                  </td>
                  <td>
                    {row.cohort_win_rate == null ? (
                      "—"
                    ) : (
                      <button
                        className="table-number"
                        onClick={() =>
                          void openDetail("created_inquiries", `${row.label} · 同批成交率核对`, row)
                        }
                      >
                        {row.cohort_win_rate}%
                      </button>
                    )}
                  </td>
                  <td>
                    <button
                      className="table-number"
                      onClick={() => void openDetail("won_closed", `${row.label} · 成交明细`, row)}
                    >
                      {row.won_closed}
                    </button>
                  </td>
                  <td>
                    <button
                      className="table-number"
                      onClick={() =>
                        void openDetail("accepted_revenue", `${row.label} · 已接受报价`, row)
                      }
                    >
                      {revenueText(row.accepted_quote_amounts)}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        ) : !loading && !error ? (
          <EmptyState
            title="这段时间还没有归因询价"
            description="创建带来源的客户链接并收到询价后，这里会出现结果。"
          />
        ) : null}
        <div className="metric-definition">
          <Info />
          <span>
            <strong>
              {metricMode === "cohort" ? "当前是同批追踪口径：" : "当前是期间发生口径："}
            </strong>
            {metricMode === "cohort"
              ? "询价、成交和收入归回询价创建批次，且只认固定观察截止点前发生的结果。"
              : "访问、询价、成交和收入均按所选期间内实际发生时间计入；同批追踪指标不在此口径计算。"}
            无分享链接的询价归为 DIRECT，SPAM 不计入；收入只认买家已接受的冻结报价并按币种分开。
          </span>
        </div>
      </section>
      {detailMetric && (
        <Modal
          title={detailTitle}
          onClose={() => {
            setDetailMetric("");
            setDetail(null);
          }}
        >
          <div className="attribution-detail-actions">
            <strong>{detailLoading ? "正在读取…" : `共 ${detail?.count || 0} 条权威记录`}</strong>
            <Button
              variant="secondary"
              disabled={!detailParams}
              onClick={() => void exportDetail()}
            >
              <Download />
              导出当前口径 CSV
            </Button>
          </div>
          {detailError && (
            <p className="form-error" role="alert">
              <AlertTriangle /> {detailError}
            </p>
          )}
          {exportError && (
            <p className="form-error" role="alert">
              <AlertTriangle /> {exportError}
            </p>
          )}
          {detail?.results.length ? (
            <div className="attribution-detail-list">
              {detail.results.map((item) => (
                <article
                  key={`${item.metric}-${item.inquiry?.id || item.buyer_session?.id}-${item.accepted_quote_version?.quote_number || item.tracking_event?.event_id || ""}`}
                >
                  {item.inquiry ? (
                    <>
                      <div>
                        <strong>
                          {item.inquiry.number} ·{" "}
                          {item.inquiry.buyer_company || item.inquiry.buyer_name}
                        </strong>
                        <Badge>{inquiryStatus[item.inquiry.status] || item.inquiry.status}</Badge>
                      </div>
                      <p>
                        {new Date(item.event_at).toLocaleString("zh-CN")} ·{" "}
                        {item.inquiry.attribution.source}
                        {item.inquiry.attribution.campaign
                          ? ` · ${item.inquiry.attribution.campaign}`
                          : ""}
                      </p>
                      {item.accepted_quote_version && (
                        <p>
                          <b>
                            {item.accepted_quote_version.currency}{" "}
                            {Number(item.accepted_quote_version.total_amount).toLocaleString(
                              "zh-CN",
                              {
                                minimumFractionDigits: 2,
                              },
                            )}
                          </b>{" "}
                          · {item.accepted_quote_version.quote_number} V
                          {item.accepted_quote_version.version}
                        </p>
                      )}
                      <small>
                        历史归因快照：{item.inquiry.attribution.page_name || "未分配页面"} ·{" "}
                        {item.inquiry.attribution.owner_label || "未分配负责人"} · 捕获于{" "}
                        {new Date(item.inquiry.attribution.captured_at).toLocaleString("zh-CN")}
                      </small>
                    </>
                  ) : item.buyer_session ? (
                    <>
                      <div>
                        <strong>会话 {item.buyer_session.anonymous_id}</strong>
                        <Badge>{item.buyer_session.identity_level}</Badge>
                      </div>
                      <p>
                        {new Date(item.event_at).toLocaleString("zh-CN")} ·{" "}
                        {item.buyer_session.attribution.source}
                        {item.tracking_event ? ` · ${item.tracking_event.event_type}` : ""}
                      </p>
                      <small>
                        访问归因快照：{item.buyer_session.attribution.page_name || "未分配页面"} ·{" "}
                        {item.buyer_session.attribution.owner_label || "未分配负责人"} · 捕获于{" "}
                        {new Date(item.buyer_session.attribution.captured_at).toLocaleString(
                          "zh-CN",
                        )}
                      </small>
                    </>
                  ) : null}
                </article>
              ))}
            </div>
          ) : !detailLoading ? (
            <EmptyState title="当前口径没有明细" description="筛选范围内没有符合权威条件的记录。" />
          ) : null}
          <div className="attribution-detail-actions">
            <Button
              variant="secondary"
              disabled={!detail?.previous || detailLoading}
              onClick={() => void loadDetailPage(detail?.previous)}
            >
              上一页
            </Button>
            <Button
              variant="secondary"
              disabled={!detail?.next || detailLoading}
              onClick={() => void loadDetailPage(detail?.next)}
            >
              下一页
            </Button>
          </div>
        </Modal>
      )}
    </>
  );
}

export function ProductsPage() {
  const ctx = useShowra();
  const canEdit = canEditProducts(ctx.organization?.role);
  const products = useMemo(() => ctx.products.map(uiProduct), [ctx.products]);
  const [query, setQuery] = useState(new URLSearchParams(window.location.search).get("q") || "");
  const productRouteParams = new URLSearchParams(window.location.search);
  const [publishedFrom, setPublishedFrom] = useState(
    productRouteParams.get("published_from") || "",
  );
  const [publishedTo, setPublishedTo] = useState(productRouteParams.get("published_to") || "");
  const initialStatus =
    {
      attention: "需处理",
      ready: "可发布",
    }[new URLSearchParams(window.location.search).get("status") || ""] || "全部状态";
  const [status, setStatus] = useState(initialStatus);
  const [categoryId, setCategoryId] = useState("");
  const [captureMode, setCaptureMode] = useState("全部模式");
  const [sortOrder, setSortOrder] = useState("UPDATED_DESC");
  const [viewMode, setViewMode] = useState<"PRODUCT" | "VARIANT">("PRODUCT");
  const [schema, setSchema] = useState<ProductTableSchema>({
    category_id: null,
    schema_version: 0,
    fixed_columns: [],
    dynamic_columns: [],
  });
  const [schemaLoading, setSchemaLoading] = useState(false);
  const [columnManagerOpen, setColumnManagerOpen] = useState(false);
  const [attributeModalOpen, setAttributeModalOpen] = useState(false);
  const [categoryModalOpen, setCategoryModalOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [attributeForm, setAttributeForm] = useState({
    display_name: "",
    key: "",
    data_type: "TEXT",
    canonical_unit: "",
  });
  const [categoryName, setCategoryName] = useState("");
  const [creating, setCreating] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [rowMenuId, setRowMenuId] = useState("");
  const [pendingBulkAction, setPendingBulkAction] = useState<"publish" | "archive" | "">("");
  const [lastPublishedIds, setLastPublishedIds] = useState<string[]>([]);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [localizationOpen, setLocalizationOpen] = useState(false);
  const [localizationLanguages, setLocalizationLanguages] = useState<Array<"zh-CN" | "en">>([]);
  const [localizationJobs, setLocalizationJobs] = useState<
    Array<{ job: RawJob; productId: string; language: "zh-CN" | "en" }>
  >([]);
  const [localizationBusy, setLocalizationBusy] = useState(false);
  const selectAllRef = useRef<HTMLInputElement>(null);
  const columnNodes = useRef(new Map<string, HTMLDivElement>());
  const previousColumnRects = useRef(new Map<string, DOMRect>());
  const loadSchema = async (selectedCategory = categoryId) => {
    setSchemaLoading(true);
    try {
      const schemaCategory = selectedCategory === "__uncategorized" ? "" : selectedCategory;
      const suffix = schemaCategory ? `?category_id=${encodeURIComponent(schemaCategory)}` : "";
      const next = await ctx.api<ProductTableSchema>(`/products/table-schema${suffix}`);
      setSchema(next);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "属性列加载失败");
    } finally {
      setSchemaLoading(false);
    }
  };
  useEffect(() => {
    void loadSchema(categoryId);
  }, [categoryId, ctx.organization?.id]);
  useEffect(() => {
    const adapting = ctx.products.some(
      (item) =>
        item.category_id === categoryId &&
        ["QUEUED", "PROCESSING"].includes(item.schema_state?.status || ""),
    );
    if (!adapting) return;
    const timer = window.setTimeout(() => void ctx.refresh(), 2500);
    return () => window.clearTimeout(timer);
  }, [categoryId, ctx.products]);
  const create = async () => {
    setCreating(true);
    try {
      const product = await ctx.api<RawProduct>("/products", {
        method: "POST",
        idempotencyKey: idempotencyKey("product"),
        body: JSON.stringify({
          capture_profile: "FAST",
          name: {
            value: "未命名产品",
            source_type: "declared",
            evidence_ids: [],
            confidence: 0,
            confirmation_status: "unconfirmed",
          },
          category_id: categoryId && categoryId !== "__uncategorized" ? categoryId : null,
        }),
      });
      await ctx.refresh();
      navigate(`/products/${product.id}`);
    } finally {
      setCreating(false);
    }
  };
  const rows = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    return products
      .filter((product) => {
        const searchable = [
          product.name,
          product.model,
          product.category,
          ...product.source.variants.map((variant) => String(variant.sku || "")),
        ]
          .join(" ")
          .toLowerCase();
        const categoryMatches =
          !categoryId ||
          (categoryId === "__uncategorized"
            ? !product.source.category_id
            : product.source.category_id === categoryId);
        return (
          (!normalizedQuery || searchable.includes(normalizedQuery)) &&
          (status === "全部状态" || product.status === status) &&
          (captureMode === "全部模式" || product.mode === captureMode) &&
          dateWithin(product.source.published_at, publishedFrom, publishedTo) &&
          categoryMatches
        );
      })
      .sort((left, right) => {
        if (sortOrder === "UPDATED_ASC")
          return left.source.updated_at.localeCompare(right.source.updated_at);
        if (sortOrder === "COMPLETENESS_ASC") return left.completeness - right.completeness;
        if (sortOrder === "COMPLETENESS_DESC") return right.completeness - left.completeness;
        return right.source.updated_at.localeCompare(left.source.updated_at);
      });
  }, [products, query, status, categoryId, captureMode, sortOrder]);
  const scopedColumns = useMemo(
    () =>
      schema.dynamic_columns
        .filter((column) => column.scope === viewMode)
        .sort((left, right) => left.position - right.position),
    [schema.dynamic_columns, viewMode],
  );
  const visibleColumns = scopedColumns.filter((column) => column.visible);
  const tableMotionKey = scopedColumns
    .map(
      (column) =>
        `${column.attribute_definition_id}:${column.position}:${column.width}:${column.visible}:${column.frozen}`,
    )
    .join("|");
  useLayoutEffect(() => {
    const nextRects = new Map<string, DOMRect>();
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const motionStyles = getComputedStyle(document.documentElement);
    const duration = Number.parseFloat(motionStyles.getPropertyValue("--motion-base")) || 220;
    const easing = motionStyles.getPropertyValue("--ease-standard").trim() || "ease";
    columnNodes.current.forEach((node, id) => {
      const next = node.getBoundingClientRect();
      nextRects.set(id, next);
      const previous = previousColumnRects.current.get(id);
      if (!previous || reducedMotion) return;
      const deltaX = previous.left - next.left;
      const deltaY = previous.top - next.top;
      if (Math.abs(deltaX) < 1 && Math.abs(deltaY) < 1) return;
      node.getAnimations().forEach((animation) => animation.cancel());
      node.animate(
        [{ transform: `translate(${deltaX}px, ${deltaY}px)` }, { transform: "translate(0, 0)" }],
        {
          duration,
          easing,
        },
      );
    });
    previousColumnRects.current = nextRects;
  }, [columnManagerOpen, scopedColumns]);
  const variantRows = rows.flatMap((product) =>
    product.source.variants.map((variant) => ({ product, variant })),
  );
  const visibleProductIds = useMemo(
    () =>
      Array.from(
        new Set(
          viewMode === "PRODUCT"
            ? rows.map((product) => product.id)
            : variantRows.map(({ product }) => product.id),
        ),
      ),
    [rows, variantRows, viewMode],
  );
  const selectedVisibleIds = visibleProductIds.filter((id) => selectedIds.has(id));
  const allVisibleSelected =
    visibleProductIds.length > 0 && selectedVisibleIds.length === visibleProductIds.length;
  useEffect(() => {
    if (selectAllRef.current)
      selectAllRef.current.indeterminate = selectedVisibleIds.length > 0 && !allVisibleSelected;
  }, [selectedVisibleIds.length, allVisibleSelected]);
  useEffect(() => {
    const visible = new Set(visibleProductIds);
    setSelectedIds((current) => {
      const next = new Set(Array.from(current).filter((id) => visible.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [visibleProductIds.join("|")]);
  const persistColumns = async (optimistic: DynamicColumn[]) => {
    if (!categoryId) return;
    setSchema({ ...schema, dynamic_columns: optimistic });
    try {
      const saved = await ctx.api<ProductTableSchema>("/products/table-schema", {
        method: "PATCH",
        body: JSON.stringify({
          category_id: categoryId,
          columns: optimistic.map((item) => ({
            attribute_definition_id: item.attribute_definition_id,
            visible: item.visible,
            position: item.position,
            width: item.width,
            frozen: item.frozen,
          })),
        }),
      });
      setSchema(saved);
      setMessage("列设置已保存");
    } catch (error) {
      setSchema(schema);
      setMessage(error instanceof Error ? error.message : "列设置保存失败");
    }
  };
  const saveColumnVisibility = (column: DynamicColumn, visible: boolean) => {
    const next = schema.dynamic_columns.map((item) =>
      item.attribute_definition_id === column.attribute_definition_id ? { ...item, visible } : item,
    );
    return persistColumns(next);
  };
  const moveColumn = (column: DynamicColumn, direction: -1 | 1) => {
    const scoped = schema.dynamic_columns
      .filter((item) => item.scope === viewMode)
      .sort((left, right) => left.position - right.position);
    const index = scoped.findIndex(
      (item) => item.attribute_definition_id === column.attribute_definition_id,
    );
    const target = scoped[index + direction];
    if (!target) return;
    const next = schema.dynamic_columns.map((item) => {
      if (item.attribute_definition_id === column.attribute_definition_id)
        return { ...item, position: target.position };
      if (item.attribute_definition_id === target.attribute_definition_id)
        return { ...item, position: column.position };
      return item;
    });
    void persistColumns(next);
  };
  const toggleFrozen = (column: DynamicColumn) => {
    const next = schema.dynamic_columns.map((item) => ({
      ...item,
      frozen:
        item.attribute_definition_id === column.attribute_definition_id ? !column.frozen : false,
    }));
    void persistColumns(next);
  };
  const resizeColumn = (column: DynamicColumn, width: number) => {
    const next = schema.dynamic_columns.map((item) =>
      item.attribute_definition_id === column.attribute_definition_id ? { ...item, width } : item,
    );
    void persistColumns(next);
  };
  const addAttribute = async (event: FormEvent) => {
    event.preventDefault();
    if (!categoryId || !attributeForm.display_name.trim()) return;
    setCreating(true);
    setMessage("");
    try {
      const result = await ctx.api<{
        affected_product_count: number;
        schema_version: number;
      }>(`/categories/${categoryId}/attributes`, {
        method: "POST",
        body: JSON.stringify({
          definition: {
            display_name: attributeForm.display_name.trim(),
            ...(attributeForm.key.trim() ? { key: attributeForm.key.trim() } : {}),
            scope: viewMode,
            data_type: attributeForm.data_type,
            canonical_unit: attributeForm.canonical_unit.trim(),
          },
          origin: "USER",
        }),
      });
      await Promise.all([loadSchema(categoryId), ctx.refresh()]);
      setMessage(
        `${attributeForm.display_name}已加入，正在适配 ${result.affected_product_count} 个商品`,
      );
      setAttributeModalOpen(false);
      setAttributeForm({
        display_name: "",
        key: "",
        data_type: "TEXT",
        canonical_unit: "",
      });
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "属性添加失败");
    } finally {
      setCreating(false);
    }
  };
  const addCategory = async (event: FormEvent) => {
    event.preventDefault();
    if (!categoryName.trim()) return;
    setCreating(true);
    try {
      const category = await ctx.api<{ id: string }>("/categories", {
        method: "POST",
        idempotencyKey: idempotencyKey("category"),
        body: JSON.stringify({ display_name: categoryName.trim() }),
      });
      await ctx.refresh();
      setCategoryId(category.id);
      setCategoryModalOpen(false);
      setCategoryName("");
      setMessage("分类已创建，可以添加第一列属性");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "分类创建失败");
    } finally {
      setCreating(false);
    }
  };
  const statusTabs = [
    { label: "全部", value: "全部状态", count: products.length },
    {
      label: "需处理",
      value: "需处理",
      count: products.filter((product) => product.status === "需处理").length,
    },
    {
      label: "可发布",
      value: "可发布",
      count: products.filter((product) => product.status === "可发布").length,
    },
    {
      label: "处理中",
      value: "处理中",
      count: products.filter((product) => product.status === "处理中").length,
    },
    {
      label: "已发布",
      value: "已发布",
      count: products.filter((product) => product.status === "已发布").length,
    },
    {
      label: "已暂停",
      value: "已暂停",
      count: products.filter((product) => product.status === "已暂停").length,
    },
    {
      label: "已归档",
      value: "已归档",
      count: products.filter((product) => product.status === "已归档").length,
    },
  ];
  const toggleProduct = (id: string, checked: boolean) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };
  const toggleAllVisible = (checked: boolean) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      visibleProductIds.forEach((id) => (checked ? next.add(id) : next.delete(id)));
      return next;
    });
  };
  const actionEligible = (product: RawProduct, action: string) => {
    if (action === "publish")
      return (
        product.status === "NEEDS_REVIEW" &&
        !productNeedsAttention(product) &&
        serverPublishBlockers(product).length === 0 &&
        productContractBlockers(product).length === 0 &&
        Boolean(String(product.name?.value || "").trim())
      );
    if (action === "pause") return product.status === "ACTIVE";
    if (action === "resume") return product.status === "PAUSED";
    if (action === "archive") return product.status !== "ARCHIVED";
    return action === "classify" && !product.category_id;
  };
  const selectedProducts = ctx.products.filter((product) =>
    selectedVisibleIds.includes(product.id),
  );
  const selectedSupports = (action: string) =>
    selectedProducts.some((product) => actionEligible(product, action));
  const runProductAction = async (ids: string[], action: string) => {
    const candidates = ctx.products.filter(
      (product) => ids.includes(product.id) && actionEligible(product, action),
    );
    const skipped = ids.length - candidates.length;
    if (!candidates.length) {
      setMessage("所选产品当前不支持此操作");
      return;
    }
    setBulkBusy(true);
    setMessage("");
    setRowMenuId("");
    try {
      const results = await Promise.allSettled(
        candidates.map((product) =>
          action === "classify"
            ? ctx.api(`/products/${product.id}/classify`, {
                method: "POST",
                idempotencyKey: idempotencyKey("classify"),
                body: "{}",
              })
            : ctx.api(`/products/${product.id}/${action}`, {
                method: "POST",
                body: JSON.stringify({ reason: "产品资产列表批量操作" }),
              }),
        ),
      );
      const succeeded = results.filter((result) => result.status === "fulfilled").length;
      const failed = results.length - succeeded;
      await ctx.refresh();
      if (action === "publish")
        setLastPublishedIds(
          candidates
            .filter((_, index) => results[index]?.status === "fulfilled")
            .map((product) => product.id),
        );
      setSelectedIds(new Set());
      setMessage(
        `${succeeded} 项操作成功${skipped ? `，${skipped} 项状态不适用` : ""}${failed ? `，${failed} 项失败` : ""}`,
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "批量操作失败");
    } finally {
      setBulkBusy(false);
      setPendingBulkAction("");
    }
  };
  const clearFilters = () => {
    setQuery("");
    setStatus("全部状态");
    setCategoryId("");
    setCaptureMode("全部模式");
    setSortOrder("UPDATED_DESC");
    setPublishedFrom("");
    setPublishedTo("");
  };
  const startLocalization = async (
    productIds = selectedVisibleIds,
    languages = localizationLanguages,
  ) => {
    if (!productIds.length || !languages.length) return;
    setLocalizationBusy(true);
    setMessage("");
    try {
      const result = await ctx.api<{ jobs: RawJob[] }>("/products/localizations/batch", {
        method: "POST",
        idempotencyKey: idempotencyKey("localize"),
        body: JSON.stringify({ product_ids: productIds, languages }),
      });
      const metadata = productIds.flatMap((productId) =>
        languages.map((language) => ({ productId, language })),
      );
      setLocalizationJobs(result.jobs.map((job, index) => ({ job, ...metadata[index] })));
      setLocalizationOpen(false);
      setMessage("多语言任务已提交；机器稿完成后仍需人工审核。 ");
    } catch (localizeError) {
      setMessage(localizeError instanceof Error ? localizeError.message : "多语言任务提交失败");
    } finally {
      setLocalizationBusy(false);
    }
  };
  useEffect(() => {
    if (
      !localizationJobs.some((item) =>
        ["QUEUED", "RUNNING", "FAILED_RETRYABLE"].includes(item.job.status),
      )
    )
      return;
    const timer = window.setInterval(() => {
      void Promise.all(
        localizationJobs.map(async (item) => ({
          ...item,
          job: await ctx.api<RawJob>(`/jobs/${item.job.id}`),
        })),
      )
        .then(async (items) => {
          setLocalizationJobs(items);
          if (
            items.every(
              (item) => !["QUEUED", "RUNNING", "FAILED_RETRYABLE"].includes(item.job.status),
            )
          )
            await ctx.refresh();
        })
        .catch(() => setMessage("任务进度暂时无法刷新，系统会继续重试。"));
    }, 2500);
    return () => window.clearInterval(timer);
  }, [localizationJobs.map((item) => `${item.job.id}:${item.job.status}`).join("|")]);
  const hasFilters =
    Boolean(query) ||
    status !== "全部状态" ||
    Boolean(categoryId) ||
    captureMode !== "全部模式" ||
    sortOrder !== "UPDATED_DESC" ||
    Boolean(publishedFrom) ||
    Boolean(publishedTo);
  return (
    <>
      <PageHeader
        eyebrow="产品资产"
        title="产品"
        description="AI 在后台持续完善商品，只有异常情况需要人工处理。"
        actions={
          canEdit ? (
            <>
              <Button variant="secondary" onClick={() => navigate("/products/image-review")}>
                <Images size={17} /> 批量审核图片
              </Button>
              <Button variant="secondary" onClick={() => navigate("/integrations")}>
                <Upload size={17} /> 批量导入
              </Button>
              <Button disabled={creating} onClick={() => void create()}>
                <Plus size={17} /> {creating ? "创建中…" : "新建产品"}
              </Button>
            </>
          ) : undefined
        }
      />
      <div className="tabs product-status-tabs" aria-label="产品状态">
        {statusTabs.map((item) => (
          <button
            key={item.value}
            className={status === item.value ? "active" : ""}
            onClick={() => setStatus(item.value)}
            aria-pressed={status === item.value}
          >
            {item.label} <b>{item.count}</b>
          </button>
        ))}
      </div>
      <section className="panel table-panel product-assets-panel">
        <div className="filterbar product-filterbar">
          <div className="searchbox">
            <Search />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索名称、型号或 SKU"
              aria-label="搜索产品"
            />
          </div>
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="状态筛选">
            <option>全部状态</option>
            <option>需处理</option>
            <option>可发布</option>
            <option>处理中</option>
            <option>已发布</option>
            <option>已暂停</option>
            <option>已归档</option>
            <option>草稿</option>
          </select>
          <select
            aria-label="品类筛选"
            value={categoryId}
            onChange={(event) => {
              setCategoryId(event.target.value);
              setColumnManagerOpen(false);
            }}
          >
            <option value="">全部品类</option>
            <option value="__uncategorized">待归类</option>
            {ctx.categories.map((category) => (
              <option key={category.id} value={category.id}>
                {category.display_name}
              </option>
            ))}
          </select>
          <select
            value={captureMode}
            onChange={(event) => setCaptureMode(event.target.value)}
            aria-label="建档模式筛选"
          >
            <option>全部模式</option>
            <option>快速</option>
            <option>精细</option>
          </select>
          <select
            value={sortOrder}
            onChange={(event) => setSortOrder(event.target.value)}
            aria-label="产品排序"
          >
            <option value="UPDATED_DESC">最近更新</option>
            <option value="UPDATED_ASC">最早更新</option>
            <option value="COMPLETENESS_ASC">完整度从低到高</option>
            <option value="COMPLETENESS_DESC">完整度从高到低</option>
          </select>
          {canEdit && (
            <Button variant="ghost" onClick={() => setCategoryModalOpen(true)}>
              <Plus size={17} /> 分类
            </Button>
          )}
          {categoryId && categoryId !== "__uncategorized" && (
            <>
              <div className="view-switch" aria-label="数据层级">
                <button
                  className={viewMode === "PRODUCT" ? "active" : ""}
                  onClick={() => setViewMode("PRODUCT")}
                >
                  SPU
                </button>
                <button
                  className={viewMode === "VARIANT" ? "active" : ""}
                  onClick={() => setViewMode("VARIANT")}
                >
                  SKU
                </button>
              </div>
              {canEdit && (
                <>
                  <Button variant="ghost" onClick={() => setColumnManagerOpen((value) => !value)}>
                    <Columns3 size={17} /> 列
                  </Button>
                  <Button variant="secondary" onClick={() => setAttributeModalOpen(true)}>
                    <Plus size={17} /> 属性
                  </Button>
                </>
              )}
            </>
          )}
          <span className="filter-count">
            {hasFilters ? `${rows.length} / ${products.length} 项` : `共 ${products.length} 项`}
          </span>
        </div>
        {hasFilters && (
          <div className="active-filter-row">
            <Filter size={14} />
            <span>正在显示筛选结果</span>
            <button onClick={clearFilters}>清除全部</button>
          </div>
        )}
        {canEdit && selectedVisibleIds.length > 0 && (
          <div className="bulk-actionbar" role="region" aria-label="批量操作">
            <strong>已选择 {selectedVisibleIds.length} 项</strong>
            <span>仅会处理符合当前状态的产品</span>
            <div>
              <Button
                disabled={
                  bulkBusy || !selectedProducts.some((product) => product.status === "NEEDS_REVIEW")
                }
                onClick={() => setPendingBulkAction("publish")}
              >
                <PackageCheck size={16} /> 批量发布
              </Button>
              <Button
                variant="ghost"
                disabled={bulkBusy || !selectedSupports("classify")}
                onClick={() => void runProductAction(selectedVisibleIds, "classify")}
              >
                <Sparkles size={16} /> 自动分类
              </Button>
              <Button variant="ghost" disabled={bulkBusy} onClick={() => setLocalizationOpen(true)}>
                <Globe2 size={16} /> 生成中英文稿
              </Button>
              <Button
                variant="ghost"
                disabled={bulkBusy || !selectedSupports("pause")}
                onClick={() => void runProductAction(selectedVisibleIds, "pause")}
              >
                <PauseCircle size={16} /> 暂停公开
              </Button>
              <Button
                variant="ghost"
                disabled={bulkBusy || !selectedSupports("resume")}
                onClick={() => void runProductAction(selectedVisibleIds, "resume")}
              >
                <PlayCircle size={16} /> 恢复发布
              </Button>
              <Button
                variant="danger"
                disabled={bulkBusy || !selectedSupports("archive")}
                onClick={() => setPendingBulkAction("archive")}
              >
                <Archive size={16} /> 归档
              </Button>
            </div>
          </div>
        )}
        {localizationOpen && selectedVisibleIds.length > 0 && (
          <section className="bulk-localization" aria-labelledby="bulk-localization-title">
            <div>
              <strong id="bulk-localization-title">
                为 {selectedVisibleIds.length} 个产品生成多语言稿
              </strong>
              <small>机器生成完成不等于已经发布，必须由团队人工审核。</small>
            </div>
            <div>
              {(["zh-CN", "en"] as const).map((language) => (
                <label key={language}>
                  <input
                    type="checkbox"
                    checked={localizationLanguages.includes(language)}
                    onChange={(event) =>
                      setLocalizationLanguages((current) =>
                        event.target.checked
                          ? [...current, language]
                          : current.filter((item) => item !== language),
                      )
                    }
                  />
                  {language === "zh-CN" ? "简体中文" : "English"}
                </label>
              ))}
            </div>
            <Button
              disabled={localizationBusy || localizationLanguages.length === 0}
              onClick={() => void startLocalization()}
            >
              {localizationBusy ? <LoaderCircle className="spin" /> : <Globe2 />}开始生成
            </Button>
            <button
              type="button"
              onClick={() => setLocalizationOpen(false)}
              aria-label="关闭多语言设置"
            >
              <XCircle />
            </button>
          </section>
        )}
        {localizationJobs.length > 0 && (
          <section className="localization-progress" aria-labelledby="localization-progress-title">
            <div>
              <strong id="localization-progress-title">多语言任务进度</strong>
              <small>成功表示机器稿已生成，当前统一标记为“待人工审核”。</small>
            </div>
            {localizationJobs.map((item) => {
              const product = ctx.products.find((candidate) => candidate.id === item.productId);
              const failed = ["FAILED_FINAL", "CANCELED"].includes(item.job.status);
              return (
                <article key={item.job.id}>
                  <span>
                    <strong>{String(product?.name.value || "产品")}</strong>
                    <small>{item.language === "zh-CN" ? "简体中文" : "English"}</small>
                  </span>
                  <Badge
                    tone={failed ? "danger" : item.job.status === "SUCCEEDED" ? "warning" : "info"}
                  >
                    {item.job.status === "SUCCEEDED"
                      ? "待人工审核"
                      : jobStatus[item.job.status] || item.job.status}
                  </Badge>
                  {failed && (
                    <Button
                      variant="secondary"
                      onClick={() => void startLocalization([item.productId], [item.language])}
                    >
                      重试
                    </Button>
                  )}
                </article>
              );
            })}
          </section>
        )}
        <div className="table-status" aria-live="polite">
          {schemaLoading ? (
            <span>
              <LoaderCircle className="spin" /> 正在同步属性列
            </span>
          ) : message ? (
            <span>{message}</span>
          ) : categoryId && categoryId !== "__uncategorized" ? (
            <span>属性模板 v{schema.schema_version}</span>
          ) : categoryId === "__uncategorized" ? (
            <span>待归类产品需要先确定品类，之后才会应用动态属性模板</span>
          ) : (
            <span>选择分类后显示动态属性</span>
          )}
        </div>
        {lastPublishedIds.length > 0 && (
          <div className="active-filter-row" role="status">
            <CheckCircle2 size={16} />
            <span>{lastPublishedIds.length} 个产品已发布，可立即查看或暂停公开。</span>
            <Button
              variant="secondary"
              onClick={() => navigate(`/products/${lastPublishedIds[0]}`)}
            >
              查看产品
            </Button>
            <Button
              variant="ghost"
              disabled={bulkBusy}
              onClick={() => void runProductAction(lastPublishedIds, "pause")}
            >
              暂停公开
            </Button>
          </div>
        )}
        {columnManagerOpen && (
          <div className="column-manager" aria-label="列设置">
            {scopedColumns.length ? (
              scopedColumns.map((column) => (
                <div
                  className="column-option"
                  key={column.attribute_definition_id}
                  ref={(node) => {
                    if (node) columnNodes.current.set(column.attribute_definition_id, node);
                    else columnNodes.current.delete(column.attribute_definition_id);
                  }}
                >
                  <label>
                    <input
                      type="checkbox"
                      checked={column.visible}
                      onChange={(event) => void saveColumnVisibility(column, event.target.checked)}
                    />
                    <span>{column.display_name}</span>
                    <small>{column.unit || column.data_type}</small>
                  </label>
                  <span className="column-actions">
                    <select
                      className="column-width"
                      value={column.width <= 128 ? 120 : column.width >= 200 ? 240 : 160}
                      onChange={(event) => resizeColumn(column, Number(event.target.value))}
                      aria-label={`${column.display_name}列宽`}
                    >
                      <option value="120">窄</option>
                      <option value="160">中</option>
                      <option value="240">宽</option>
                    </select>
                    <button
                      onClick={() => moveColumn(column, -1)}
                      aria-label={`左移${column.display_name}`}
                    >
                      <ArrowLeft />
                    </button>
                    <button
                      onClick={() => moveColumn(column, 1)}
                      aria-label={`右移${column.display_name}`}
                    >
                      <ArrowRight />
                    </button>
                    <button
                      className={column.frozen ? "active" : ""}
                      onClick={() => toggleFrozen(column)}
                      aria-label={`${column.frozen ? "取消固定" : "固定"}${column.display_name}`}
                    >
                      <Pin />
                    </button>
                  </span>
                </div>
              ))
            ) : (
              <span className="column-empty">当前层级还没有属性列</span>
            )}
          </div>
        )}
        {(viewMode === "PRODUCT" ? rows.length : variantRows.length) ? (
          <Table
            className="product-assets-table"
            key={`${viewMode}:${categoryId}:${tableMotionKey}`}
          >
            <thead>
              <tr>
                <th>
                  <label className="checkbox-hit">
                    <input
                      ref={selectAllRef}
                      type="checkbox"
                      disabled={!canEdit}
                      checked={allVisibleSelected}
                      onChange={(event) => toggleAllVisible(event.target.checked)}
                      aria-label={`选择当前 ${visibleProductIds.length} 项`}
                    />
                  </label>
                </th>
                <th className="sticky-product-column">产品</th>
                {viewMode === "VARIANT" && <th>SKU</th>}
                {visibleColumns.map((column) => (
                  <th
                    key={column.attribute_definition_id}
                    className={column.frozen ? "frozen-dynamic-column" : ""}
                    style={{ minWidth: column.width }}
                  >
                    <span className="dynamic-column-title">
                      {column.display_name}
                      {column.unit && <small>{column.unit}</small>}
                    </span>
                  </th>
                ))}
                <th>状态</th>
                {viewMode === "PRODUCT" && <th>完整度</th>}
                {viewMode === "PRODUCT" && <th>建档模式</th>}
                <th>最近更新</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {viewMode === "PRODUCT"
                ? rows.map((p) => (
                    <tr
                      key={p.id}
                      className={selectedIds.has(p.id) ? "selected" : ""}
                      onClick={() => navigate(`/products/${p.id}`)}
                    >
                      <td onClick={(e) => e.stopPropagation()}>
                        <label className="checkbox-hit">
                          <input
                            type="checkbox"
                            disabled={!canEdit}
                            checked={selectedIds.has(p.id)}
                            onChange={(event) => toggleProduct(p.id, event.target.checked)}
                            aria-label={`选择 ${p.name}`}
                          />
                        </label>
                      </td>
                      <td className="sticky-product-column">
                        <div className="product-cell">
                          <ProductThumb tone={p.tone} asset={p.asset} />
                          <span>
                            <strong>{p.name}</strong>
                            <small>
                              {p.model} · {p.category}
                            </small>
                          </span>
                        </div>
                      </td>
                      {visibleColumns.map((column) => (
                        <td
                          key={column.attribute_definition_id}
                          className={column.frozen ? "frozen-dynamic-column" : ""}
                        >
                          <DynamicProductValue product={p.source} column={column} />
                        </td>
                      ))}
                      <td>
                        <Badge>{p.status}</Badge>
                      </td>
                      <td>
                        <Progress value={p.completeness} />
                      </td>
                      <td>{p.mode}</td>
                      <td>{p.updated}</td>
                      <td className="row-actions-cell" onClick={(event) => event.stopPropagation()}>
                        {canEdit && (
                          <button
                            className="icon-button"
                            aria-label={`${p.name}更多操作`}
                            aria-expanded={rowMenuId === p.id}
                            onClick={() =>
                              setRowMenuId((current) => (current === p.id ? "" : p.id))
                            }
                          >
                            <MoreHorizontal />
                          </button>
                        )}
                        {rowMenuId === p.id && (
                          <ProductRowMenu
                            product={p.source}
                            onClose={() => setRowMenuId("")}
                            onAction={(action) => {
                              if (action === "archive" || action === "publish") {
                                setSelectedIds(new Set([p.id]));
                                setPendingBulkAction(action);
                              } else void runProductAction([p.id], action);
                            }}
                          />
                        )}
                      </td>
                    </tr>
                  ))
                : variantRows.map(({ product, variant }) => (
                    <tr
                      key={variant.id}
                      className={selectedIds.has(product.id) ? "selected" : ""}
                      onClick={() => navigate(`/products/${product.id}`)}
                    >
                      <td onClick={(event) => event.stopPropagation()}>
                        <label className="checkbox-hit">
                          <input
                            type="checkbox"
                            disabled={!canEdit}
                            checked={selectedIds.has(product.id)}
                            onChange={(event) => toggleProduct(product.id, event.target.checked)}
                            aria-label={`选择 ${variant.sku}`}
                          />
                        </label>
                      </td>
                      <td className="sticky-product-column">
                        <div className="product-cell compact">
                          <ProductThumb tone={product.tone} asset={product.asset} />
                          <span>
                            <strong>{product.name}</strong>
                            <small>{product.model}</small>
                          </span>
                        </div>
                      </td>
                      <td>
                        <strong>{variant.sku}</strong>
                      </td>
                      {visibleColumns.map((column) => (
                        <td
                          key={column.attribute_definition_id}
                          className={column.frozen ? "frozen-dynamic-column" : ""}
                        >
                          <DynamicVariantValue variant={variant} column={column} />
                        </td>
                      ))}
                      <td>
                        <Badge>{String(variant.status || "ACTIVE")}</Badge>
                      </td>
                      <td>{product.updated}</td>
                      <td className="row-actions-cell" onClick={(event) => event.stopPropagation()}>
                        {canEdit && (
                          <button
                            className="icon-button"
                            aria-label={`${variant.sku}更多操作`}
                            aria-expanded={rowMenuId === variant.id}
                            onClick={() =>
                              setRowMenuId((current) => (current === variant.id ? "" : variant.id))
                            }
                          >
                            <MoreHorizontal />
                          </button>
                        )}
                        {rowMenuId === variant.id && (
                          <ProductRowMenu
                            product={product.source}
                            onClose={() => setRowMenuId("")}
                            onAction={(action) => {
                              if (action === "archive" || action === "publish") {
                                setSelectedIds(new Set([product.id]));
                                setPendingBulkAction(action);
                              } else void runProductAction([product.id], action);
                            }}
                          />
                        )}
                      </td>
                    </tr>
                  ))}
            </tbody>
          </Table>
        ) : (
          <EmptyState
            title="没有匹配的产品"
            description="调整搜索词或清除筛选条件后重试。"
            action={
              <Button
                variant="secondary"
                onClick={() => {
                  clearFilters();
                }}
              >
                清除筛选
              </Button>
            }
          />
        )}
      </section>
      {pendingBulkAction && (
        <Modal
          title={pendingBulkAction === "publish" ? "发布所选产品？" : "归档所选产品？"}
          onClose={() => setPendingBulkAction("")}
        >
          <div className="confirm-dialog-content">
            {pendingBulkAction === "publish" ? (
              <>
                <p>
                  将发布 {selectedVisibleIds.length}{" "}
                  个产品。发布后，所有包含这些产品的公开目录和客户专属页都可能立即向访客展示。
                </p>
                {selectedProducts.flatMap((product) => [
                  ...serverPublishBlockers(product),
                  ...productContractBlockers(product),
                ]).length > 0 && (
                  <div className="blocking">
                    <AlertTriangle />
                    <span>
                      <strong>服务端仍有发布阻断项</strong>
                      <small>
                        {Array.from(
                          new Set(
                            selectedProducts.flatMap((product) => [
                              ...serverPublishBlockers(product),
                              ...productContractBlockers(product),
                            ]),
                          ),
                        ).join("；")}
                      </small>
                    </span>
                  </div>
                )}
              </>
            ) : (
              <p>
                将归档 {selectedVisibleIds.length}{" "}
                个产品。归档后不会再出现在公开页面中，且不能直接恢复。
              </p>
            )}
            <div>
              <Button variant="secondary" onClick={() => setPendingBulkAction("")}>
                取消
              </Button>
              <Button
                variant={pendingBulkAction === "publish" ? "primary" : "danger"}
                disabled={
                  bulkBusy ||
                  selectedProducts.flatMap((product) => [
                    ...serverPublishBlockers(product),
                    ...productContractBlockers(product),
                  ]).length > 0
                }
                onClick={() => void runProductAction(selectedVisibleIds, pendingBulkAction)}
              >
                {bulkBusy ? "处理中…" : pendingBulkAction === "publish" ? "确认发布" : "确认归档"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
      {attributeModalOpen && (
        <Modal
          title={`添加${viewMode === "PRODUCT" ? "SPU" : "SKU"}属性`}
          onClose={() => setAttributeModalOpen(false)}
        >
          <form className="dynamic-attribute-form" onSubmit={addAttribute}>
            <label>
              属性名称
              <input
                autoFocus
                required
                value={attributeForm.display_name}
                onChange={(event) =>
                  setAttributeForm({ ...attributeForm, display_name: event.target.value })
                }
                placeholder="例如：回报率"
              />
            </label>
            <label>
              属性键（可选）
              <input
                value={attributeForm.key}
                onChange={(event) =>
                  setAttributeForm({ ...attributeForm, key: event.target.value })
                }
                placeholder="自动生成"
              />
            </label>
            <div>
              <label>
                数据类型
                <select
                  value={attributeForm.data_type}
                  onChange={(event) =>
                    setAttributeForm({ ...attributeForm, data_type: event.target.value })
                  }
                >
                  <option value="TEXT">文本</option>
                  <option value="NUMBER">数值</option>
                  <option value="BOOLEAN">是/否</option>
                  <option value="ENUM">单选</option>
                  <option value="MULTI_ENUM">多选</option>
                  <option value="DATE">日期</option>
                </select>
              </label>
              <label>
                标准单位
                <input
                  value={attributeForm.canonical_unit}
                  onChange={(event) =>
                    setAttributeForm({
                      ...attributeForm,
                      canonical_unit: event.target.value,
                    })
                  }
                  placeholder="例如：Hz"
                />
              </label>
            </div>
            <Button disabled={creating}>{creating ? "添加中…" : "添加并适配旧商品"}</Button>
          </form>
        </Modal>
      )}
      {categoryModalOpen && (
        <Modal title="创建分类" onClose={() => setCategoryModalOpen(false)}>
          <form className="dynamic-attribute-form" onSubmit={addCategory}>
            <label>
              分类名称
              <input
                autoFocus
                required
                value={categoryName}
                onChange={(event) => setCategoryName(event.target.value)}
                placeholder="例如：鼠标"
              />
            </label>
            <Button disabled={creating}>{creating ? "创建中…" : "创建分类"}</Button>
          </form>
        </Modal>
      )}
    </>
  );
}

function ProductRowMenu({
  product,
  onClose,
  onAction,
}: {
  product: RawProduct;
  onClose: () => void;
  onAction: (action: string) => void;
}) {
  useEffect(() => {
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [onClose]);
  return (
    <div className="row-action-menu" role="menu">
      <button
        role="menuitem"
        onClick={() => {
          onClose();
          navigate(`/products/${product.id}`);
        }}
      >
        <Eye /> 查看详情
      </button>
      {!product.category_id && (
        <button role="menuitem" onClick={() => onAction("classify")}>
          <Sparkles /> 自动分类
        </button>
      )}
      {product.status === "NEEDS_REVIEW" && !productNeedsAttention(product) && (
        <button role="menuitem" onClick={() => onAction("publish")}>
          <PackageCheck /> 发布产品
        </button>
      )}
      {product.status === "ACTIVE" && (
        <button role="menuitem" onClick={() => onAction("pause")}>
          <PauseCircle /> 暂停公开
        </button>
      )}
      {product.status === "PAUSED" && (
        <button role="menuitem" onClick={() => onAction("resume")}>
          <PlayCircle /> 恢复发布
        </button>
      )}
      {product.status !== "ARCHIVED" && (
        <button className="danger" role="menuitem" onClick={() => onAction("archive")}>
          <Archive /> 归档产品
        </button>
      )}
    </div>
  );
}

function DynamicProductValue({ product, column }: { product: RawProduct; column: DynamicColumn }) {
  const value = product.attributes.find(
    (item) => String(item.attribute_definition) === column.attribute_definition_id,
  );
  const adapting = ["QUEUED", "PROCESSING"].includes(product.schema_state?.status || "");
  return <DynamicValue value={value} adapting={!value && adapting} />;
}

function DynamicVariantValue({
  variant,
  column,
}: {
  variant: RawProduct["variants"][number];
  column: DynamicColumn;
}) {
  const value = variant.attribute_values.find(
    (item) => item.attribute_definition.id === column.attribute_definition_id,
  );
  return <DynamicValue value={value} adapting={!value} />;
}

function DynamicValue({
  value,
  adapting,
}: {
  value?: { value: unknown; unit: string; value_status: string };
  adapting: boolean;
}) {
  const status = value?.value_status || (adapting ? "PROCESSING" : "MISSING");
  if (status === "PROCESSING")
    return (
      <span className="dynamic-value processing" title="正在从已有证据补全">
        <LoaderCircle className="spin" />
      </span>
    );
  if (status === "FAILED")
    return (
      <span className="dynamic-value failed" title="适配失败">
        <XCircle />
      </span>
    );
  if (status === "NOT_APPLICABLE")
    return (
      <span className="dynamic-value muted" title="不适用于该商品">
        不适用
      </span>
    );
  if (status === "MISSING" || value?.value == null)
    return (
      <span className="dynamic-value missing" title="现有证据中没有该属性">
        —
      </span>
    );
  const text = Array.isArray(value.value)
    ? value.value.join("、")
    : typeof value.value === "object"
      ? JSON.stringify(value.value)
      : String(value.value);
  return (
    <span className="dynamic-value present">
      {text}
      {value.unit ? ` ${value.unit}` : ""}
    </span>
  );
}

type ThreeDPreflight = {
  asset_kind: "3d" | "3d-high-quality";
  required_angles: number;
  available_angles: number;
  missing_angles: string[];
  angle_evidence: Array<Record<string, unknown>>;
  unlabeled: Array<Record<string, unknown>>;
  fixture_sequence_simulation: boolean;
  capture_guidance: string[];
  capture_action: { label: string; url: string };
  provider: {
    key: string;
    name: string;
    actual_provider: string;
    paid: boolean;
    feature_enabled: boolean;
    configured: boolean;
  };
  cost_estimate: { currency: string; min: string; max: string; disclaimer: string };
  estimated_seconds: { min: number; max: number };
  requires_cost_confirmation: boolean;
  can_generate: boolean;
  paid_provider_boundary: string;
};

export function ProductReviewPage() {
  const ctx = useShowra();
  const canEdit = canEditProducts(ctx.organization?.role);
  const product = ctx.products.find((item) => item.id === currentPathId());
  const [tab, setTab] = useState(() =>
    new URLSearchParams(window.location.search).get("tab") === "translations"
      ? "多语言"
      : "产品信息",
  );
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [selectedAssetId, setSelectedAssetId] = useState("");
  const [name, setName] = useState("");
  const [model, setModel] = useState("");
  const [description, setDescription] = useState("");
  const [reviewCategoryId, setReviewCategoryId] = useState("");
  const [commercialTerms, setCommercialTerms] = useState<Record<string, string>>({});
  const [certificationsText, setCertificationsText] = useState("");
  const [sellingPointsText, setSellingPointsText] = useState("");
  const [assetDeletePending, setAssetDeletePending] = useState(false);
  const [assetVisibilityBusy, setAssetVisibilityBusy] = useState("");
  const [factBusy, setFactBusy] = useState("");
  const [reviewFocusId, setReviewFocusId] = useState("");
  const [publishPending, setPublishPending] = useState(false);
  const [publishedNow, setPublishedNow] = useState(false);
  const [threeDRequest, setThreeDRequest] = useState<"3d" | "3d-high-quality" | "">("");
  const [threeDJob, setThreeDJob] = useState<RawJob | null>(null);
  const [threeDProvider, setThreeDProvider] = useState<"fixture_3d" | "default">("fixture_3d");
  const [threeDScenario, setThreeDScenario] = useState("success");
  const [threeDPreflight, setThreeDPreflight] = useState<ThreeDPreflight | null>(null);
  const [threeDPreflightLoading, setThreeDPreflightLoading] = useState(false);
  const [threeDCostConfirmed, setThreeDCostConfirmed] = useState(false);
  useEffect(() => {
    if (!product) return;
    setName(product.name.value || "");
    setModel(product.model_number.value || "");
    setDescription(product.description.value || "");
    setReviewCategoryId(product.category_id || "");
    setCommercialTerms(
      Object.fromEntries(
        Object.entries(product.commercial_terms || {}).map(([key, value]) => [
          key,
          value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value),
        ]),
      ),
    );
    setCertificationsText(product.certifications.join("\n"));
    setSellingPointsText(product.selling_points.join("\n"));
    setSelectedAssetId(product.assets[0]?.id || "");
  }, [product?.id, product?.updated_at]);
  useEffect(() => {
    if (!["QUEUED", "PROCESSING"].includes(product?.schema_state?.status || "")) return;
    const timer = window.setTimeout(() => void ctx.refresh(), 2500);
    return () => window.clearTimeout(timer);
  }, [product?.schema_state?.status, product?.schema_state?.updated_at]);
  const tabs = ["概览", "产品信息", "商业信息", "多语言", "素材", "发布预览"];
  if (!product)
    return (
      <EmptyState
        title="未找到产品"
        description="产品可能已被移除，或你没有访问权限。"
        action={<Button onClick={() => navigate("/products")}>返回产品列表</Button>}
      />
    );
  const mapped = uiProduct(product);
  const selectedAsset =
    product.assets.find((item) => item.id === selectedAssetId) || product.assets[0];
  const openAssetId = async (assetId: string | undefined, fileName = "asset", download = false) => {
    if (!assetId) return;
    try {
      const blob = await assetBlob(assetId);
      const url = URL.createObjectURL(blob);
      if (download) {
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = fileName;
        anchor.click();
      } else window.open(url, "_blank", "noopener,noreferrer");
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "素材读取失败");
    }
  };
  const openAsset = (asset: RawProduct["assets"][number] | undefined, download = false) =>
    openAssetId(asset?.id, asset?.storage_key.split("/").pop() || "asset", download);
  const showAsset = (download = false) => openAsset(selectedAsset, download);
  const deleteAsset = async () => {
    if (!selectedAsset?.generated) return;
    setBusy(true);
    try {
      await ctx.api(`/products/${product.id}/assets/${selectedAsset.id}`, {
        method: "DELETE",
      });
      await ctx.refresh();
      setSelectedAssetId("");
      setMessage("生成素材已删除");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "删除失败");
    } finally {
      setBusy(false);
      setAssetDeletePending(false);
    }
  };
  const commercialPayload = () => {
    const numericKeys = new Set(["moq", "price", "price_min", "price_max", "lead_time_days"]);
    const booleanKeys = new Set(["sample_supported"]);
    return Object.fromEntries(
      Object.entries(commercialTerms)
        .filter(([key, value]) => !key.startsWith("_") && value.trim() !== "")
        .map(([key, value]) => [
          key,
          typeof product.commercial_terms[key] === "object" &&
          value === JSON.stringify(product.commercial_terms[key])
            ? product.commercial_terms[key]
            : booleanKeys.has(key)
              ? value === "true"
              : numericKeys.has(key) && Number.isFinite(Number(value))
                ? Number(value)
                : value.trim(),
        ]),
    );
  };
  const save = async () => {
    setBusy(true);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: { ...product.name, value: name },
          model_number: { ...product.model_number, value: model },
          description: { ...product.description, value: description },
          category_id: reviewCategoryId || null,
          commercial_terms: commercialPayload(),
          completeness: {
            ...product.completeness,
            risk_status: "NORMAL",
            risk_reasons: [],
          },
        }),
      });
      await ctx.refresh();
      setSaved(true);
      setMessage("草稿已保存");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "保存失败");
    } finally {
      setBusy(false);
    }
  };
  const classify = async () => {
    setBusy(true);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/classify`, {
        method: "POST",
        idempotencyKey: idempotencyKey("classify"),
        body: "{}",
      });
      setMessage("自动分类正在后台处理");
      window.setTimeout(() => void ctx.refresh(), 2500);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "自动分类失败");
    } finally {
      setBusy(false);
    }
  };
  const transitionProduct = async (action: "pause" | "resume") => {
    setBusy(true);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/${action}`, {
        method: "POST",
        body: JSON.stringify({ reason: "产品详情页状态操作" }),
      });
      await ctx.refresh();
      setMessage(action === "pause" ? "产品已暂停公开" : "产品已恢复发布");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "状态更新失败");
    } finally {
      setBusy(false);
    }
  };
  const updateAttributeStatus = async (
    attribute: RawProduct["attributes"][number],
    confirmationStatus: "confirmed" | "unknown",
  ) => {
    setFactBusy(attribute.id);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/facts/${attribute.key}`, {
        method: "POST",
        body: JSON.stringify({
          value: confirmationStatus === "unknown" ? null : attribute.value,
          confirmation_status: confirmationStatus,
        }),
      });
      await ctx.refresh();
      setMessage(
        confirmationStatus === "confirmed"
          ? `${attribute.display_name}已确认`
          : `${attribute.display_name}已标记为未知`,
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "字段状态更新失败");
    } finally {
      setFactBusy("");
    }
  };
  const updateTopLevelFactStatus = async (
    fieldKey: "name" | "model_number" | "description",
    value: string,
    confirmationStatus: "confirmed" | "unknown",
  ) => {
    setFactBusy(fieldKey);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/facts/${fieldKey}`, {
        method: "POST",
        body: JSON.stringify({
          value: confirmationStatus === "unknown" ? null : value.trim(),
          confirmation_status: confirmationStatus,
        }),
      });
      await ctx.refresh();
      if (confirmationStatus === "unknown" && fieldKey === "description") setDescription("");
      setMessage(
        confirmationStatus === "confirmed"
          ? `${fieldKey === "name" ? "产品名称" : fieldKey === "model_number" ? "型号" : "产品说明"}已确认`
          : "产品说明已标记为未知，可在发布后补充",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "字段状态更新失败");
    } finally {
      setFactBusy("");
    }
  };
  const commercialFactValue = (fieldKey: CommercialFactKey) => {
    if (fieldKey === "certifications" || fieldKey === "selling_points") {
      const source = fieldKey === "certifications" ? certificationsText : sellingPointsText;
      return source
        .split(/[\n,，]/)
        .map((item) => item.trim())
        .filter(Boolean);
    }
    const value = commercialTerms[fieldKey] || "";
    if (["price", "price_min", "price_max", "moq", "lead_time_days"].includes(fieldKey))
      return value !== "" && Number.isFinite(Number(value)) ? Number(value) : value;
    return value.trim();
  };
  const updateCommercialFactStatus = async (
    fieldKey: CommercialFactKey,
    confirmationStatus: "confirmed" | "unknown",
  ) => {
    const value = commercialFactValue(fieldKey);
    if (
      confirmationStatus === "confirmed" &&
      (value === "" || (Array.isArray(value) && value.length === 0))
    ) {
      setMessage(`请先填写${commercialFactFields.find(([key]) => key === fieldKey)?.[1]}。`);
      return;
    }
    setFactBusy(`commercial-${fieldKey}`);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/commercial-facts/${fieldKey}`, {
        method: "POST",
        body: JSON.stringify({
          value,
          confirmation_status: confirmationStatus,
          source_type: "declared",
        }),
      });
      await ctx.refresh();
      setMessage(
        `${commercialFactFields.find(([key]) => key === fieldKey)?.[1]}已${confirmationStatus === "confirmed" ? "确认" : "标记为未知"}`,
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "商业信息状态更新失败");
    } finally {
      setFactBusy("");
    }
  };
  const updateAssetVisibility = async (
    asset: RawProduct["assets"][number],
    publicVisibility: "PUBLIC" | "PRIVATE",
  ) => {
    if (asset.qa_status === "FAILED") return;
    setAssetVisibilityBusy(asset.id);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/assets/${asset.id}/visibility`, {
        method: "POST",
        body: JSON.stringify({ public_visibility: publicVisibility }),
      });
      await ctx.refresh();
      setMessage(publicVisibility === "PUBLIC" ? "素材已公开给买家" : "素材已改为仅内部可见");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "素材可见范围更新失败");
    } finally {
      setAssetVisibilityBusy("");
    }
  };
  const confirmedCommercialFields = new Set(
    Array.isArray(product.commercial_terms?._confirmed_fields)
      ? product.commercial_terms._confirmed_fields.map(String)
      : [],
  );
  const clientPublishBlockers = [
    ...productContractBlockers(product),
    !name.trim() ? "商品名称不能为空。" : "",
    name !== String(product.name.value || "") ? "商品名称修改后尚未人工确认。" : "",
    model !== String(product.model_number.value || "") ? "产品型号修改后尚未人工确认。" : "",
    ...commercialFactFields.map(([fieldKey, label]) => {
      const persisted =
        fieldKey === "certifications"
          ? product.certifications
          : fieldKey === "selling_points"
            ? product.selling_points
            : (product.commercial_terms[fieldKey] ?? "");
      return JSON.stringify(commercialFactValue(fieldKey)) !== JSON.stringify(persisted) &&
        confirmedCommercialFields.has(fieldKey)
        ? `${label}修改后尚未重新确认。`
        : "";
    }),
  ];
  const hardPublishBlockers = Array.from(
    new Set([...serverPublishBlockers(product), ...clientPublishBlockers].filter(Boolean)),
  );
  const topLevelFacts = [product.name, product.model_number, product.description];
  const riskReasons = Array.isArray(product.completeness?.risk_reasons)
    ? product.completeness.risk_reasons.map(String)
    : [];
  const needsAttention = productNeedsAttention(product);
  const reviewItems: Array<{ id: string; label: string; reason: string }> = [
    ...hardPublishBlockers.map((reason) => ({ id: "name", label: "产品名称", reason })),
    ...riskReasons.map((reason, index) => ({
      id: index === 0 ? "name" : `risk-${index}`,
      label: "识别异常",
      reason,
    })),
    ...(needsAttention && hardPublishBlockers.length === 0 && riskReasons.length === 0
      ? [
          {
            id: "name",
            label: "后台处理",
            reason: "后台完善未正常完成，请检查商品名称后重新保存。",
          },
        ]
      : []),
  ];
  const focusedReviewItem = reviewItems.find((item) => item.id === reviewFocusId);
  const focusNextReviewItem = () => {
    const target = reviewItems[0] || null;

    setTab("产品信息");
    if (!target) {
      setReviewFocusId("");
      setMessage("当前没有需要人工处理的异常，可以直接发布");
      return;
    }
    setReviewFocusId(target.id);
    setMessage(`${target.label}：${target.reason}`);
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        const element = document.getElementById(`review-${target.id}`);
        if (!element) return;
        element.scrollIntoView({ behavior: "smooth", block: "center" });
        element.classList.remove("review-focus");
        void element.offsetWidth;
        element.classList.add("review-focus");
        const control = element.querySelector<HTMLElement>(
          "input, select, footer button:not(:disabled)",
        );
        control?.focus({ preventScroll: true });
        window.setTimeout(() => element.classList.remove("review-focus"), 1600);
      });
    });
  };
  const confirmAndPublish = async () => {
    if (hardPublishBlockers.length) {
      setMessage(`暂不能发布：${hardPublishBlockers.slice(0, 2).join("、")}`);
      return;
    }
    setBusy(true);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: { ...product.name, value: name },
          model_number: { ...product.model_number, value: model },
          description: { ...product.description, value: description },
          category_id: reviewCategoryId || null,
          commercial_terms: commercialPayload(),
        }),
      });
      await ctx.api(`/products/${product.id}/publish`, {
        method: "POST",
        body: JSON.stringify({ reason: needsAttention ? "异常已处理并发布" : "确认发布" }),
      });
      await ctx.refresh();
      setMessage("产品已发布");
      setPublishedNow(true);
      setPublishPending(false);
    } catch (error) {
      await ctx.refresh();
      setMessage(error instanceof Error ? error.message : "发布失败");
    } finally {
      setBusy(false);
    }
  };
  const generate = async (
    kind: "white-background" | "scene" | "copy" | "3d" | "3d-high-quality",
    options?: { provider_key: string; fixture_scenario: string; cost_confirmed: boolean },
  ) => {
    setBusy(true);
    setMessage("");
    try {
      const job = await ctx.api<RawJob>(`/products/${product.id}/generate/${kind}`, {
        method: "POST",
        idempotencyKey: idempotencyKey("generate"),
        body: JSON.stringify(options || {}),
      });
      if (kind === "3d" || kind === "3d-high-quality") setThreeDJob(job);
      await ctx.refresh();
      setMessage("生成任务已提交");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "任务提交失败");
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    if (!threeDRequest || !product) {
      setThreeDPreflight(null);
      return;
    }
    setThreeDPreflightLoading(true);
    setThreeDCostConfirmed(false);
    void ctx
      .api<ThreeDPreflight>(
        `/products/${product.id}/generate/${threeDRequest}/preflight?provider_key=${threeDProvider}`,
      )
      .then(setThreeDPreflight)
      .catch((error) => {
        setThreeDPreflight(null);
        setMessage(error instanceof Error ? error.message : "3D 预检失败");
      })
      .finally(() => setThreeDPreflightLoading(false));
  }, [threeDRequest, threeDProvider, product?.id, product?.updated_at]);
  const retryThreeD = async () => {
    if (!threeDJob) return;
    setBusy(true);
    setMessage("");
    try {
      const job = await ctx.api<RawJob>(`/jobs/${threeDJob.id}/retry`, {
        method: "POST",
        body: "{}",
      });
      setThreeDJob(job);
      setMessage("3D 失败任务已进入重试队列");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "3D 重试失败");
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    if (!threeDJob || !["QUEUED", "RUNNING", "FAILED_RETRYABLE"].includes(threeDJob.status)) return;
    const timer = window.setInterval(() => {
      void ctx
        .api<RawJob>(`/jobs/${threeDJob.id}`)
        .then(async (job) => {
          setThreeDJob(job);
          if (!["QUEUED", "RUNNING", "FAILED_RETRYABLE"].includes(job.status)) await ctx.refresh();
        })
        .catch(() => setMessage("3D 任务进度暂时无法刷新，系统会继续重试。"));
    }, 2500);
    return () => window.clearInterval(timer);
  }, [threeDJob?.id, threeDJob?.status]);
  return (
    <>
      <div className="crumbs">
        <Link to="/products">
          <ArrowLeft /> 产品资产
        </Link>
        <ChevronRight /> {name || "未命名产品"}
      </div>
      <PageHeader
        eyebrow={`${model || "型号待确认"} · ${mapped.mode}建档`}
        title={name || "未命名产品"}
        description={`更新于 ${mapped.updated} · ${product.assets.length} 项素材`}
        actions={
          canEdit ? (
            <>
              <button
                className="icon-button subtle-action"
                onClick={() => setTab("操作记录")}
                aria-label="查看操作记录"
                title="更多"
              >
                <MoreHorizontal size={18} />
              </button>
              {!product.category_id && (
                <Button variant="ghost" disabled={busy} onClick={() => void classify()}>
                  <Sparkles size={17} /> 自动分类
                </Button>
              )}
              <Button variant="secondary" disabled={busy} onClick={() => void save()}>
                <Save size={17} />
                {busy ? "处理中…" : saved ? "已保存" : "保存更改"}
              </Button>
              {product.status === "ACTIVE" ? (
                <Button
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void transitionProduct("pause")}
                >
                  <PauseCircle size={17} /> 暂停公开
                </Button>
              ) : product.status === "PAUSED" ? (
                <Button disabled={busy} onClick={() => void transitionProduct("resume")}>
                  <PlayCircle size={17} /> 恢复发布
                </Button>
              ) : product.status === "NEEDS_REVIEW" ? (
                <Button disabled={busy} onClick={() => setPublishPending(true)}>
                  <PackageCheck size={17} /> 发布产品
                </Button>
              ) : product.status !== "ARCHIVED" ? (
                <Button disabled>
                  <LoaderCircle size={17} />
                  {product.status === "NEEDS_INPUT" ? "需要处理" : "后台完善中"}
                </Button>
              ) : null}
            </>
          ) : undefined
        }
      />
      <div className="review-status">
        <Badge>{mapped.status}</Badge>
        {mapped.completeness > 0 && <Progress value={mapped.completeness} />}
        {product.schema_state && (
          <span className={`schema-state ${product.schema_state.status.toLowerCase()}`}>
            {["QUEUED", "PROCESSING"].includes(product.schema_state.status) && (
              <LoaderCircle className="spin" />
            )}
            属性 v{product.schema_state.applied_schema_version}/
            {product.schema_state.target_schema_version}
          </span>
        )}
        {needsAttention && (
          <span className="warning-text">
            <AlertTriangle /> {Math.max(1, reviewItems.length)} 项异常需要处理
          </span>
        )}
      </div>
      {message && (
        <p
          className={
            message.includes("失败") || message.includes("必须") || message.includes("暂不能")
              ? "form-error"
              : "insight"
          }
          role="status"
        >
          {message}
        </p>
      )}
      {publishedNow && (
        <div className="active-filter-row" role="status">
          <CheckCircle2 size={16} />
          <span>产品已对包含它的公开目录和客户专属页可见。</span>
          <Button variant="secondary" onClick={() => setTab("发布预览")}>
            查看预览
          </Button>
          <Button variant="ghost" disabled={busy} onClick={() => void transitionProduct("pause")}>
            暂停公开
          </Button>
        </div>
      )}
      <div className="tabs review-tabs">
        {tabs.map((t) => (
          <button onClick={() => setTab(t)} className={tab === t ? "active" : ""} key={t}>
            {t}
          </button>
        ))}
      </div>
      <div className="review-layout compact">
        <section className="panel media-review">
          <PanelHead
            title="产品素材"
            action={
              <Button
                variant="ghost"
                disabled={busy || !canEdit}
                onClick={() => {
                  if (selectedAsset?.type === "THREE_D_PREVIEW") return setThreeDRequest("3d");
                  if (selectedAsset?.type === "THREE_D_HIGH_QUALITY")
                    return setThreeDRequest("3d-high-quality");
                  void generate(
                    selectedAsset?.type === "SCENE_IMAGE"
                      ? "scene"
                      : selectedAsset?.type === "GENERATED_COPY"
                        ? "copy"
                        : "white-background",
                  );
                }}
              >
                <RefreshCw size={16} /> {selectedAsset?.generated ? "重新生成同类" : "生成白底图"}
              </Button>
            }
          />
          <div className="main-product-visual" key={selectedAsset?.id || "empty-asset"}>
            <AssetPreview asset={selectedAsset} />
            <span className="asset-label">
              {selectedAsset?.generated ? <WandSparkles /> : <FileImage />}{" "}
              {selectedAsset
                ? `${assetTypeLabel(selectedAsset.type)} · ${qaStatusLabel(selectedAsset.qa_status)}`
                : "尚无产品素材"}
            </span>
          </div>
          <div className="thumbnail-row">
            {product.assets.map((asset, index) => (
              <button
                key={asset.id}
                className={selectedAsset?.id === asset.id ? "selected" : ""}
                onClick={() => setSelectedAssetId(asset.id)}
                aria-label={assetTypeLabel(asset.type)}
              >
                <ProductThumb tone={tones[index % tones.length]} asset={asset} />
              </button>
            ))}
          </div>
          <div className="asset-actions">
            <Button variant="secondary" disabled={!selectedAsset} onClick={() => void showAsset()}>
              <Eye /> 查看原图
            </Button>
            <Button
              variant="secondary"
              disabled={!selectedAsset}
              onClick={() => void showAsset(true)}
            >
              <Download /> 下载
            </Button>
            <Button
              variant="ghost"
              disabled={!canEdit || !selectedAsset?.generated || busy}
              onClick={() => setAssetDeletePending(true)}
            >
              <XCircle /> 删除
            </Button>
            {selectedAsset && (
              <label
                className="asset-visibility-control"
                title={
                  selectedAsset.type === "ORIGINAL_IMAGE"
                    ? "原始图只用于内部留档和图片处理，不能公开给客户"
                    : selectedAsset.qa_status !== "PASSED" &&
                        String(selectedAsset.public_visibility) !== "PUBLIC"
                      ? "素材尚未通过质量检查，不能公开"
                      : undefined
                }
              >
                <input
                  type="checkbox"
                  checked={String(selectedAsset.public_visibility) === "PUBLIC"}
                  disabled={
                    !canEdit ||
                    (selectedAsset.type === "ORIGINAL_IMAGE" &&
                      String(selectedAsset.public_visibility) !== "PUBLIC") ||
                    (String(selectedAsset.public_visibility) !== "PUBLIC" &&
                      selectedAsset.qa_status !== "PASSED") ||
                    assetVisibilityBusy === selectedAsset.id
                  }
                  onChange={(event) =>
                    void updateAssetVisibility(
                      selectedAsset,
                      event.target.checked ? "PUBLIC" : "PRIVATE",
                    )
                  }
                />
                <span>
                  <strong>
                    {selectedAsset.type === "ORIGINAL_IMAGE"
                      ? "原始图仅内部留档"
                      : String(selectedAsset.public_visibility) === "PUBLIC"
                        ? "公开给买家"
                        : "仅内部"}
                  </strong>
                  <small>
                    {selectedAsset.type === "ORIGINAL_IMAGE"
                      ? "不能用于客户页面或渠道发布"
                      : selectedAsset.qa_status !== "PASSED"
                        ? "待质检或质检未通过，不能公开"
                        : "切换买家页面可见范围"}
                  </small>
                </span>
              </label>
            )}
          </div>
          {selectedAsset &&
            ["THREE_D_PREVIEW", "THREE_D_HIGH_QUALITY"].includes(selectedAsset.type) && (
              <ThreeDReviewPanel
                product={product}
                asset={selectedAsset}
                canEdit={canEdit}
                onUpdated={ctx.refresh}
              />
            )}
        </section>
        <section className="panel facts-panel">
          <PanelHead
            title={tab}
            action={
              ["产品信息", "商业信息"].includes(tab) ? (
                <span className="autosave">{saved ? "已保存" : "编辑后请保存"}</span>
              ) : undefined
            }
          />
          <fieldset
            className="facts-tab-content content-switch role-fieldset"
            key={tab}
            disabled={!canEdit && !["概览", "发布预览", "操作记录"].includes(tab)}
          >
            {tab === "概览" ? (
              <OverviewFacts product={product} />
            ) : tab === "商业信息" ? (
              <>
                <BusinessFactsEditor
                  values={commercialTerms}
                  onChange={(key, value) => {
                    setCommercialTerms((current) => ({ ...current, [key]: value }));
                    setSaved(false);
                  }}
                />
                <CommercialFactReview
                  product={product}
                  values={commercialTerms}
                  certificationsText={certificationsText}
                  sellingPointsText={sellingPointsText}
                  busyField={factBusy}
                  onCertificationsText={setCertificationsText}
                  onSellingPointsText={setSellingPointsText}
                  onStatus={(field, status) => void updateCommercialFactStatus(field, status)}
                />
              </>
            ) : tab === "素材" ? (
              <GeneratedAssets
                product={product}
                busy={busy}
                selectedId={selectedAsset?.id || ""}
                onSelect={setSelectedAssetId}
                onGenerate={generate}
                on3DRequest={setThreeDRequest}
                threeDJob={threeDJob}
                on3DRetry={retryThreeD}
                visibilityBusy={assetVisibilityBusy}
                onVisibility={updateAssetVisibility}
              />
            ) : tab === "多语言" ? (
              <LocalizationWorkbench
                product={product}
                canEdit={canEdit}
                initialLanguage={
                  new URLSearchParams(window.location.search).get("language") === "zh-CN"
                    ? "zh-CN"
                    : "en"
                }
              />
            ) : tab === "发布预览" ? (
              <PublishPreview
                product={product}
                brand={ctx.organization?.brand_name || ctx.organization?.name}
                canCreatePage={canManageSales(ctx.organization?.role)}
              />
            ) : tab === "操作记录" ? (
              <ProductActivity product={product} />
            ) : (
              <div className="field-grid">
                <EditableField
                  reviewId="review-name"
                  reviewReason={focusedReviewItem?.id === "name" ? focusedReviewItem.reason : ""}
                  label="产品名称"
                  value={name}
                  onChange={(value) => {
                    setName(value);
                    setSaved(false);
                  }}
                  status={
                    name === String(product.name.value || "")
                      ? product.name.confirmation_status
                      : "unconfirmed"
                  }
                  busy={factBusy === "name"}
                  onStatus={(status) => void updateTopLevelFactStatus("name", name, status)}
                />
                <EditableField
                  reviewId="review-model-number"
                  reviewReason={
                    focusedReviewItem?.id === "model-number" ? focusedReviewItem.reason : ""
                  }
                  label="型号"
                  value={model}
                  onChange={(value) => {
                    setModel(value);
                    setSaved(false);
                  }}
                  status={
                    model === String(product.model_number.value || "")
                      ? product.model_number.confirmation_status
                      : "unconfirmed"
                  }
                  busy={factBusy === "model_number"}
                  onStatus={(status) =>
                    void updateTopLevelFactStatus("model_number", model, status)
                  }
                />
                <label className="field category-field">
                  <span>分类</span>
                  <select
                    value={reviewCategoryId}
                    onChange={(event) => {
                      setReviewCategoryId(event.target.value);
                      setSaved(false);
                    }}
                  >
                    <option value="">待归类</option>
                    {ctx.categories.map((category) => (
                      <option key={category.id} value={category.id}>
                        {category.display_name}
                      </option>
                    ))}
                  </select>
                  {product.category_confidence != null && (
                    <small className="category-confidence">
                      {product.category_source === "MODEL" ? "自动分类" : "人工分类"} ·{" "}
                      {Math.round(Number(product.category_confidence) * 100)}%
                    </small>
                  )}
                </label>
                <EditableField
                  reviewId="review-description"
                  reviewReason={
                    focusedReviewItem?.id === "description" ? focusedReviewItem.reason : ""
                  }
                  label="产品说明"
                  value={description}
                  onChange={(value) => {
                    setDescription(value);
                    setSaved(false);
                  }}
                  status={
                    description === String(product.description.value || "")
                      ? product.description.confirmation_status
                      : "unconfirmed"
                  }
                  busy={factBusy === "description"}
                  allowUnknown
                  onStatus={(status) =>
                    void updateTopLevelFactStatus("description", description, status)
                  }
                  wide
                />
                {product.attributes.map((attribute) => (
                  <AttributeFactField
                    key={attribute.id}
                    reviewId={`review-attribute-${attribute.id}`}
                    reviewReason={
                      focusedReviewItem?.id === `attribute-${attribute.id}`
                        ? focusedReviewItem.reason
                        : ""
                    }
                    attribute={attribute}
                    busy={factBusy === attribute.id}
                    onStatus={(status) => void updateAttributeStatus(attribute, status)}
                  />
                ))}
              </div>
            )}
            {["概览", "产品信息"].includes(tab) &&
              (needsAttention || hardPublishBlockers.length > 0) && (
                <div className="blocking">
                  <AlertTriangle />
                  <span>
                    <strong>
                      {hardPublishBlockers.length
                        ? `发布被 ${hardPublishBlockers.length} 个问题阻断`
                        : `${Math.max(1, reviewItems.length)} 项异常需要处理`}
                    </strong>
                    <small>
                      {reviewItems[0]?.reason || "所有字段均已具备发布条件。"}
                      {reviewItems.length > 1 ? ` 另有 ${reviewItems.length - 1} 项待处理。` : ""}
                    </small>
                  </span>
                  <Button variant="secondary" onClick={focusNextReviewItem}>
                    处理异常
                  </Button>
                </div>
              )}
          </fieldset>
        </section>
      </div>
      {assetDeletePending && selectedAsset && (
        <Modal title="删除生成素材？" onClose={() => setAssetDeletePending(false)}>
          <div className="confirm-dialog-content">
            <p>
              将删除“{assetTypeLabel(selectedAsset.type)}”。原始采集素材不会受影响，此操作无法撤销。
            </p>
            <div>
              <Button variant="secondary" onClick={() => setAssetDeletePending(false)}>
                取消
              </Button>
              <Button variant="danger" disabled={busy} onClick={() => void deleteAsset()}>
                {busy ? "删除中…" : "确认删除"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
      {threeDRequest && (
        <Modal
          title={threeDRequest === "3d" ? "生成 3D 快速预览？" : "生成 3D 高质量模型？"}
          onClose={() => setThreeDRequest("")}
        >
          <div className="confirm-dialog-content">
            <label>
              生成服务
              <select
                value={threeDProvider}
                onChange={(event) =>
                  setThreeDProvider(event.target.value as "fixture_3d" | "default")
                }
              >
                <option value="fixture_3d">Fixture3D（本地验收，不收费）</option>
                <option value="default">付费 3D 服务（需配置）</option>
              </select>
            </label>
            {threeDProvider === "fixture_3d" && (
              <label>
                验收场景
                <select
                  value={threeDScenario}
                  onChange={(event) => setThreeDScenario(event.target.value)}
                >
                  {[
                    ["success", "成功"],
                    ["timeout", "超时（可重试）"],
                    ["failure", "服务失败"],
                    ["corrupt", "文件损坏"],
                    ["oversize", "文件过大"],
                    ["wrong_product", "错品"],
                  ].map(([value, label]) => (
                    <option value={value} key={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {threeDPreflightLoading ? (
              <p role="status">
                <LoaderCircle className="spin" /> 正在核验拍摄角度、服务配置和费用…
              </p>
            ) : threeDPreflight ? (
              <div className="three-d-preflight">
                <div>
                  <span>
                    <small>有效角度</small>
                    <strong>
                      {threeDPreflight.available_angles}/{threeDPreflight.required_angles}
                    </strong>
                  </span>
                  <span>
                    <small>预计时间</small>
                    <strong>
                      {threeDPreflight.estimated_seconds.min}–
                      {threeDPreflight.estimated_seconds.max} 秒
                    </strong>
                  </span>
                  <span>
                    <small>预计费用</small>
                    <strong>
                      {threeDPreflight.cost_estimate.currency} {threeDPreflight.cost_estimate.min}–
                      {threeDPreflight.cost_estimate.max}
                    </strong>
                  </span>
                </div>
                {threeDPreflight.fixture_sequence_simulation && (
                  <p>
                    <Info /> 本地 fixture 使用上传顺序模拟缺失角度，不代表生产角度识别。
                  </p>
                )}
                {threeDPreflight.missing_angles.length > 0 && (
                  <div className="blocking">
                    <AlertTriangle />
                    <span>
                      <strong>还缺：{threeDPreflight.missing_angles.join("、")}</strong>
                      {threeDPreflight.capture_guidance.map((item) => (
                        <small key={item}>{item}</small>
                      ))}
                      <Button
                        variant="secondary"
                        onClick={() => navigate(threeDPreflight.capture_action.url)}
                      >
                        {threeDPreflight.capture_action.label}
                      </Button>
                    </span>
                  </div>
                )}
                <details>
                  <summary>查看角度证据与未标注素材</summary>
                  <pre>
                    {JSON.stringify(
                      {
                        angle_evidence: threeDPreflight.angle_evidence,
                        unlabeled: threeDPreflight.unlabeled,
                      },
                      null,
                      2,
                    )}
                  </pre>
                </details>
                <div className="blocking">
                  <AlertTriangle />
                  <span>
                    <strong>
                      {threeDPreflight.provider.paid
                        ? "将调用可能收费的外部服务"
                        : "本地 Fixture，不会产生真实费用"}
                    </strong>
                    <small>{threeDPreflight.cost_estimate.disclaimer}</small>
                    <small>{threeDPreflight.paid_provider_boundary}</small>
                  </span>
                </div>
                <p
                  className={
                    threeDPreflight.provider.feature_enabled && threeDPreflight.provider.configured
                      ? "insight"
                      : "form-error"
                  }
                  role="status"
                >
                  服务状态：功能{threeDPreflight.provider.feature_enabled ? "已启用" : "未启用"} ·
                  配置{threeDPreflight.provider.configured ? "已完成" : "未完成"} · 实际 Provider：
                  {threeDPreflight.provider.actual_provider}
                </p>
                <label className="cost-confirm">
                  <input
                    type="checkbox"
                    checked={threeDCostConfirmed}
                    onChange={(event) => setThreeDCostConfirmed(event.target.checked)}
                  />
                  <span>
                    <strong>我已确认本次预计费用边界</strong>
                    <small>未勾选不会创建任何任务。</small>
                  </span>
                </label>
              </div>
            ) : (
              <p className="form-error" role="alert">
                预检没有完成，不能创建任务。
              </p>
            )}
            <div>
              <Button variant="secondary" onClick={() => setThreeDRequest("")}>
                取消
              </Button>
              <Button
                disabled={
                  busy ||
                  threeDPreflightLoading ||
                  !threeDPreflight?.can_generate ||
                  !threeDCostConfirmed
                }
                onClick={() => {
                  const kind = threeDRequest;
                  setThreeDRequest("");
                  void generate(kind, {
                    provider_key: threeDProvider,
                    fixture_scenario: threeDScenario,
                    cost_confirmed: true,
                  });
                }}
              >
                {busy ? "提交中…" : "确认并提交"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
      {publishPending && (
        <Modal title="发布这个产品？" onClose={() => setPublishPending(false)}>
          <div className="confirm-dialog-content">
            <p>
              发布后，这个产品会立即出现在所有已包含它的公开目录和客户专属页中。页面访客将能看到产品名称、图片、规格与公开商业信息。
            </p>
            {hardPublishBlockers.length > 0 && (
              <div className="blocking">
                <AlertTriangle />
                <span>
                  <strong>服务端返回 {hardPublishBlockers.length} 个阻断项</strong>
                  <small>{hardPublishBlockers.join("；")}</small>
                </span>
              </div>
            )}
            <div>
              <Button variant="secondary" onClick={() => setPublishPending(false)}>
                取消
              </Button>
              <Button
                disabled={busy || hardPublishBlockers.length > 0}
                onClick={() => void confirmAndPublish()}
              >
                {busy ? "发布中…" : "确认发布"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

function assetTypeLabel(type: string) {
  return (
    {
      ORIGINAL_IMAGE: "原始图片",
      ORIGINAL_VIDEO: "原始视频",
      ORIGINAL_AUDIO: "原始音频",
      WHITE_BACKGROUND: "白底主图",
      SCENE_IMAGE: "场景图",
      GENERATED_COPY: "销售文案",
      THREE_D_PREVIEW: "3D 预览",
      THREE_D_HIGH_QUALITY: "3D 高质量模型",
    }[type] || type
  );
}
function qaStatusLabel(status: string) {
  return (
    {
      NOT_REQUIRED: "原始素材",
      PENDING: "质量检查中",
      NEEDS_REVIEW: "待质量确认",
      PASSED: "质量检查通过",
      FAILED: "质量检查未通过",
    }[status] || status
  );
}
function OverviewFacts({ product }: { product: RawProduct }) {
  const facts = [product.name, product.model_number, product.description];
  const confirmed =
    facts.filter((item) => item.confirmation_status === "confirmed").length +
    product.attributes.filter((item) => item.confirmation_status === "confirmed").length;
  const total = facts.length + product.attributes.length;
  const completeness = Number(
    product.completeness.total_score || (total ? (confirmed / total) * 100 : 0),
  );
  return (
    <div className="summary-blocks">
      <InfoBlock
        title="资料完整度"
        value={`${Math.round(completeness)}%`}
        note={`${Math.max(0, total - confirmed)} 项信息可稍后补充`}
      />
      <InfoBlock
        title="素材"
        value={String(product.assets.length)}
        note={`${product.assets.filter((item) => !item.generated).length} 项采集素材`}
      />
      <InfoBlock
        title="生成结果"
        value={String(product.assets.filter((item) => item.generated).length)}
        note={`${product.assets.filter((item) => item.generated && item.qa_status !== "FAILED").length} 项可用`}
      />
      <InfoBlock
        title="公开状态"
        value={productStatus[product.status] || product.status}
        note={product.status === "ACTIVE" ? "已可加入销售页面" : "可直接发布，缺失信息稍后补充"}
      />
    </div>
  );
}
function BusinessFactsEditor({
  values,
  onChange,
}: {
  values: Record<string, string>;
  onChange: (key: string, value: string) => void;
}) {
  const baseFields: Array<{
    key: string;
    label: string;
    placeholder: string;
    type?: string;
  }> = [
    { key: "moq", label: "最小起订量", placeholder: "例如 500", type: "number" },
    { key: "currency", label: "币种", placeholder: "例如 CNY" },
    { key: "price", label: "参考价格", placeholder: "例如 129.00", type: "number" },
    { key: "lead_time_days", label: "交付周期（天）", placeholder: "例如 15", type: "number" },
    { key: "trade_terms", label: "贸易条款", placeholder: "例如 FOB、EXW" },
    { key: "sample", label: "样品政策", placeholder: "例如 支持付费样品" },
  ];
  const knownKeys = new Set(baseFields.map((field) => field.key));
  const extraLabels: Record<string, string> = {
    price_min: "最低参考价",
    price_max: "最高参考价",
    sample_supported: "是否支持样品",
  };
  const fields: typeof baseFields = [
    ...baseFields,
    ...Object.keys(values)
      .filter((key) => !knownKeys.has(key) && !key.startsWith("_"))
      .map((key) => ({ key, label: extraLabels[key] || key, placeholder: "" })),
  ];
  return (
    <div className="field-grid commercial-field-grid">
      {fields.map((field) => (
        <label className="field" key={field.key}>
          <span>{field.label}</span>
          {field.key === "sample_supported" ? (
            <select
              value={values[field.key] || ""}
              onChange={(event) => onChange(field.key, event.target.value)}
            >
              <option value="">未设置</option>
              <option value="true">支持</option>
              <option value="false">不支持</option>
            </select>
          ) : (
            <input
              type={field.type || "text"}
              min={field.type === "number" ? 0 : undefined}
              step={field.key.includes("price") ? "0.01" : undefined}
              value={values[field.key] || ""}
              placeholder={field.placeholder}
              onChange={(event) => onChange(field.key, event.target.value)}
            />
          )}
        </label>
      ))}
    </div>
  );
}

function CommercialFactReview({
  product,
  values,
  certificationsText,
  sellingPointsText,
  busyField,
  onCertificationsText,
  onSellingPointsText,
  onStatus,
}: {
  product: RawProduct;
  values: Record<string, string>;
  certificationsText: string;
  sellingPointsText: string;
  busyField: string;
  onCertificationsText: (value: string) => void;
  onSellingPointsText: (value: string) => void;
  onStatus: (field: CommercialFactKey, status: "confirmed" | "unknown") => void;
}) {
  const confirmed = new Set(
    Array.isArray(product.commercial_terms?._confirmed_fields)
      ? product.commercial_terms._confirmed_fields.map(String)
      : [],
  );
  const metadata =
    product.commercial_terms?._fact_metadata &&
    typeof product.commercial_terms._fact_metadata === "object"
      ? (product.commercial_terms._fact_metadata as Record<
          string,
          { confirmation_status?: string }
        >)
      : {};
  return (
    <section className="commercial-confirmation-panel">
      <header>
        <div>
          <strong>逐项确认公开商业信息</strong>
          <small>只有在这里确认过的字段才会出现在买家页面；普通保存不会代替人工确认。</small>
        </div>
      </header>
      <div>
        {commercialFactFields.map(([fieldKey, label, kind]) => {
          const listValue = fieldKey === "certifications" ? certificationsText : sellingPointsText;
          const displayValue = kind === "list" ? listValue : values[fieldKey] || "";
          const currentValue =
            kind === "list"
              ? listValue
                  .split(/[\n,，]/)
                  .map((item) => item.trim())
                  .filter(Boolean)
              : displayValue;
          const persistedValue =
            fieldKey === "certifications"
              ? product.certifications
              : fieldKey === "selling_points"
                ? product.selling_points
                : String(product.commercial_terms[fieldKey] ?? "");
          const dirty = JSON.stringify(currentValue) !== JSON.stringify(persistedValue);
          const status =
            confirmed.has(fieldKey) && !dirty
              ? "confirmed"
              : !dirty && metadata[fieldKey]?.confirmation_status === "unknown"
                ? "unknown"
                : "unconfirmed";
          const fieldBusy = busyField === `commercial-${fieldKey}`;
          return (
            <article key={fieldKey}>
              <label>
                <span>{label}</span>
                {kind === "list" ? (
                  <textarea
                    value={listValue}
                    placeholder="每行填写一项"
                    onChange={(event) =>
                      fieldKey === "certifications"
                        ? onCertificationsText(event.target.value)
                        : onSellingPointsText(event.target.value)
                    }
                  />
                ) : (
                  <strong>{displayValue || "尚未填写"}</strong>
                )}
              </label>
              <footer>
                <Badge
                  tone={
                    status === "confirmed"
                      ? "success"
                      : status === "unknown"
                        ? "neutral"
                        : "warning"
                  }
                >
                  {status === "confirmed" ? "已确认" : status === "unknown" ? "未知" : "待确认"}
                </Badge>
                <Button
                  variant="secondary"
                  disabled={fieldBusy || !displayValue.trim()}
                  onClick={() => onStatus(fieldKey, "confirmed")}
                >
                  <Check /> 确认
                </Button>
                <Button
                  variant="ghost"
                  disabled={fieldBusy}
                  onClick={() => onStatus(fieldKey, "unknown")}
                >
                  标记未知
                </Button>
              </footer>
            </article>
          );
        })}
      </div>
    </section>
  );
}

function AttributeFactField({
  reviewId,
  reviewReason,
  attribute,
  busy,
  onStatus,
}: {
  reviewId: string;
  reviewReason?: string;
  attribute: RawProduct["attributes"][number];
  busy: boolean;
  onStatus?: (status: "confirmed" | "unknown") => void;
}) {
  const hasValue =
    attribute.value_status === "PRESENT" &&
    attribute.value != null &&
    String(attribute.value).trim() !== "";
  const text = Array.isArray(attribute.value)
    ? attribute.value.join("、")
    : typeof attribute.value === "object" && attribute.value != null
      ? JSON.stringify(attribute.value)
      : String(attribute.value ?? "—");
  return (
    <div className="attribute-fact-field" id={reviewId}>
      <div>
        <span>{attribute.display_name || attribute.key}</span>
      </div>
      <strong>
        {text}
        {attribute.unit ? ` ${attribute.unit}` : ""}
      </strong>
      <footer>
        <Badge>
          {attribute.confirmation_status === "confirmed"
            ? "已确认"
            : attribute.confirmation_status === "unknown"
              ? "未知"
              : hasValue
                ? "AI 提取"
                : "待补充"}
        </Badge>
        {onStatus && attribute.confirmation_status === "unconfirmed" && (
          <>
            <button disabled={!hasValue || busy} onClick={() => onStatus("confirmed")}>
              <Check /> 确认
            </button>
            <button disabled={busy} onClick={() => onStatus("unknown")}>
              标为未知
            </button>
          </>
        )}
      </footer>
      {reviewReason && (
        <small className="review-reason" role="status">
          <AlertTriangle /> {reviewReason}
        </small>
      )}
    </div>
  );
}

type ProductLocalization = RawProduct["localizations"][number];

function LocalizationWorkbench({
  product,
  canEdit,
  initialLanguage = "en",
}: {
  product: RawProduct;
  canEdit: boolean;
  initialLanguage?: "zh-CN" | "en";
}) {
  const ctx = useShowra();
  const [items, setItems] = useState<ProductLocalization[]>(product.localizations || []);
  const [language, setLanguage] = useState<"zh-CN" | "en">(initialLanguage);
  const [draft, setDraft] = useState({ name: "", description: "", sellingPoints: "" });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [fixtureBehavior, setFixtureBehavior] = useState<
    "success" | "partial_failure" | "timeout" | "failure" | "low_quality"
  >("success");
  const selected = items.find((item) => item.language === language);
  const load = async () => {
    setLoading(true);
    setError("");
    try {
      setItems(await ctx.api<ProductLocalization[]>(`/products/${product.id}/localizations`));
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "多语言内容加载失败");
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    void load();
  }, [product.id]);
  useEffect(() => {
    setDraft({
      name: selected?.name || "",
      description: selected?.description || "",
      sellingPoints: selected?.selling_points.join("\n") || "",
    });
  }, [selected?.id, selected?.updated_at, language]);
  const save = async () => {
    if (!selected) return;
    setBusy("save");
    setError("");
    try {
      const saved = await ctx.api<ProductLocalization>(
        `/products/${product.id}/localizations/${language}`,
        {
          method: "PATCH",
          body: JSON.stringify({
            name: draft.name.trim(),
            description: draft.description.trim(),
            selling_points: draft.sellingPoints
              .split("\n")
              .map((item) => item.trim())
              .filter(Boolean),
          }),
        },
      );
      setItems((current) => current.map((item) => (item.id === saved.id ? saved : item)));
      setMessage("修改已保存，状态已回到草稿，需要重新审核并发布。");
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "译文保存失败");
    } finally {
      setBusy("");
    }
  };
  const transition = async (action: "approve" | "publish") => {
    if (!selected) return;
    setBusy(action);
    setError("");
    try {
      const saved = await ctx.api<ProductLocalization>(
        `/products/${product.id}/localizations/${language}/${action}`,
        { method: "POST", body: "{}" },
      );
      setItems((current) => current.map((item) => (item.id === saved.id ? saved : item)));
      setMessage(
        action === "approve" ? "译文已审核，可继续发布。" : "译文已发布，买家现在可以看到。 ",
      );
    } catch (transitionError) {
      setError(transitionError instanceof Error ? transitionError.message : "状态更新失败");
    } finally {
      setBusy("");
    }
  };
  const createDraft = async (retry = false) => {
    setBusy("generate");
    setError("");
    try {
      await ctx.api("/products/localizations/batch", {
        method: "POST",
        idempotencyKey: idempotencyKey(retry ? "localization-retry" : "localization-review"),
        body: JSON.stringify({
          product_ids: [product.id],
          languages: [language],
          provider_key: "fixture_translation",
          fixture_behaviors: { [language]: fixtureBehavior },
        }),
      });
      setMessage(
        retry
          ? "重试任务已提交；使用了新的幂等键，不会复用上次失败结果。"
          : "Fixture 译稿任务已提交。完成后点击“刷新译稿”，内容仍是草稿，不会公开。",
      );
    } catch (generateError) {
      setError(generateError instanceof Error ? generateError.message : "译稿任务提交失败");
    } finally {
      setBusy("");
    }
  };
  const coverage = selected
    ? [selected.name, selected.description, selected.selling_points.length ? "yes" : ""].filter(
        Boolean,
      ).length
    : 0;
  const missingLocalizationFields = selected
    ? [
        !selected.name ? "名称" : "",
        !selected.description ? "描述" : "",
        !selected.selling_points.length ? "卖点" : "",
      ].filter(Boolean)
    : ["名称", "描述", "卖点"];
  const statusLabel = selected
    ? { DRAFT: "草稿", APPROVED: "已审核", PUBLISHED: "已发布" }[selected.status]
    : "缺失";
  return (
    <section className="localization-workbench">
      <header>
        <span>
          <strong>译文审核工作台</strong>
          <small>只有“已发布”译文会进入买家页面；草稿和已审核内容都不会公开。</small>
        </span>
        <div className="localization-language-tabs" role="tablist" aria-label="译文语言">
          {(["zh-CN", "en"] as const).map((item) => (
            <button
              type="button"
              role="tab"
              aria-selected={language === item}
              className={language === item ? "active" : ""}
              onClick={() => setLanguage(item)}
              key={item}
            >
              {item === "zh-CN" ? "简体中文" : "English"}
            </button>
          ))}
        </div>
      </header>
      {error && (
        <p className="integration-feedback error" role="alert">
          <AlertTriangle /> {error} <button onClick={() => void load()}>重试</button>
        </p>
      )}
      {message && <p className="integration-feedback success">{message}</p>}
      <div className="localization-status-row">
        <Badge
          tone={
            selected?.status === "PUBLISHED"
              ? "success"
              : selected?.status === "APPROVED"
                ? "info"
                : "warning"
          }
        >
          {loading ? "读取中" : statusLabel}
        </Badge>
        <span>字段覆盖 {coverage}/3</span>
        <span>
          {missingLocalizationFields.length
            ? `缺少：${missingLocalizationFields.join("、")}`
            : "字段完整"}
        </span>
        <span>
          生成：
          {{
            NONE: "未生成",
            NEEDS_REVIEW: "待人工审核",
            FAILED: "生成失败",
            SUCCEEDED: "已生成",
          }[selected?.generation_status || "NONE"] || selected?.generation_status}
        </span>
        {selected?.reviewed_at && (
          <span>
            审核：{selected.reviewed_by_email || "企业成员"} ·{" "}
            {formatConnectionTime(selected.reviewed_at)}
          </span>
        )}
        {selected?.published_at && (
          <span>
            发布：{selected.published_by_email || "企业成员"} ·{" "}
            {formatConnectionTime(selected.published_at)}
          </span>
        )}
      </div>
      {!selected && !loading ? (
        <div className="integration-empty">
          <Globe2 />
          <strong>该语言还没有译稿</strong>
          <span>缺失 3 项：名称、描述、卖点。可先生成机器草稿，再由人工逐项审核。</span>
          <label>
            Fixture 场景
            <select
              value={fixtureBehavior}
              onChange={(event) => setFixtureBehavior(event.target.value as typeof fixtureBehavior)}
            >
              <option value="success">成功</option>
              <option value="partial_failure">部分字段失败</option>
              <option value="timeout">服务超时</option>
              <option value="failure">服务失败</option>
              <option value="low_quality">低质量译文</option>
            </select>
          </label>
          <Button disabled={!canEdit || busy === "generate"} onClick={() => void createDraft()}>
            {busy === "generate" ? <LoaderCircle className="spin" /> : <Sparkles />}
            生成译稿
          </Button>
          <Button variant="secondary" onClick={() => void load()}>
            <RefreshCw /> 刷新译稿
          </Button>
        </div>
      ) : selected ? (
        <>
          {selected.generation_status === "FAILED" && (
            <div className="integration-feedback error" role="alert">
              <AlertTriangle />
              <span>
                机器译稿失败
                {selected.generation_error_code ? `（${selected.generation_error_code}）` : ""}
                。当前公开译文不会被覆盖。
              </span>
              <label>
                重试场景
                <select
                  value={fixtureBehavior}
                  onChange={(event) =>
                    setFixtureBehavior(event.target.value as typeof fixtureBehavior)
                  }
                >
                  <option value="success">恢复成功</option>
                  <option value="partial_failure">部分字段失败</option>
                  <option value="timeout">再次超时</option>
                  <option value="failure">再次失败</option>
                  <option value="low_quality">低质量译文</option>
                </select>
              </label>
              <Button
                variant="secondary"
                disabled={!canEdit || busy === "generate"}
                onClick={() => void createDraft(true)}
              >
                {busy === "generate" ? <LoaderCircle className="spin" /> : <RefreshCw />}
                重试生成
              </Button>
            </div>
          )}
          {selected.terminology_sources && Object.keys(selected.terminology_sources).length > 0 && (
            <details className="advanced-settings localization-terminology">
              <summary>
                <BookOpen /> 术语与品牌保护来源
              </summary>
              <dl>
                <div>
                  <dt>翻译来源</dt>
                  <dd>{String(selected.terminology_sources.provider || "系统翻译")}</dd>
                </div>
                <div>
                  <dt>受保护词</dt>
                  <dd>{selected.terminology_sources.protected_terms?.join("、") || "无"}</dd>
                </div>
                <div>
                  <dt>术语表</dt>
                  <dd>
                    {Object.entries(selected.terminology_sources.glossary || {})
                      .map(([source, target]) => `${source} → ${target}`)
                      .join("；") || "未使用自定义术语表"}
                  </dd>
                </div>
              </dl>
            </details>
          )}
          <div className="localization-compare">
            <div>
              <h3>原文（不可在此修改）</h3>
              <label>
                产品名称
                <input readOnly value={String(product.name.value || "")} />
              </label>
              <label>
                产品描述
                <textarea readOnly value={String(product.description.value || "")} />
              </label>
              <label>
                销售卖点
                <textarea readOnly value={product.selling_points.join("\n")} />
              </label>
            </div>
            <div>
              <h3>译文（{language === "zh-CN" ? "简体中文" : "English"}）</h3>
              <label>
                产品名称
                <input
                  value={draft.name}
                  disabled={!canEdit}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, name: event.target.value }))
                  }
                />
              </label>
              <label>
                产品描述
                <textarea
                  value={draft.description}
                  disabled={!canEdit}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, description: event.target.value }))
                  }
                />
              </label>
              <label>
                销售卖点（每行一条）
                <textarea
                  value={draft.sellingPoints}
                  disabled={!canEdit}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, sellingPoints: event.target.value }))
                  }
                />
              </label>
            </div>
          </div>
          <footer>
            <Button
              variant="secondary"
              disabled={!canEdit || Boolean(busy)}
              onClick={() => void save()}
            >
              {busy === "save" ? <LoaderCircle className="spin" /> : <Save />}保存为草稿
            </Button>
            <Button
              disabled={!canEdit || Boolean(busy) || selected.status !== "DRAFT" || coverage < 3}
              onClick={() => void transition("approve")}
            >
              {busy === "approve" ? <LoaderCircle className="spin" /> : <Check />}
              审核通过
            </Button>
            <Button
              disabled={!canEdit || Boolean(busy) || selected.status !== "APPROVED"}
              onClick={() => void transition("publish")}
            >
              {busy === "publish" ? <LoaderCircle className="spin" /> : <Globe2 />}
              发布译文
            </Button>
          </footer>
        </>
      ) : null}
    </section>
  );
}

function ThreeDReviewPanel({
  product,
  asset,
  canEdit,
  onUpdated,
}: {
  product: RawProduct;
  asset: RawProduct["assets"][number];
  canEdit: boolean;
  onUpdated: () => Promise<void>;
}) {
  const ctx = useShowra();
  const metadata = (asset.review_metadata || {}) as {
    automatic?: Record<string, boolean>;
    human?: Record<string, boolean>;
    all_passed?: boolean;
    comment?: string;
  };
  const checks = [
    ["geometry", "几何形状完整"],
    ["texture", "材质纹理正确"],
    ["scale", "比例尺寸合理"],
    ["orientation", "默认朝向正确"],
    ["product_match", "确为当前产品"],
  ] as const;
  const reviewValues = () =>
    Object.fromEntries(
      checks.map(([key]) => [
        key,
        key === "product_match" && metadata.automatic?.product_match === false
          ? false
          : Object.prototype.hasOwnProperty.call(metadata.human || {}, key)
            ? Boolean(metadata.human?.[key])
            : null,
      ]),
    ) as Record<string, boolean | null>;
  const [values, setValues] = useState<Record<string, boolean | null>>(reviewValues);
  const [comment, setComment] = useState(String(metadata.comment || ""));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => {
    setValues(reviewValues());
    setComment(String(metadata.comment || ""));
  }, [asset.id, JSON.stringify(metadata.human || {}), metadata.automatic?.product_match]);
  const submit = async () => {
    setBusy(true);
    setMessage("");
    try {
      await ctx.api(`/products/${product.id}/assets/${asset.id}/3d-review`, {
        method: "POST",
        body: JSON.stringify({ ...values, comment }),
      });
      await onUpdated();
      setMessage(
        Object.values(values).every(Boolean)
          ? "五项人工质检已保存；全部通过后才可单独公开这个版本。"
          : "不通过结果已保存；该模型保持私有，请根据说明重新生成。 ",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "3D 质检保存失败");
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="three-d-review">
      <div>
        <strong>{asset.type === "THREE_D_PREVIEW" ? "快速预览" : "高清模型"}五项质检</strong>
        <Badge tone={metadata.all_passed ? "success" : "warning"}>
          {metadata.all_passed ? "全部通过" : "待人工确认"}
        </Badge>
      </div>
      {metadata.automatic?.product_match === false && (
        <p className="form-error" role="alert">
          <AlertTriangle /> 自动校验判定错品，此项固定为“不通过”；请完成其余判断并保存记录。
        </p>
      )}
      <fieldset disabled={!canEdit || busy}>
        {checks.map(([key, label]) => (
          <label key={key}>
            <span>{label}</span>
            <select
              aria-label={`${label}质检结果`}
              value={values[key] == null ? "" : values[key] ? "pass" : "fail"}
              disabled={key === "product_match" && metadata.automatic?.product_match === false}
              onChange={(event) =>
                setValues((current) => ({
                  ...current,
                  [key]: event.target.value === "" ? null : event.target.value === "pass",
                }))
              }
            >
              <option value="">请选择</option>
              <option value="pass">通过</option>
              <option value="fail">不通过</option>
            </select>
          </label>
        ))}
        <label className="review-comment">
          质检说明
          <textarea
            value={comment}
            onChange={(event) => setComment(event.target.value)}
            placeholder="记录瑕疵位置或通过依据"
          />
        </label>
        <Button
          disabled={!canEdit || busy || !checks.every(([key]) => values[key] !== null)}
          onClick={() => void submit()}
        >
          {busy ? "保存中…" : "保存五项质检结果"}
        </Button>
      </fieldset>
      {message && (
        <p
          className={
            message.includes("失败") || message.includes("不能") || message.includes("不通过")
              ? "form-error"
              : "insight"
          }
          role="status"
        >
          {message}
        </p>
      )}
      <small>快速预览和高清模型是两个独立资产，需分别质检、分别公开。</small>
    </section>
  );
}

type AssetPack = {
  id: string;
  template_key: string;
  status: string;
  generation_label: string;
  generated_with_ai: boolean;
  download_ready: boolean;
  items: Array<{
    id: string;
    asset_id: string;
    ratio: string;
    width: number;
    height: number;
    filename: string;
    generation_label: string;
    generated_with_ai: boolean;
    safe_area_valid: boolean;
    status: string;
    retry_count: number;
    public_visibility: string;
  }>;
};
function PackAssetPreview({ assetId, alt }: { assetId: string; alt: string }) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState(false);
  useEffect(() => {
    let active = true;
    let objectUrl = "";
    void assetBlob(assetId)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => setError(true));
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [assetId]);
  if (error)
    return (
      <span className="asset-empty compact">
        <AlertTriangle />
        <small>预览失败</small>
      </span>
    );
  if (!url)
    return (
      <span className="asset-empty compact">
        <LoaderCircle className="spin" />
      </span>
    );
  return <img src={url} alt={alt} />;
}
function AssetPackPanel({ product }: { product: RawProduct }) {
  const ctx = useShowra();
  const sources = product.assets.filter(
    (asset) => asset.mime_type.startsWith("image/") && asset.qa_status !== "FAILED",
  );
  const [sourceId, setSourceId] = useState(sources[0]?.id || "");
  const [packs, setPacks] = useState<AssetPack[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const selected = packs.find((pack) => pack.id === selectedId) || packs[0];
  const load = async () => {
    try {
      const data = await ctx.api<AssetPack[]>(`/products/${product.id}/asset-packs`);
      setPacks(data);
      setSelectedId((current) => current || data[0]?.id || "");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "素材包加载失败");
    }
  };
  useEffect(() => {
    void load();
  }, [product.id]);
  const run = async (key: string, request: () => Promise<unknown>, success: string) => {
    setBusy(key);
    setMessage("");
    try {
      await request();
      await load();
      await ctx.refresh();
      setMessage(success);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "操作失败");
    } finally {
      setBusy("");
    }
  };
  const createPack = () =>
    run(
      "create",
      () =>
        ctx.api(`/products/${product.id}/asset-packs`, {
          method: "POST",
          idempotencyKey: idempotencyKey("asset-pack"),
          body: JSON.stringify({ source_asset_id: sourceId, template_key: "OVERSEAS_BASIC_V1" }),
        }),
      "三种比例已按固定规则生成，等待逐项审核",
    );
  return (
    <section className="asset-pack-panel">
      <header>
        <span>
          <strong>海外渠道高级素材包</strong>
          <small>规则裁切，不使用 AI，不添加未经证实的卖点；所有输出默认仅内部可见。</small>
        </span>
        <Badge>{packs.length} 个版本</Badge>
      </header>
      <div className="asset-pack-create">
        <label>
          源图片
          <select value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
            {sources.map((asset) => (
              <option value={asset.id} key={asset.id}>
                {assetTypeLabel(asset.type)} · {asset.storage_key.split("/").pop()}
              </option>
            ))}
          </select>
        </label>
        <Button disabled={!sourceId || Boolean(busy)} onClick={() => void createPack()}>
          {busy === "create" ? "生成中…" : "生成 1:1 / 4:5 / 16:9 套图"}
        </Button>
      </div>
      {message && (
        <p
          className={
            message.includes("失败") || message.includes("不能") ? "form-error" : "insight"
          }
          role="status"
        >
          {message}
        </p>
      )}
      {packs.length > 1 && (
        <div className="version-tabs">
          {packs.map((pack, index) => (
            <button
              className={selected?.id === pack.id ? "active" : ""}
              onClick={() => setSelectedId(pack.id)}
              key={pack.id}
            >
              版本 {packs.length - index} · {pack.status}
            </button>
          ))}
        </div>
      )}
      {selected ? (
        <>
          <div className="asset-pack-items">
            {selected.items.map((item) => (
              <article key={item.id}>
                <div className="asset-pack-preview">
                  <PackAssetPreview assetId={item.asset_id} alt={`${item.ratio} 渠道素材预览`} />
                </div>
                <div>
                  <strong>
                    {item.ratio} · {item.width}×{item.height}
                  </strong>
                  <small>{item.filename}</small>
                  <small>
                    {item.generation_label} · {item.generated_with_ai ? "AI" : "非 AI"}
                  </small>
                  <Badge
                    tone={
                      item.status === "APPROVED"
                        ? "success"
                        : item.status === "FAILED"
                          ? "danger"
                          : "warning"
                    }
                  >
                    {item.status === "APPROVED"
                      ? "已批准"
                      : item.status === "FAILED"
                        ? "生成失败"
                        : "待审核"}
                  </Badge>
                  <small>{item.safe_area_valid ? "安全区通过" : "安全区未通过"} · 仅内部</small>
                </div>
                <div className="transaction-actions">
                  {item.status !== "APPROVED" && item.retry_count < 1 && (
                    <Button
                      variant="secondary"
                      disabled={Boolean(busy)}
                      onClick={() =>
                        void run(
                          item.id,
                          () =>
                            ctx.api(`/asset-packs/${selected.id}/items/${item.id}/retry`, {
                              method: "POST",
                              body: "{}",
                            }),
                          "此项已生成新版本，旧文件仍保留；本项重生成机会已用完",
                        )
                      }
                    >
                      重新生成此项（保留旧文件，仅一次）
                    </Button>
                  )}
                  {item.status !== "APPROVED" && item.status !== "FAILED" && (
                    <Button
                      disabled={Boolean(busy) || !item.safe_area_valid}
                      onClick={() =>
                        void run(
                          item.id,
                          () =>
                            ctx.api(`/asset-packs/${selected.id}/items/${item.id}/approve`, {
                              method: "POST",
                              body: "{}",
                            }),
                          `${item.ratio} 已批准`,
                        )
                      }
                    >
                      批准此项
                    </Button>
                  )}
                </div>
              </article>
            ))}
          </div>
          <Button
            variant="secondary"
            disabled={!selected.download_ready}
            onClick={() =>
              void downloadApiFile(
                `/asset-packs/${selected.id}/download`,
                `showra-asset-pack-${selected.id}.zip`,
              )
            }
          >
            <FileDown />
            下载仅含全部已批准项的 ZIP
          </Button>
          {!selected.download_ready && (
            <small>三项都批准后才可下载，未批准或失败项不会进入 ZIP。</small>
          )}
        </>
      ) : (
        <EmptyState
          title="还没有渠道套图"
          description="选择一张真实产品图，系统会生成三种固定比例供逐项审核。"
        />
      )}
    </section>
  );
}

function GeneratedAssets({
  product,
  busy,
  selectedId,
  onSelect,
  onGenerate,
  on3DRequest,
  threeDJob,
  on3DRetry,
  visibilityBusy,
  onVisibility,
}: {
  product: RawProduct;
  busy: boolean;
  selectedId: string;
  onSelect: (assetId: string) => void;
  onGenerate: (
    kind: "white-background" | "scene" | "copy" | "3d" | "3d-high-quality",
  ) => Promise<void>;
  on3DRequest: (kind: "3d" | "3d-high-quality") => void;
  threeDJob: RawJob | null;
  on3DRetry: () => Promise<void>;
  visibilityBusy: string;
  onVisibility: (
    asset: RawProduct["assets"][number],
    visibility: "PUBLIC" | "PRIVATE",
  ) => Promise<void>;
}) {
  const assets = product.assets;
  const availableAngles = assets.filter(
    (asset) =>
      !asset.generated &&
      asset.type === "ORIGINAL_IMAGE" &&
      ["image/png", "image/jpeg"].includes(asset.mime_type) &&
      asset.qa_status !== "FAILED",
  ).length;
  return (
    <section className="asset-audit-section generated-assets-content">
      <header className="asset-section-head">
        <span>
          <strong>产品素材</strong>
          <small>生成或选择可用于展示的图片与文案</small>
        </span>
        <Badge>{assets.length} 项</Badge>
      </header>
      <div className="generation-actions">
        <Button
          variant="secondary"
          disabled={busy}
          onClick={() => void onGenerate("white-background")}
        >
          <FileImage /> 白底图
        </Button>
        <Button variant="secondary" disabled={busy} onClick={() => void onGenerate("scene")}>
          <WandSparkles /> 场景图
        </Button>
        <Button variant="secondary" disabled={busy} onClick={() => void onGenerate("copy")}>
          <FileCheck2 /> 销售文案
        </Button>
      </div>
      <div className="three-d-generator">
        <span>
          <RotateCcw />
          <strong>可旋转 3D</strong>
          <small>快速预览需 2 个角度，高质量需 4 个角度。当前 {availableAngles} 个。</small>
        </span>
        <div>
          <Button
            variant="secondary"
            disabled={busy || availableAngles < 2}
            onClick={() => on3DRequest("3d")}
          >
            生成快速预览
          </Button>
          <Button
            variant="secondary"
            disabled={busy || availableAngles < 4}
            onClick={() => on3DRequest("3d-high-quality")}
          >
            生成高质量模型
          </Button>
        </div>
        {threeDJob && (
          <div className="three-d-job" role="status" aria-live="polite">
            <Badge
              tone={
                ["FAILED_FINAL", "CANCELED"].includes(threeDJob.status)
                  ? "danger"
                  : threeDJob.status === "SUCCEEDED"
                    ? "success"
                    : "info"
              }
            >
              {jobStatus[threeDJob.status] || threeDJob.status}
            </Badge>
            <span>
              <Progress value={Number(threeDJob.progress || 0)} />
              <b>{Number(threeDJob.progress || 0)}%</b>
            </span>
            <p>
              {threeDJob.progress_message ||
                (threeDJob.status === "SUCCEEDED" ? "生成完成，等待人工质检" : "任务正在后台处理")}
            </p>
            {threeDJob.status === "FAILED_FINAL"
              ? ` 失败类型：${threeDJob.failure_type || threeDJob.last_error_code || "未知"}`
              : threeDJob.status === "SUCCEEDED"
                ? " 3D 素材已生成，请先检查质量，再决定是否公开。"
                : " 正在生成，可离开页面，任务会在后台继续。"}
            {(["FAILED_FINAL", "CANCELED", "FAILED_RETRYABLE"].includes(threeDJob.status) ||
              threeDJob.retryable) && (
              <Button variant="secondary" disabled={busy} onClick={() => void on3DRetry()}>
                <RefreshCw />
                重试同一失败任务
              </Button>
            )}
          </div>
        )}
      </div>
      {assets.length ? (
        <div className="generated-asset-list">
          {assets.map((item) => (
            <article key={item.id} className={selectedId === item.id ? "selected" : ""}>
              <button
                className="asset-list-select"
                aria-pressed={selectedId === item.id}
                onClick={() => onSelect(item.id)}
              >
                <span className={`file-icon ${item.generated ? "generated" : ""}`}>
                  {item.generated ? <WandSparkles /> : <FileImage />}
                </span>
                <span>
                  <strong>{assetTypeLabel(item.type)}</strong>
                  <small>{new Date(item.created_at).toLocaleString("zh-CN")}</small>
                </span>
                <Badge>{qaStatusLabel(item.qa_status)}</Badge>
                <ChevronRight />
              </button>
              <label
                className="asset-list-visibility"
                title={
                  item.type === "ORIGINAL_IMAGE"
                    ? "原始图只用于内部留档和图片处理，不能公开给客户"
                    : item.qa_status !== "PASSED" && String(item.public_visibility) !== "PUBLIC"
                      ? "素材尚未通过质量检查，不能公开"
                      : undefined
                }
              >
                <input
                  type="checkbox"
                  checked={String(item.public_visibility) === "PUBLIC"}
                  disabled={
                    (item.type === "ORIGINAL_IMAGE" &&
                      String(item.public_visibility) !== "PUBLIC") ||
                    (String(item.public_visibility) !== "PUBLIC" && item.qa_status !== "PASSED") ||
                    visibilityBusy === item.id
                  }
                  onChange={(event) =>
                    void onVisibility(item, event.target.checked ? "PUBLIC" : "PRIVATE")
                  }
                />
                <span>
                  {item.type === "ORIGINAL_IMAGE"
                    ? "原始图仅内部留档"
                    : String(item.public_visibility) === "PUBLIC"
                      ? "公开给买家"
                      : "仅内部"}
                  {item.type === "ORIGINAL_IMAGE" ? (
                    <small>不能用于客户页面或渠道发布</small>
                  ) : (
                    item.qa_status !== "PASSED" && <small>待质检或质检未通过，不能公开</small>
                  )}
                </span>
              </label>
            </article>
          ))}
        </div>
      ) : (
        <EmptyState title="尚无素材" description="选择上方一种素材类型开始生成。" />
      )}
      <AssetPackPanel product={product} />
    </section>
  );
}
function PublishPreview({
  product,
  brand,
  canCreatePage,
}: {
  product: RawProduct;
  brand?: string;
  canCreatePage: boolean;
}) {
  const previewAsset =
    product.assets.find(
      (item) => item.type === "SCENE_IMAGE" && item.mime_type.startsWith("image/"),
    ) ||
    product.assets.find(
      (item) => item.type === "WHITE_BACKGROUND" && item.mime_type.startsWith("image/"),
    ) ||
    product.assets.find((item) => item.mime_type.startsWith("image/"));
  return (
    <div className="preview-card">
      <div>
        <span className="eyebrow">{brand || "SHOWRA"}</span>
        <h2>{product.name.value || "未命名产品"}</h2>
        <p>{product.description.value || "产品说明待补充。"}</p>
        {canCreatePage && <Button onClick={() => navigate("/pages/new")}>加入销售页面</Button>}
      </div>
      <div className="publish-preview-media">
        <AssetPreview asset={previewAsset} />
      </div>
    </div>
  );
}
function ProductActivity({ product }: { product: RawProduct }) {
  const items = product.assets
    .map((item) => ({
      id: item.id,
      title: `${assetTypeLabel(item.type)}已保存`,
      time: item.created_at,
    }))
    .sort((a, b) => b.time.localeCompare(a.time));
  if (!items.length)
    return <EmptyState title="暂无操作记录" description="产品后续操作会保留在组织审计日志中。" />;
  return (
    <div className="timeline">
      {items.map((item) => (
        <div key={item.id}>
          <i />
          <span>
            <strong>{item.title}</strong>
            <small>{new Date(item.time).toLocaleString("zh-CN")}</small>
          </span>
        </div>
      ))}
    </div>
  );
}

export function SalesPagesPage() {
  const ctx = useShowra();
  const canManage = canManageSales(ctx.organization?.role);
  const [query, setQuery] = useState("");
  const pageRouteParams = new URLSearchParams(window.location.search);
  const [pageFrom, setPageFrom] = useState(
    pageRouteParams.get("published_from") || pageRouteParams.get("from") || "",
  );
  const [pageTo, setPageTo] = useState(
    pageRouteParams.get("published_to") || pageRouteParams.get("to") || "",
  );
  const [pageFilter, setPageFilter] = useState<
    "ALL" | "PUBLIC_CATALOG" | "TARGETED" | "CUSTOMER" | "DRAFT"
  >(pageRouteParams.get("type") === "customer" ? "CUSTOMER" : "ALL");
  const [pageStats, setPageStats] = useState<Record<string, PageAnalyticsState>>({});
  const loadSalesPageAnalytics = async (pageId: string) => {
    try {
      const data = await ctx.api<{ sessions: number; totals: Record<string, number> }>(
        `/pages/${pageId}/analytics`,
      );
      setPageStats((current) => ({ ...current, [pageId]: { data } }));
    } catch (loadError) {
      setPageStats((current) => ({
        ...current,
        [pageId]: {
          ...current[pageId],
          error: loadError instanceof Error ? loadError.message : "统计失败",
        },
      }));
    }
  };
  useEffect(() => {
    ctx.pages.forEach((page) => void loadSalesPageAnalytics(page.id));
  }, [ctx.pages.map((page) => page.id).join(",")]);
  const normalizedQuery = query.trim().toLowerCase();
  const salesPages = ctx.pages
    .filter((page) => {
      const matchesType =
        pageFilter === "ALL" ||
        (pageFilter === "DRAFT" ? page.status === "DRAFT" : page.type === pageFilter);
      const searchable = [
        page.name,
        page.public_slug,
        ...page.share_links.map((link) => link.recipient_name || link.label),
      ]
        .join(" ")
        .toLowerCase();
      const routeTypeMatches =
        pageFilter === "CUSTOMER" ? ["TARGETED", "QUICK_QUOTE"].includes(page.type) : matchesType;
      return (
        routeTypeMatches &&
        dateWithin(page.published_at || undefined, pageFrom, pageTo) &&
        (!normalizedQuery || searchable.includes(normalizedQuery))
      );
    })
    .map((page) => ({
      ...uiPage(page),
      views: pageStats[page.id]?.data?.sessions,
      inquiries: pageStats[page.id]?.data?.totals.inquiry_submit,
      analyticsError: pageStats[page.id]?.error,
      sourcePageId: page.id,
    }));
  return (
    <>
      <PageHeader
        eyebrow="销售页面"
        title="页面与专属方案"
        description="发布公开产品目录，为重点客户创建可追踪的专属页面。"
        actions={
          canManage ? (
            <Button onClick={() => navigate("/pages/new")}>
              <Plus /> 创建销售页面
            </Button>
          ) : undefined
        }
      />
      <div className="tabs">
        {[
          ["全部", "ALL"],
          ["公开目录", "PUBLIC_CATALOG"],
          ["客户专属", "TARGETED"],
          ["客户页面", "CUSTOMER"],
          ["草稿", "DRAFT"],
        ].map(([label, value]) => (
          <button
            key={value}
            className={pageFilter === value ? "active" : ""}
            onClick={() => setPageFilter(value as typeof pageFilter)}
          >
            {label}
            {value === "ALL" && <b>{ctx.pages.length}</b>}
          </button>
        ))}
      </div>
      <section className="panel table-panel">
        <div className="filterbar">
          <div className="searchbox">
            <Search />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索页面名称或客户"
              aria-label="搜索销售页面"
            />
          </div>
          {(query || pageFilter !== "ALL" || pageFrom || pageTo) && (
            <Button
              variant="ghost"
              onClick={() => {
                setQuery("");
                setPageFilter("ALL");
                setPageFrom("");
                setPageTo("");
              }}
            >
              清除筛选
            </Button>
          )}
        </div>
        <Table>
          <thead>
            <tr>
              <th>页面</th>
              <th>类型</th>
              <th>产品</th>
              <th>访问</th>
              <th>询价</th>
              <th>状态</th>
              <th>最近更新</th>
            </tr>
          </thead>
          <tbody>
            {salesPages.map((p) => (
              <tr key={p.id} onClick={() => navigate(`/pages/${p.id}`)}>
                <td>
                  <div className="page-cell">
                    <span className="file-icon">
                      <Globe2 />
                    </span>
                    <span>
                      <strong>{p.name}</strong>
                      <small>{p.slug ? `/p/${p.slug}` : `/pages/${p.id}`}</small>
                    </span>
                  </div>
                </td>
                <td>{p.type}</td>
                <td>{p.products}</td>
                <td>
                  {p.views ?? "—"}
                  {p.analyticsError && (
                    <button
                      className="stats-retry"
                      onClick={(event) => {
                        event.stopPropagation();
                        void loadSalesPageAnalytics(p.sourcePageId);
                      }}
                    >
                      统计失败 · 重试
                    </button>
                  )}
                </td>
                <td>{p.inquiries ?? "—"}</td>
                <td>
                  <Badge>{p.status}</Badge>
                </td>
                <td>{p.updated}</td>
              </tr>
            ))}
          </tbody>
        </Table>
        {!salesPages.length && (
          <EmptyState title="没有匹配的页面" description="调整搜索词或页面类型后重试。" />
        )}
      </section>
    </>
  );
}

type LocalizationCoverage = {
  product_id: string;
  required: number;
  published: number;
  missing: Array<{
    language: string;
    status?: string;
    generation_status?: string;
    missing: string[];
    fix_url: string;
  }>;
  items: Array<{
    language: string;
    status: string;
    generation_status: string;
    missing: string[];
    fix_url: string;
  }>;
};

type PageLocalizedCopy = {
  name: string;
  eyebrow: string;
  hero_title: string;
  hero_description: string;
  cta_label: string;
  response_promise: string;
};

export function PageEditor() {
  const ctx = useShowra();
  const organizationName = ctx.organization?.brand_name || ctx.organization?.name || "Showra";
  const pageDraftKey = `showra_page_editor_v1_${ctx.organization?.id || "unknown"}`;
  const initialPageLanguage = ctx.organization?.default_language === "en" ? "en" : "zh-CN";
  const defaultPageCopies: Record<"zh-CN" | "en", PageLocalizedCopy> = {
    "zh-CN": {
      name: `${organizationName} 产品目录`,
      eyebrow: "已审核产品目录",
      hero_title: `${organizationName} 产品目录`,
      hero_description: ctx.organization?.description || "浏览经供应商确认的产品、规格和采购信息。",
      cta_label: "提交询价",
      response_promise: "供应商会尽快处理并回复。",
    },
    en: {
      name: `${organizationName} Product Catalog`,
      eyebrow: "VERIFIED PRODUCT CATALOG",
      hero_title: "Reliable products for real projects.",
      hero_description: `Browse verified product specifications and purchasing information from ${organizationName}.`,
      cta_label: "Send inquiry",
      response_promise: "The supplier will reply as soon as possible.",
    },
  };
  const [draftHydrated, setDraftHydrated] = useState(false);
  const [step, setStep] = useState(0);
  const [name, setName] = useState(() => defaultPageCopies[initialPageLanguage].name);
  const [slug, setSlug] = useState(() => `${ctx.organization?.slug || "catalog"}-catalog`);
  const [pageType, setPageType] = useState<"PUBLIC_CATALOG" | "TARGETED">("PUBLIC_CATALOG");
  const [recipient, setRecipient] = useState("");
  const [expires, setExpires] = useState("");
  const [password, setPassword] = useState("");
  const [linkSource, setLinkSource] = useState("DIRECT");
  const [linkCampaign, setLinkCampaign] = useState("");
  const [linkOwnerId, setLinkOwnerId] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [language, setLanguage] = useState<"zh-CN" | "en">(initialPageLanguage);
  const [currency, setCurrency] = useState(ctx.organization?.default_currency || "CNY");
  const [eyebrow, setEyebrow] = useState(defaultPageCopies[initialPageLanguage].eyebrow);
  const [heroTitle, setHeroTitle] = useState(defaultPageCopies[initialPageLanguage].hero_title);
  const [heroDescription, setHeroDescription] = useState(
    defaultPageCopies[initialPageLanguage].hero_description,
  );
  const [downloadsAllowed, setDownloadsAllowed] = useState(true);
  const [seoIndex, setSeoIndex] = useState(true);
  const [aiLabelsVisible, setAiLabelsVisible] = useState(true);
  const [ctaLabel, setCtaLabel] = useState(defaultPageCopies[initialPageLanguage].cta_label);
  const [responsePromise, setResponsePromise] = useState(
    defaultPageCopies[initialPageLanguage].response_promise,
  );
  const [pageLocalizations, setPageLocalizations] =
    useState<Record<"zh-CN" | "en", PageLocalizedCopy>>(defaultPageCopies);
  const [responseHours, setResponseHours] = useState(() => {
    const configured = Number(ctx.organization?.business_defaults?.inquiry_response_hours || 24);
    return Number.isFinite(configured) && configured >= 1 && configured <= 720 ? configured : 24;
  });
  const [visibleCommercialFields, setVisibleCommercialFields] = useState([
    "currency",
    "price",
    "price_min",
    "price_max",
    "price_policy",
    "moq",
    "inventory",
    "lead_time_days",
    "trade_terms",
    "certifications",
    "selling_points",
    "variant_options",
  ]);
  const [previewViewport, setPreviewViewport] = useState<"desktop" | "mobile">("desktop");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [publishPending, setPublishPending] = useState(false);
  const [localizationCoverage, setLocalizationCoverage] = useState<
    Record<string, LocalizationCoverage>
  >({});
  const [coverageLoading, setCoverageLoading] = useState(false);
  const [coverageError, setCoverageError] = useState("");
  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(pageDraftKey) || "null") as Record<
        string,
        unknown
      > | null;
      if (stored?.version === 1) {
        const storedLanguage = stored.language === "en" ? "en" : "zh-CN";
        const storedLocalizations =
          stored.pageLocalizations && typeof stored.pageLocalizations === "object"
            ? (stored.pageLocalizations as Partial<Record<"zh-CN" | "en", PageLocalizedCopy>>)
            : {};
        const mergedLocalizations = {
          "zh-CN": { ...defaultPageCopies["zh-CN"], ...storedLocalizations["zh-CN"] },
          en: { ...defaultPageCopies.en, ...storedLocalizations.en },
        };
        const storedCopy = mergedLocalizations[storedLanguage];
        setPageLocalizations(mergedLocalizations);
        setStep(Number(stored.step || 0));
        setName(String(storedCopy.name || stored.name || name));
        setSlug(String(stored.slug || slug));
        setPageType(stored.pageType === "TARGETED" ? "TARGETED" : "PUBLIC_CATALOG");
        setRecipient(String(stored.recipient || ""));
        setExpires(String(stored.expires || ""));
        setPassword("");
        setLinkSource(String(stored.linkSource || "DIRECT"));
        setLinkCampaign(String(stored.linkCampaign || ""));
        setLinkOwnerId(String(stored.linkOwnerId || ""));
        setSelected(Array.isArray(stored.selected) ? stored.selected.map(String) : []);
        setLanguage(storedLanguage);
        setCurrency(String(stored.currency || currency));
        setEyebrow(String(storedCopy.eyebrow || stored.eyebrow || eyebrow));
        setHeroTitle(String(storedCopy.hero_title || stored.heroTitle || heroTitle));
        setHeroDescription(
          String(storedCopy.hero_description || stored.heroDescription || heroDescription),
        );
        setDownloadsAllowed(stored.downloadsAllowed !== false);
        setSeoIndex(stored.seoIndex !== false);
        setAiLabelsVisible(stored.aiLabelsVisible !== false);
        setCtaLabel(String(storedCopy.cta_label || stored.ctaLabel || ctaLabel));
        setResponsePromise(
          String(storedCopy.response_promise || stored.responsePromise || responsePromise),
        );
        setResponseHours(Number(stored.responseHours || responseHours));
        setVisibleCommercialFields(
          Array.isArray(stored.visibleCommercialFields)
            ? stored.visibleCommercialFields.map(String)
            : visibleCommercialFields,
        );
      }
    } catch {
      localStorage.removeItem(pageDraftKey);
    }
    setDraftHydrated(true);
  }, [pageDraftKey]);
  const pageLocalizationPayload: Record<"zh-CN" | "en", PageLocalizedCopy> = {
    ...pageLocalizations,
    [language]: {
      name,
      eyebrow,
      hero_title: heroTitle,
      hero_description: heroDescription,
      cta_label: ctaLabel,
      response_promise: responsePromise,
    },
  };
  const switchPageLanguage = (nextLanguage: string) => {
    const next = nextLanguage === "en" ? "en" : "zh-CN";
    setPageLocalizations(pageLocalizationPayload);
    const copy = pageLocalizationPayload[next] || defaultPageCopies[next];
    setLanguage(next);
    setName(copy.name);
    setEyebrow(copy.eyebrow);
    setHeroTitle(copy.hero_title);
    setHeroDescription(copy.hero_description);
    setCtaLabel(copy.cta_label);
    setResponsePromise(copy.response_promise);
  };
  const pageCopyCoverage = Object.values(pageLocalizationPayload[language]).filter(
    (value) => value.trim().length > 0,
  ).length;
  useEffect(() => {
    if (!draftHydrated) return;
    localStorage.setItem(
      pageDraftKey,
      JSON.stringify({
        version: 1,
        savedAt: new Date().toISOString(),
        step,
        name,
        eyebrow,
        slug,
        pageType,
        recipient,
        expires,
        linkSource,
        linkCampaign,
        linkOwnerId,
        selected,
        language,
        currency,
        heroTitle,
        heroDescription,
        downloadsAllowed,
        seoIndex,
        aiLabelsVisible,
        ctaLabel,
        responsePromise,
        responseHours,
        visibleCommercialFields,
        pageLocalizations: pageLocalizationPayload,
      }),
    );
  }, [
    draftHydrated,
    pageDraftKey,
    step,
    name,
    eyebrow,
    slug,
    pageType,
    recipient,
    expires,
    linkSource,
    linkCampaign,
    linkOwnerId,
    selected,
    language,
    currency,
    heroTitle,
    heroDescription,
    downloadsAllowed,
    seoIndex,
    aiLabelsVisible,
    ctaLabel,
    responsePromise,
    responseHours,
    visibleCommercialFields,
    pageLocalizations,
  ]);
  const selectedProducts = selected
    .map((id) => ctx.products.find((product) => product.id === id))
    .filter(
      (product): product is RawProduct =>
        Boolean(product) &&
        product?.status === "ACTIVE" &&
        product.commercial_terms._demo_data !== true,
    );
  useEffect(() => {
    if (!selectedProducts.length) {
      setLocalizationCoverage({});
      setCoverageError("");
      setCoverageLoading(false);
      return;
    }
    let cancelled = false;
    setCoverageLoading(true);
    setCoverageError("");
    void Promise.allSettled(
      selectedProducts.map((product) =>
        ctx.api<LocalizationCoverage>(
          `/products/${product.id}/localizations/coverage?languages=${encodeURIComponent(language)}`,
        ),
      ),
    ).then((results) => {
      if (cancelled) return;
      const next: Record<string, LocalizationCoverage> = {};
      results.forEach((result, index) => {
        if (result.status === "fulfilled") next[selectedProducts[index].id] = result.value;
      });
      setLocalizationCoverage(next);
      if (results.some((result) => result.status === "rejected"))
        setCoverageError("部分产品的语言发布状态暂时无法确认；为避免错误公开，发布已暂时锁定。");
      setCoverageLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [selected.join("|"), language, ctx.organization?.id]);
  const localizationRequired = Object.values(localizationCoverage).reduce(
    (total, item) => total + item.required,
    0,
  );
  const localizationPublished = Object.values(localizationCoverage).reduce(
    (total, item) => total + item.published,
    0,
  );
  const localizationMissing = selectedProducts.flatMap((product) => {
    const coverage = localizationCoverage[product.id];
    return (coverage?.missing || []).map((item) => ({ product, ...item }));
  });
  const coverageIncomplete =
    selectedProducts.length > 0 &&
    (coverageLoading ||
      Boolean(coverageError) ||
      Object.keys(localizationCoverage).length !== selectedProducts.length ||
      localizationPublished !== localizationRequired);
  const previewProducts = selectedProducts.map((product) => {
    if (language === (ctx.organization?.default_language || "zh-CN")) return product;
    const localization = product.localizations.find(
      (item) => item.language === language && item.status === "PUBLISHED",
    );
    if (!localization) return product;
    return {
      ...product,
      name: { ...product.name, value: localization.name },
      description: { ...product.description, value: localization.description },
      selling_points: localization.selling_points,
    };
  });
  const pagePublishBlockers = Array.from(
    new Set(
      selectedProducts.flatMap((product) => [
        ...serverPublishBlockers(product),
        ...productContractBlockers(product),
      ]),
    ),
  );
  const labels = ["客户与产品", "客户看到的信息", "预览发布"];
  const publishDisabledReason = saving
    ? "正在保存，请稍候。"
    : selectedProducts.length === 0
      ? "至少选择一个已发布的真实产品后才能发布。"
      : pageCopyCoverage < 6
        ? `页面级${language === "en" ? "英文" : "中文"}文案只有 ${pageCopyCoverage}/6，请先补齐。`
        : coverageIncomplete
          ? coverageLoading
            ? "正在核对目标语言的发布完整度。"
            : coverageError ||
              `目标语言只有 ${localizationPublished}/${localizationRequired} 个产品可公开，请先补齐。`
          : pagePublishBlockers.length > 0
            ? `请先处理产品阻断项：${pagePublishBlockers.join("；")}`
            : "";
  const savePage = async (publish: boolean) => {
    if (!Number.isInteger(responseHours) || responseHours < 1 || responseHours > 720) {
      setMessage("预计回复时效必须是 1 到 720 之间的整数小时。");
      setStep(1);
      return;
    }
    if (publish && selectedProducts.length === 0) {
      setMessage("发布前至少需要选择一个已发布的真实产品。");
      setStep(0);
      return;
    }
    if (publish && pageCopyCoverage < 6) {
      setMessage(
        `页面级${language === "en" ? "英文" : "中文"}文案完整度为 ${pageCopyCoverage}/6，请先补齐后再发布。`,
      );
      setPublishPending(false);
      setStep(1);
      return;
    }
    if (publish && coverageIncomplete) {
      setMessage(
        coverageError ||
          `目标语言发布完整度为 ${localizationPublished}/${localizationRequired}，请先逐产品修复；服务端仍会做最终校验。`,
      );
      setPublishPending(false);
      setStep(2);
      return;
    }
    setSaving(true);
    setMessage("");
    try {
      const page = await ctx.api<RawPage>("/pages", {
        method: "POST",
        idempotencyKey: idempotencyKey("page"),
        body: JSON.stringify({
          name,
          type: pageType,
          public_slug: pageType === "PUBLIC_CATALOG" ? slug : null,
          language,
          currency,
          tracking_level: "DETAILED",
          seo_index: pageType === "PUBLIC_CATALOG" && seoIndex,
          configuration: {
            downloads_allowed: downloadsAllowed,
            ai_labels_visible: aiLabelsVisible,
            eyebrow,
            hero_title: heroTitle,
            hero_description: heroDescription,
            cta_label: ctaLabel,
            response_promise: responsePromise,
            response_hours: responseHours,
            visible_commercial_fields: visibleCommercialFields,
            localizations: pageLocalizationPayload,
          },
          page_products: selectedProducts.map((product, position) => ({
            product_id: product.id,
            position,
            is_visible: true,
          })),
        }),
      });
      if (pageType === "TARGETED")
        await ctx.api(`/pages/${page.id}/links`, {
          method: "POST",
          idempotencyKey: idempotencyKey("link"),
          body: JSON.stringify({
            label: `${recipient || "客户"} 专属链接`,
            recipient_name: recipient || "客户",
            expires_at: expires ? new Date(expires).toISOString() : null,
            password,
            source: linkSource,
            campaign: linkCampaign.trim(),
            owner_id: linkOwnerId ? Number(linkOwnerId) : null,
            is_active: true,
          }),
        });
      if (publish)
        await ctx.api(`/pages/${page.id}/publish`, {
          method: "POST",
          body: "{}",
        });
      await ctx.refresh();
      localStorage.removeItem(pageDraftKey);
      navigate(`/pages/${page.id}`);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "页面保存失败");
    } finally {
      setSaving(false);
    }
  };
  return (
    <>
      <div className="crumbs">
        <Link to="/pages">
          <ArrowLeft /> 销售页面
        </Link>
        <ChevronRight /> 创建页面
      </div>
      <PageHeader
        eyebrow="新建销售页面"
        title={name}
        description="草稿已自动保存在本机；刷新或下次回来会从当前步骤继续。"
        actions={
          <>
            <Button variant="secondary" disabled={saving} onClick={() => void savePage(false)}>
              <Save /> 保存草稿
            </Button>
            <Button
              disabled={step === 2 && Boolean(publishDisabledReason)}
              aria-describedby={
                step === 2 && publishDisabledReason ? "publish-disabled-reason" : undefined
              }
              title={step === 2 ? publishDisabledReason || "打开发布确认" : "进入下一步"}
              onClick={() =>
                step === 2 ? setPublishPending(true) : setStep(Math.min(2, step + 1))
              }
            >
              {step === 2 ? "发布页面" : "继续"} <ArrowRight />
            </Button>
          </>
        }
      />
      {message && (
        <p className="form-error" role="alert">
          {message}
        </p>
      )}
      <div className="editor-layout">
        <aside className="panel stepper">
          {labels.map((l, i) => (
            <button
              key={l}
              className={i === step ? "active" : i < step ? "done" : ""}
              onClick={() => setStep(i)}
            >
              <span>{i < step ? <Check /> : i + 1}</span>
              <strong>{l}</strong>
            </button>
          ))}
        </aside>
        <section className="panel editor-main">
          <p className="eyebrow">步骤 {step + 1} / 3</p>
          <h2>{labels[step]}</h2>
          <p className="muted">
            {step === 0
              ? "先说明发给谁，再挑选客户要看的产品。"
              : step === 1
                ? "只勾选愿意让客户看到的真实商业信息。"
                : "用右侧真实页面预览确认，发布后即可分享。"}
          </p>
          <div className="editor-step-content" key={step}>
            {step === 0 ? (
              <div className="editor-section-stack">
                <ChoiceCards
                  selected={pageType}
                  onSelect={setPageType}
                  recipient={recipient}
                  onRecipient={setRecipient}
                  expires={expires}
                  onExpires={setExpires}
                />
                {pageType === "TARGETED" && (
                  <div className="editor-form link-origin-fields">
                    <label>
                      客户来源
                      <select
                        value={linkSource}
                        onChange={(event) => setLinkSource(event.target.value)}
                      >
                        <option value="DIRECT">直接联系</option>
                        <option value="EMAIL">邮件</option>
                        <option value="WHATSAPP">WhatsApp</option>
                        <option value="WECHAT">微信</option>
                        <option value="TRADE_SHOW">展会</option>
                        <option value="PARTNER">合作伙伴</option>
                        <option value="OTHER">其他</option>
                      </select>
                    </label>
                    <label>
                      活动
                      <input
                        value={linkCampaign}
                        onChange={(event) => setLinkCampaign(event.target.value)}
                        placeholder="例如 2026 秋季展会"
                      />
                    </label>
                    <label className="wide">
                      负责人
                      <select
                        value={linkOwnerId}
                        onChange={(event) => setLinkOwnerId(event.target.value)}
                      >
                        <option value="">暂不指定</option>
                        {ctx.members
                          .filter((member) => member.is_active !== false)
                          .map((member) => (
                            <option value={String(member.user_id)} key={String(member.id)}>
                              {String(member.email)}
                            </option>
                          ))}
                      </select>
                      <small>仅显示当前企业有效成员。</small>
                    </label>
                  </div>
                )}
                <div>
                  <h3>选择产品</h3>
                  <ProductSelector
                    selected={selected}
                    onToggle={(id) =>
                      setSelected((current) =>
                        current.includes(id)
                          ? current.filter((item) => item !== id)
                          : [...current, id],
                      )
                    }
                  />
                </div>
              </div>
            ) : step === 1 ? (
              <div className="editor-section-stack">
                <div className="page-copy-coverage" role="status">
                  <span>
                    <Globe2 />
                    <strong>
                      页面级{language === "en" ? "英文" : "中文"}文案 {pageCopyCoverage}/6
                    </strong>
                  </span>
                  <small>名称、眉题、封面标题、封面说明、询价按钮和回复承诺必须全部填写。</small>
                </div>
                <div className="editor-form">
                  <label className="wide">
                    页面名称
                    <input value={name} onChange={(event) => setName(event.target.value)} />
                  </label>
                  <label className="wide">
                    封面眉题
                    <input value={eyebrow} onChange={(event) => setEyebrow(event.target.value)} />
                  </label>
                  <label className="wide">
                    封面标题
                    <input
                      value={heroTitle}
                      onChange={(event) => setHeroTitle(event.target.value)}
                    />
                  </label>
                  <label className="wide">
                    封面说明
                    <textarea
                      value={heroDescription}
                      onChange={(event) => setHeroDescription(event.target.value)}
                    />
                  </label>
                </div>
                <VisibleCommercialFieldsEditor
                  value={visibleCommercialFields}
                  onChange={setVisibleCommercialFields}
                />
                <VisibilityEditor value={downloadsAllowed} onChange={setDownloadsAllowed} />
                <InquiryEditor
                  cta={ctaLabel}
                  onCta={setCtaLabel}
                  promise={responsePromise}
                  onPromise={setResponsePromise}
                  hours={responseHours}
                  onHours={setResponseHours}
                />
                <details className="advanced-settings">
                  <summary>
                    <Settings2 /> 高级设置：品牌、地址、语言、SEO、追踪与密码
                  </summary>
                  <BrandEditor
                    name={name}
                    slug={slug}
                    onName={setName}
                    onSlug={setSlug}
                    brand={ctx.organization?.brand_name || ctx.organization?.name || "SHOWRA"}
                    language={language}
                    onLanguage={switchPageLanguage}
                    currency={currency}
                    onCurrency={setCurrency}
                    heroTitle={heroTitle}
                    onHeroTitle={setHeroTitle}
                    heroDescription={heroDescription}
                    onHeroDescription={setHeroDescription}
                    hideHero
                  />
                  {pageType === "TARGETED" && (
                    <label className="advanced-password">
                      访问密码（可选）
                      <input
                        type="password"
                        value={password}
                        onChange={(event) => setPassword(event.target.value)}
                        autoComplete="new-password"
                      />
                      <small>
                        为保护客户访问凭据，密码不会保存在本机草稿中；发布前请重新填写。
                      </small>
                    </label>
                  )}
                  <TrackingEditor
                    seo={seoIndex}
                    onSeo={setSeoIndex}
                    aiLabels={aiLabelsVisible}
                    onAiLabels={setAiLabelsVisible}
                  />
                </details>
              </div>
            ) : (
              <>
                <section className="localization-publish-gate" aria-live="polite">
                  <header>
                    <span>
                      <strong>目标语言发布完整度</strong>
                      <small>
                        {language === "en" ? "English" : "简体中文"} · 仅已发布内容进入买家页
                      </small>
                    </span>
                    <Badge
                      tone={
                        !coverageLoading && !coverageError && !coverageIncomplete
                          ? "success"
                          : "warning"
                      }
                    >
                      {coverageLoading
                        ? "核对中"
                        : `${localizationPublished}/${localizationRequired || selectedProducts.length}`}
                    </Badge>
                  </header>
                  <p>
                    {language === ctx.organization?.default_language
                      ? "默认语言回退到已确认的产品基础名称和描述；未确认字段仍会阻断发布。"
                      : "目标语言只使用 PUBLISHED 译文；草稿、已审核但未发布或字段缺失时，不会用机器译稿悄悄回退。"}
                  </p>
                  {coverageError && (
                    <p className="form-error" role="alert">
                      <AlertTriangle /> {coverageError}
                    </p>
                  )}
                  {localizationMissing.map((item) => (
                    <div
                      className="localization-gate-item"
                      key={`${item.product.id}:${item.language}`}
                    >
                      <span>
                        <strong>
                          {String(item.product.name.value || item.product.model_number.value)}
                        </strong>
                        <small>
                          缺少：{item.missing.join("、") || "已发布译文"}
                          {item.generation_status === "FAILED" ? " · 上次机器生成失败" : ""}
                        </small>
                      </span>
                      <Button variant="secondary" onClick={() => navigate(item.fix_url)}>
                        去修复
                      </Button>
                    </div>
                  ))}
                </section>
                <FinalPreview
                  count={selectedProducts.length}
                  slug={slug}
                  type={pageType}
                  title={heroTitle}
                  language={language}
                  cta={ctaLabel}
                  responseHours={responseHours}
                  blockers={pagePublishBlockers}
                />
              </>
            )}
            {step === 2 && publishDisabledReason && (
              <p className="publish-disabled-reason" id="publish-disabled-reason">
                <AlertTriangle /> {publishDisabledReason}
              </p>
            )}
          </div>
          <footer>
            <Button
              variant="ghost"
              disabled={step === 0}
              onClick={() => setStep(Math.max(0, step - 1))}
            >
              <ArrowLeft /> 上一步
            </Button>
            <Button
              disabled={saving || (step === 2 && Boolean(publishDisabledReason))}
              aria-describedby={
                step === 2 && publishDisabledReason ? "publish-disabled-reason" : undefined
              }
              title={step === 2 ? publishDisabledReason || "打开发布确认" : "保存本步设置并继续"}
              onClick={() => (step === 2 ? setPublishPending(true) : setStep(step + 1))}
            >
              {step === 2 ? "发布页面" : "继续"} <ArrowRight />
            </Button>
          </footer>
        </section>
        <LiveSalesPagePreview
          organization={ctx.organization || undefined}
          pageName={name}
          slug={slug}
          pageType={pageType}
          recipient={recipient}
          language={language}
          currency={currency}
          eyebrow={eyebrow}
          heroTitle={heroTitle || name}
          heroDescription={heroDescription}
          ctaLabel={ctaLabel}
          responsePromise={responsePromise}
          responseHours={responseHours}
          downloadsAllowed={downloadsAllowed}
          aiLabelsVisible={aiLabelsVisible}
          visibleCommercialFields={visibleCommercialFields}
          products={previewProducts}
          viewport={previewViewport}
          onViewport={setPreviewViewport}
        />
      </div>
      {publishPending && (
        <Modal title="发布这个销售页面？" onClose={() => setPublishPending(false)}>
          <div className="confirm-dialog-content">
            <p>
              {pageType === "PUBLIC_CATALOG"
                ? "任何获得公开地址的人都能看到此页面。"
                : `仅获得客户专属链接${password ? "和访问密码" : ""}的人能看到此页面。`}
              页面将展示 {selectedProducts.length} 个产品
              {pageType === "TARGETED"
                ? `，客户为“${recipient || "未命名客户"}”${expires ? `，有效期至 ${new Date(expires).toLocaleDateString("zh-CN")}` : "，未设置到期时间"}`
                : `，公开地址为 ${SHOWROOM_BASE}/p/${slug}`}
              。{formatResponseHours(responseHours)}。
            </p>
            {pagePublishBlockers.length > 0 && (
              <div className="blocking">
                <AlertTriangle />
                <span>
                  <strong>服务端产品阻断项</strong>
                  <small>{pagePublishBlockers.join("；")}</small>
                </span>
              </div>
            )}
            <div>
              <Button variant="secondary" onClick={() => setPublishPending(false)}>
                取消
              </Button>
              <Button
                disabled={saving || selectedProducts.length === 0 || pagePublishBlockers.length > 0}
                onClick={() => void savePage(true)}
              >
                {saving ? "发布中…" : "确认发布"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

function LiveSalesPagePreview({
  organization,
  pageName,
  slug,
  pageType,
  recipient,
  language,
  currency,
  eyebrow,
  heroTitle,
  heroDescription,
  ctaLabel,
  responsePromise,
  responseHours,
  downloadsAllowed,
  aiLabelsVisible,
  visibleCommercialFields,
  products,
  viewport,
  onViewport,
}: {
  organization?: Organization;
  pageName: string;
  slug: string;
  pageType: "PUBLIC_CATALOG" | "TARGETED";
  recipient: string;
  language: string;
  currency: string;
  eyebrow: string;
  heroTitle: string;
  heroDescription: string;
  ctaLabel: string;
  responsePromise: string;
  responseHours: number;
  downloadsAllowed: boolean;
  aiLabelsVisible: boolean;
  visibleCommercialFields: string[];
  products: RawProduct[];
  viewport: "desktop" | "mobile";
  onViewport: (viewport: "desktop" | "mobile") => void;
}) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  const frameHostRef = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(1);
  const frameSize =
    viewport === "desktop" ? { width: 1440, height: 960 } : { width: 390, height: 844 };
  const previewOrigin = useMemo(() => new URL(SHOWROOM_BASE).origin, []);
  const publicProducts = useMemo(
    () =>
      products.map((product) => {
        const confirmed = new Set(
          Array.isArray(product.commercial_terms?._confirmed_fields)
            ? product.commercial_terms._confirmed_fields.map(String)
            : [],
        );
        const publicFact = (fact: FactField<string>) => ({
          value: fact.confirmation_status === "confirmed" ? fact.value : null,
          confirmation_status:
            fact.confirmation_status === "confirmed" ? "confirmed" : "unconfirmed",
        });
        return {
          id: product.id,
          name: publicFact(product.name),
          model_number: publicFact(product.model_number),
          description: publicFact(product.description),
          selling_points:
            confirmed.has("selling_points") && visibleCommercialFields.includes("selling_points")
              ? product.selling_points
              : [],
          certifications:
            confirmed.has("certifications") && visibleCommercialFields.includes("certifications")
              ? product.certifications
              : [],
          commercial_terms: Object.fromEntries(
            [
              "currency",
              "price",
              "price_min",
              "price_max",
              "moq",
              "lead_time_days",
              "trade_terms",
              "price_policy",
            ]
              .filter(
                (key) =>
                  confirmed.has(key) &&
                  visibleCommercialFields.includes(key) &&
                  key in product.commercial_terms,
              )
              .map((key) => [key, product.commercial_terms[key]]),
          ),
          attributes: product.attributes
            .filter(
              (attribute) =>
                attribute.visibility === "PUBLIC" &&
                attribute.confirmation_status === "confirmed" &&
                attribute.value_status === "PRESENT",
            )
            .map((attribute) => ({
              id: attribute.id,
              key: attribute.key,
              display_name: attribute.display_name,
              value: attribute.value,
              unit: attribute.unit,
              confirmation_status: attribute.confirmation_status,
            })),
          variants: product.variants.map((variant) => ({
            id: variant.id,
            sku: variant.sku,
            option_values:
              confirmed.has("variant_options") &&
              visibleCommercialFields.includes("variant_options")
                ? variant.option_values || {}
                : {},
            ...(confirmed.has("moq") && visibleCommercialFields.includes("moq")
              ? { moq: variant.moq }
              : {}),
            ...(confirmed.has("price") && visibleCommercialFields.includes("price")
              ? { price: variant.price }
              : {}),
            ...(confirmed.has("currency") && visibleCommercialFields.includes("currency")
              ? { currency: variant.currency }
              : {}),
            ...(confirmed.has("lead_time_days") &&
            visibleCommercialFields.includes("lead_time_days")
              ? { lead_time_days: variant.lead_time_days }
              : {}),
          })),
          assets: product.assets.filter(
            (asset) =>
              asset.type !== "ORIGINAL_IMAGE" &&
              String(asset.public_visibility) === "PUBLIC" &&
              asset.qa_status === "PASSED",
          ),
          published_at: product.published_at,
          updated_at: product.updated_at,
        };
      }),
    [products, visibleCommercialFields],
  );
  const previewPage = useMemo(
    () => ({
      id: "00000000-0000-0000-0000-000000000000",
      name: pageName,
      type: pageType,
      status: "DRAFT",
      public_slug: pageType === "PUBLIC_CATALOG" ? slug : undefined,
      language,
      currency,
      tracking_level: "DETAILED",
      seo_index: false,
      configuration: {
        downloads_allowed: downloadsAllowed,
        ai_labels_visible: aiLabelsVisible,
        eyebrow,
        hero_title: heroTitle,
        hero_description: heroDescription,
        cta_label: ctaLabel,
        response_promise: responsePromise,
        response_hours: responseHours,
        visible_commercial_fields: visibleCommercialFields,
      },
      response_hours: responseHours,
      recipient:
        pageType === "TARGETED" && recipient
          ? { name: recipient, label: `${recipient} 专属页面` }
          : undefined,
      organization: {
        id: organization?.id || "00000000-0000-0000-0000-000000000000",
        name: organization?.name || "Showra",
        brand_name: organization?.brand_name || organization?.name || "Showra",
        description: organization?.description || "",
        brand_settings: organization?.brand_settings || {},
        contact_settings: organization?.contact_settings || {},
      },
      products: publicProducts,
      access: {
        generated_at: new Date().toISOString(),
        downloads_allowed: downloadsAllowed,
        ai_labels_visible: aiLabelsVisible,
      },
    }),
    [
      aiLabelsVisible,
      ctaLabel,
      currency,
      downloadsAllowed,
      eyebrow,
      heroDescription,
      heroTitle,
      language,
      organization,
      pageName,
      pageType,
      publicProducts,
      recipient,
      responsePromise,
      responseHours,
      slug,
      visibleCommercialFields,
    ],
  );
  const sendPreview = () =>
    frameRef.current?.contentWindow?.postMessage(
      { type: "showra:preview-page", page: previewPage },
      previewOrigin,
    );

  useEffect(() => {
    sendPreview();
  }, [previewPage, previewOrigin]);
  useEffect(() => {
    const receive = (event: MessageEvent<{ type?: string }>) => {
      if (event.origin === previewOrigin && event.data?.type === "showra:preview-ready")
        sendPreview();
    };
    window.addEventListener("message", receive);
    return () => window.removeEventListener("message", receive);
  }, [previewOrigin, previewPage]);
  useLayoutEffect(() => {
    const host = frameHostRef.current;
    if (!host) return;
    const update = () => setScale(Math.min(1, Math.max(0.2, host.clientWidth / frameSize.width)));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(host);
    return () => observer.disconnect();
  }, [frameSize.width]);

  return (
    <aside className="panel live-preview" aria-label="销售页面实时预览">
      <header className="live-preview-header">
        <span>
          <Eye />
          <strong>实时预览</strong>
          <small>与发布页面使用同一渲染器</small>
        </span>
        <div className="preview-viewport" aria-label="预览尺寸">
          <button
            className={viewport === "desktop" ? "active" : ""}
            onClick={() => onViewport("desktop")}
            aria-label="桌面预览"
            aria-pressed={viewport === "desktop"}
          >
            <Monitor />
          </button>
          <button
            className={viewport === "mobile" ? "active" : ""}
            onClick={() => onViewport("mobile")}
            aria-label="手机预览"
            aria-pressed={viewport === "mobile"}
          >
            <Smartphone />
          </button>
        </div>
      </header>
      <div className={`showroom-preview-stage ${viewport}`} ref={frameHostRef}>
        <div
          className="showroom-preview-canvas"
          style={{ width: frameSize.width * scale, height: frameSize.height * scale }}
        >
          <iframe
            ref={frameRef}
            title="公开销售页面真实预览"
            src={`${SHOWROOM_BASE}/preview`}
            onLoad={sendPreview}
            style={{
              width: frameSize.width,
              height: frameSize.height,
              transform: `scale(${scale})`,
            }}
          />
        </div>
      </div>
    </aside>
  );
}
function ChoiceCards({
  selected,
  onSelect,
  recipient,
  onRecipient,
  expires,
  onExpires,
}: {
  selected: "PUBLIC_CATALOG" | "TARGETED";
  onSelect: (value: "PUBLIC_CATALOG" | "TARGETED") => void;
  recipient: string;
  onRecipient: (value: string) => void;
  expires: string;
  onExpires: (value: string) => void;
}) {
  return (
    <div className="choice-grid">
      <button
        type="button"
        className={selected === "PUBLIC_CATALOG" ? "selected" : ""}
        onClick={() => onSelect("PUBLIC_CATALOG")}
        aria-pressed={selected === "PUBLIC_CATALOG"}
      >
        <Globe2 />
        <strong>公开产品目录</strong>
        <span>可被搜索引擎发现，适合长期展示产品系列。</span>
        {selected === "PUBLIC_CATALOG" && (
          <CheckCircle2 className="choice-check" aria-hidden="true" />
        )}
      </button>
      <button
        type="button"
        className={selected === "TARGETED" ? "selected" : ""}
        onClick={() => onSelect("TARGETED")}
        aria-pressed={selected === "TARGETED"}
      >
        <UserRound />
        <strong>客户专属页面</strong>
        <span>带来源归因、有效期和客户覆盖价格。</span>
        {selected === "TARGETED" && <CheckCircle2 className="choice-check" aria-hidden="true" />}
      </button>
      {selected === "TARGETED" && (
        <div className="editor-form wide">
          <label>
            客户称呼
            <input
              value={recipient}
              onChange={(event) => onRecipient(event.target.value)}
              placeholder="例如 Hanul Engineering"
            />
          </label>
          <label>
            有效期
            <input
              type="date"
              value={expires}
              onChange={(event) => onExpires(event.target.value)}
            />
          </label>
        </div>
      )}
    </div>
  );
}
function ProductSelector({
  selected,
  onToggle,
}: {
  selected: string[];
  onToggle: (id: string) => void;
}) {
  const products = useShowra()
    .products.filter(
      (product) => product.status === "ACTIVE" && product.commercial_terms._demo_data !== true,
    )
    .map(uiProduct);
  return (
    <>
      <div className="searchbox">
        <Search />
        <input placeholder="搜索已发布产品" />
      </div>
      <div className="select-products">
        {products.length ? (
          products.map((p) => (
            <label key={p.id}>
              <input
                type="checkbox"
                checked={selected.includes(p.id)}
                onChange={() => onToggle(p.id)}
              />
              <ProductThumb tone={p.tone} asset={p.asset} />
              <span>
                <strong>{p.name}</strong>
                <small>{p.model}</small>
              </span>
              <Badge>{p.status}</Badge>
            </label>
          ))
        ) : (
          <div className="select-products-empty">
            <PackageCheck />
            <strong>暂无可用于页面的产品</strong>
            <span>请先发布商品；演示商品不会出现在这里。</span>
          </div>
        )}
      </div>
    </>
  );
}
function BrandEditor({
  name,
  slug,
  onName,
  onSlug,
  brand,
  language,
  onLanguage,
  currency,
  onCurrency,
  heroTitle,
  onHeroTitle,
  heroDescription,
  onHeroDescription,
  hideHero = false,
}: {
  name: string;
  slug: string;
  onName: (value: string) => void;
  onSlug: (value: string) => void;
  brand: string;
  language: string;
  onLanguage: (value: string) => void;
  currency: string;
  onCurrency: (value: string) => void;
  heroTitle: string;
  onHeroTitle: (value: string) => void;
  heroDescription: string;
  onHeroDescription: (value: string) => void;
  hideHero?: boolean;
}) {
  return (
    <div className="editor-form">
      <label>
        页面名称
        <input value={name} onChange={(event) => onName(event.target.value)} />
      </label>
      <label>
        公开地址
        <input
          value={slug}
          onChange={(event) => onSlug(event.target.value.toLowerCase().replace(/[^a-z0-9-]/g, ""))}
        />
      </label>
      <label>
        品牌名称
        <input value={brand} readOnly />
      </label>
      <label>
        编辑与发布语言
        <select value={language} onChange={(event) => onLanguage(event.target.value)}>
          <option value="en">English</option>
          <option value="zh-CN">简体中文</option>
          <option value="es">Español</option>
        </select>
      </label>
      <label>
        默认币种
        <select value={currency} onChange={(event) => onCurrency(event.target.value)}>
          <option>USD</option>
          <option>CNY</option>
          <option>EUR</option>
        </select>
      </label>
      {!hideHero && (
        <>
          <label className="wide">
            封面标题
            <input value={heroTitle} onChange={(event) => onHeroTitle(event.target.value)} />
          </label>
          <label className="wide">
            封面说明
            <textarea
              value={heroDescription}
              onChange={(event) => onHeroDescription(event.target.value)}
            />
          </label>
        </>
      )}
    </div>
  );
}

function VisibleCommercialFieldsEditor({
  value,
  onChange,
}: {
  value: string[];
  onChange: (value: string[]) => void;
}) {
  const choices = [
    {
      label: "价格",
      help: "价格、币种与价格说明",
      keys: ["currency", "price", "price_min", "price_max", "price_policy"],
    },
    { label: "起订量", help: "产品和规格的最低采购量", keys: ["moq"] },
    { label: "库存", help: "按企业库存展示策略显示", keys: ["inventory"] },
    { label: "交期", help: "预计生产或发货天数", keys: ["lead_time_days"] },
    { label: "贸易条款", help: "例如 FOB、EXW", keys: ["trade_terms"] },
    { label: "认证", help: "仅展示已确认的认证", keys: ["certifications"] },
  ];
  return (
    <section className="commercial-visibility" aria-labelledby="commercial-visibility-title">
      <div>
        <strong id="commercial-visibility-title">客户能看到哪些商业信息</strong>
        <small>关闭后，预览和正式页面都会隐藏对应字段。</small>
      </div>
      <div className="commercial-switches">
        {choices.map((choice) => {
          const checked = choice.keys.every((key) => value.includes(key));
          return (
            <label key={choice.label}>
              <span>
                <strong>{choice.label}</strong>
                <small>{choice.help}</small>
              </span>
              <input
                type="checkbox"
                checked={checked}
                onChange={(event) =>
                  onChange(
                    event.target.checked
                      ? Array.from(new Set([...value, ...choice.keys]))
                      : value.filter((key) => !choice.keys.includes(key)),
                  )
                }
              />
            </label>
          );
        })}
      </div>
    </section>
  );
}
function VisibilityEditor({
  value,
  onChange,
}: {
  value: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <div className="settings-list">
      <label>
        <span>
          <strong>允许下载产品目录与认证文件</strong>
          <small>可在单个产品上覆盖此设置</small>
        </span>
        <input
          type="checkbox"
          checked={value}
          onChange={(event) => onChange(event.target.checked)}
        />
      </label>
    </div>
  );
}
function InquiryEditor({
  cta,
  onCta,
  promise,
  onPromise,
  hours,
  onHours,
}: {
  cta: string;
  onCta: (value: string) => void;
  promise: string;
  onPromise: (value: string) => void;
  hours: number;
  onHours: (value: number) => void;
}) {
  return (
    <div className="editor-form">
      <label>
        主按钮文案
        <input value={cta} onChange={(event) => onCta(event.target.value)} />
      </label>
      <label>
        补充回复说明（可选）
        <input
          value={promise}
          onChange={(event) => onPromise(event.target.value)}
          placeholder="例如：复杂定制项目会先确认图纸"
        />
      </label>
      <div className="wide response-hours-editor">
        <span>预计回复时效</span>
        <div className="response-hour-presets">
          {[24, 48, 72].map((value) => (
            <button
              type="button"
              className={hours === value ? "active" : ""}
              onClick={() => onHours(value)}
              key={value}
            >
              {value / 24} 天
            </button>
          ))}
          <label>
            自定义
            <input
              type="number"
              min={1}
              max={720}
              step={1}
              value={hours}
              aria-describedby="response-hours-help"
              onChange={(event) => onHours(Number(event.target.value))}
            />
            小时
          </label>
        </div>
        <small id="response-hours-help">
          买家会看到“{formatResponseHours(Math.max(1, Math.min(720, hours || 1)))}
          ”，首次回复截止时间也使用同一个数值。
        </small>
      </div>
      <label className="wide">
        必填字段
        <div className="chip-input">
          <Badge>姓名</Badge>
          <Badge>公司</Badge>
          <Badge>邮箱</Badge>
          <Badge>国家</Badge>
        </div>
      </label>
    </div>
  );
}
function TrackingEditor({
  seo,
  onSeo,
  aiLabels,
  onAiLabels,
}: {
  seo: boolean;
  onSeo: (value: boolean) => void;
  aiLabels: boolean;
  onAiLabels: (value: boolean) => void;
}) {
  return (
    <div className="settings-list">
      {[
        ["允许匿名页面分析", true, undefined],
        ["启用询价来源归因", true, undefined],
        ["允许搜索引擎收录", seo, onSeo],
        ["显示 AI 生成内容标签", aiLabels, onAiLabels],
      ].map(([label, checked, setter], i) => (
        <label key={String(label)}>
          <span>
            <strong>{String(label)}</strong>
            <small>{i === 0 ? "仅收集合规的匿名汇总数据" : "发布后仍可修改"}</small>
          </span>
          <input
            type="checkbox"
            checked={Boolean(checked)}
            disabled={!setter}
            onChange={(event) => typeof setter === "function" && setter(event.target.checked)}
          />
        </label>
      ))}
    </div>
  );
}
function FinalPreview({
  count,
  slug,
  type,
  title,
  language,
  cta,
  responseHours,
  blockers,
}: {
  count: number;
  slug: string;
  type: string;
  title: string;
  language: string;
  cta: string;
  responseHours: number;
  blockers: string[];
}) {
  const checks: Array<{ label: string; status: "ready" | "blocked" | "review" }> = [
    {
      label: count > 0 ? `${count} 个已发布产品已选择` : "尚未选择可发布产品",
      status: count > 0 ? "ready" : "blocked",
    },
    {
      label:
        title.trim() && language ? `页面标题和语言已填写（${language}）` : "页面标题或语言尚未填写",
      status: title.trim() && language ? "ready" : "blocked",
    },
    {
      label:
        cta.trim() && Number.isInteger(responseHours) && responseHours >= 1 && responseHours <= 720
          ? `询价按钮已填写，承诺${formatResponseHours(responseHours)}`
          : "询价按钮或回复时效需要补充",
      status:
        cta.trim() && Number.isInteger(responseHours) && responseHours >= 1 && responseHours <= 720
          ? "ready"
          : "blocked",
    },
    {
      label: blockers.length ? `产品仍有 ${blockers.length} 个发布阻断项` : "产品通过当前发布检查",
      status: blockers.length ? "blocked" : "ready",
    },
    { label: "品牌、密码、SEO 与追踪属于可选设置，请按需要检查", status: "review" },
  ];
  return (
    <div className="publish-checklist">
      {checks.map((check) => (
        <span
          key={check.label}
          className={
            check.status === "blocked"
              ? "publish-check-blocked"
              : check.status === "review"
                ? "publish-check-review"
                : undefined
          }
        >
          {check.status === "ready" ? (
            <CheckCircle2 />
          ) : check.status === "review" ? (
            <Eye />
          ) : (
            <AlertTriangle />
          )}
          <strong>{check.label}</strong>
        </span>
      ))}
      <div>
        <Globe2 />
        <span>
          <strong>即将发布到</strong>
          <small>
            {type === "PUBLIC_CATALOG" ? `${SHOWROOM_BASE}/p/${slug}` : "发布后生成客户专属链接"}
          </small>
        </span>
      </div>
    </div>
  );
}

export function PublishedPage() {
  const ctx = useShowra();
  const canManage = canManageSales(ctx.organization?.role);
  const page = ctx.pages.find((item) => item.id === currentPathId());
  const [analytics, setAnalytics] = useState<{
    totals: Record<string, number>;
    sessions: number;
    top_products: Array<{
      product_id: string;
      product__name: FactField<string>;
      views: number;
      cart_adds: number;
    }>;
    timeline: Array<{
      date: string;
      page_views: number;
      product_views: number;
      cart_adds: number;
      inquiries: number;
    }>;
  } | null>(null);
  const [message, setMessage] = useState("");
  const [qrOpen, setQrOpen] = useState(false);
  const [selectedShareLinkId, setSelectedShareLinkId] = useState("");
  const [linkEditorOpen, setLinkEditorOpen] = useState(false);
  const [editingLinkId, setEditingLinkId] = useState("");
  const [linkBusy, setLinkBusy] = useState(false);
  const [linkDraft, setLinkDraft] = useState({
    recipient: "",
    source: "DIRECT",
    campaign: "",
    ownerId: "",
    expiresAt: "",
    isActive: true,
    newPassword: "",
  });
  const [pendingAction, setPendingAction] = useState<
    "publish" | "pause" | "resume" | "archive" | ""
  >("");
  useEffect(() => {
    if (page)
      void ctx
        .api<typeof analytics>(`/pages/${page.id}/analytics`)
        .then(setAnalytics)
        .catch((error) => setMessage(error instanceof Error ? error.message : "分析加载失败"));
  }, [page?.id]);
  if (!page)
    return (
      <EmptyState
        title="未找到销售页面"
        description="页面可能已归档，或你没有访问权限。"
        action={<Button onClick={() => navigate("/pages")}>返回页面列表</Button>}
      />
    );
  const products = page.page_products.map((entry, index) => uiProduct(entry.product, index));
  const pageResponseHours = Number(page.response_hours || page.configuration.response_hours || 24);
  const pageBlockers = Array.from(
    new Set(
      page.page_products.flatMap((entry) => [
        ...serverPublishBlockers(entry.product),
        ...productContractBlockers(entry.product),
      ]),
    ),
  );
  const selectedShareLink = page.share_links.find((link) => link.id === selectedShareLinkId);
  const publicUrl = selectedShareLink
    ? `${SHOWROOM_BASE}/s/${selectedShareLink.token}`
    : page.type === "PUBLIC_CATALOG"
      ? `${SHOWROOM_BASE}/p/${page.public_slug}`
      : page.share_links.length === 1
        ? `${SHOWROOM_BASE}/s/${page.share_links[0].token}`
        : "";
  const timeline = analytics?.timeline || [];
  const chartMax = Math.max(1, ...timeline.flatMap((item) => [item.page_views, item.inquiries]));
  const chartPoints = (key: "page_views" | "inquiries") =>
    timeline
      .map((item, index) => {
        const x = timeline.length === 1 ? 350 : (index / (timeline.length - 1)) * 700;
        const y = 170 - (item[key] / chartMax) * 150;
        return `${x},${y}`;
      })
      .join(" ");
  const action = async (next: "publish" | "pause" | "resume" | "archive") => {
    setMessage("");
    try {
      await ctx.api(`/pages/${page.id}/${next}`, {
        method: "POST",
        body: "{}",
      });
      await ctx.refresh();
      setMessage(
        next === "publish" || next === "resume"
          ? "页面已发布，可打开页面查看或随时暂停"
          : next === "pause"
            ? "页面已暂停，访客暂时无法访问"
            : "页面已归档",
      );
      setPendingAction("");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "操作失败");
    }
  };
  const saveLink = async () => {
    if (!linkDraft.recipient.trim()) return;
    setLinkBusy(true);
    try {
      const payload = {
        label: `${linkDraft.recipient.trim()} 专属链接`,
        recipient_name: linkDraft.recipient.trim(),
        source: linkDraft.source,
        campaign: linkDraft.campaign.trim(),
        owner_id: linkDraft.ownerId ? Number(linkDraft.ownerId) : null,
        expires_at: linkDraft.expiresAt
          ? new Date(`${linkDraft.expiresAt}T23:59:59`).toISOString()
          : null,
        is_active: linkDraft.isActive,
        ...(linkDraft.newPassword ? { password: linkDraft.newPassword } : {}),
      };
      const link = await ctx.api<{ access_url: string; token: string }>(
        editingLinkId ? `/pages/${page.id}/links/${editingLinkId}` : `/pages/${page.id}/links`,
        {
          method: editingLinkId ? "PATCH" : "POST",
          idempotencyKey: editingLinkId ? undefined : idempotencyKey("link"),
          body: JSON.stringify(payload),
        },
      );
      if (!editingLinkId) await navigator.clipboard.writeText(`${SHOWROOM_BASE}/s/${link.token}`);
      await ctx.refresh();
      setMessage(
        editingLinkId
          ? "客户链接已更新；新设置会用于后续访问和归因"
          : "客户专属链接已创建并复制，来源信息会随询价保留",
      );
      setLinkEditorOpen(false);
      setEditingLinkId("");
      setLinkDraft({
        recipient: "",
        source: "DIRECT",
        campaign: "",
        ownerId: "",
        expiresAt: "",
        isActive: true,
        newPassword: "",
      });
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "链接创建失败");
    } finally {
      setLinkBusy(false);
    }
  };
  const openNewLink = () => {
    setEditingLinkId("");
    setLinkDraft({
      recipient: "",
      source: "DIRECT",
      campaign: "",
      ownerId: "",
      expiresAt: "",
      isActive: true,
      newPassword: "",
    });
    setLinkEditorOpen(true);
  };
  const openLinkEditor = (link: RawPage["share_links"][number]) => {
    setEditingLinkId(link.id);
    setLinkDraft({
      recipient: link.recipient_name || link.label || "",
      source: link.source || "DIRECT",
      campaign: link.campaign || "",
      ownerId: link.owner_id ? String(link.owner_id) : "",
      expiresAt: link.expires_at ? link.expires_at.slice(0, 10) : "",
      isActive: link.is_active !== false,
      newPassword: "",
    });
    setLinkEditorOpen(true);
  };
  const copyShareText = async (channel: "wechat" | "whatsapp") => {
    const copy =
      channel === "wechat"
        ? `您好，这是 ${ctx.organization?.brand_name || ctx.organization?.name || "我们"} 为您整理的产品资料：${page.name}\n${publicUrl}\n如需报价，直接在页面提交采购需求即可。`
        : `Hello, here is our product catalog for you: ${page.name}\n${publicUrl}\nPlease submit your inquiry on the page for a quotation.`;
    await navigator.clipboard.writeText(copy);
    setMessage(channel === "wechat" ? "微信分享文案已复制" : "WhatsApp 分享文案已复制");
  };
  return (
    <>
      <div className="crumbs">
        <Link to="/pages">
          <ArrowLeft /> 销售页面
        </Link>
        <ChevronRight /> {page.name}
      </div>
      <PageHeader
        eyebrow="公开产品目录"
        title={page.name}
        description={publicUrl || "此专属页有多个客户链接，请先在下方选择具体客户链接。"}
        actions={
          <>
            <Button
              variant="secondary"
              disabled={!publicUrl}
              onClick={() =>
                void navigator.clipboard.writeText(publicUrl).then(() => setMessage("链接已复制"))
              }
            >
              <Copy /> 复制链接
            </Button>
            <Button
              disabled={!publicUrl}
              onClick={() => window.open(publicUrl, "_blank", "noopener,noreferrer")}
            >
              <ExternalLink /> 打开页面
            </Button>
          </>
        }
      />
      {message && (
        <p className="insight" role="status">
          {message}
        </p>
      )}
      <div className="published-meta">
        <Badge>{uiPage(page).status}</Badge>
        <span>最近更新：{uiPage(page).updated}</span>
        <span>
          语言：{page.language} · 币种：{page.currency}
        </span>
        <span>首次回复：{formatResponseHours(pageResponseHours)}</span>
        {canManage && (
          <>
            <Button
              variant="ghost"
              onClick={() =>
                setPendingAction(
                  page.status === "PUBLISHED"
                    ? "pause"
                    : page.status === "PAUSED"
                      ? "resume"
                      : "publish",
                )
              }
            >
              <PencilLine />{" "}
              {page.status === "PUBLISHED"
                ? "暂停页面"
                : page.status === "PAUSED"
                  ? "恢复页面"
                  : "发布页面"}
            </Button>
            {page.status !== "ARCHIVED" && (
              <Button variant="ghost" onClick={() => setPendingAction("archive")}>
                归档
              </Button>
            )}
          </>
        )}
        <Button variant="ghost" disabled={!publicUrl} onClick={() => setQrOpen(true)}>
          <QrCode /> 二维码
        </Button>
      </div>
      {page.share_links.length > 0 && (
        <section className="panel share-link-attribution">
          <PanelHead
            title="客户链接与来源"
            action={
              canManage ? (
                <Button variant="secondary" onClick={openNewLink}>
                  <Plus />
                  新建链接
                </Button>
              ) : undefined
            }
          />
          {page.share_links.map((link) => (
            <div key={link.id}>
              <span>
                <strong>{link.recipient_name || link.label || "未命名客户"}</strong>
                <small>{link.campaign ? `活动：${link.campaign}` : "未填写活动"}</small>
                <small>
                  {link.is_active === false ? "已停用" : "已启用"} ·{" "}
                  {link.expires_at
                    ? `到期 ${new Date(link.expires_at).toLocaleDateString("zh-CN")}`
                    : "长期有效"}
                </small>
              </span>
              <Badge>{shareSourceLabel(link.source)}</Badge>
              {page.share_links.length > 1 && (
                <Button
                  variant={selectedShareLinkId === link.id ? "secondary" : "ghost"}
                  aria-pressed={selectedShareLinkId === link.id}
                  onClick={() => setSelectedShareLinkId(link.id)}
                >
                  {selectedShareLinkId === link.id ? <Check /> : <Link2 />}
                  {selectedShareLinkId === link.id ? "已选作分享" : "选作分享"}
                </Button>
              )}
              <span>
                <small>负责人</small>
                <strong>{link.owner_email || "未指定"}</strong>
              </span>
              <Button
                variant="ghost"
                onClick={() =>
                  void navigator.clipboard
                    .writeText(`${SHOWROOM_BASE}/s/${link.token}`)
                    .then(() => setMessage("客户链接已复制"))
                }
              >
                <Copy />
                复制
              </Button>
              <Button
                variant="ghost"
                onClick={() => {
                  setSelectedShareLinkId(link.id);
                  setQrOpen(true);
                }}
              >
                <QrCode /> 二维码
              </Button>
              {canManage && (
                <Button variant="ghost" onClick={() => openLinkEditor(link)}>
                  <PencilLine /> 编辑
                </Button>
              )}
            </div>
          ))}
          <p className="muted">
            修改来源或负责人会影响该链接后续产生的询价，历史询价仍保留原记录。
          </p>
        </section>
      )}
      <div className="metric-grid four">
        <Metric label="页面访问" value={String(analytics?.sessions || 0)} />
        <Metric label="产品浏览" value={String(analytics?.totals.product_view || 0)} />
        <Metric label="加入采购清单" value={String(analytics?.totals.inquiry_cart_add || 0)} />
        <Metric label="询价" value={String(analytics?.totals.inquiry_submit || 0)} />
      </div>
      <div className="dashboard-grid">
        <section className="panel wide analytics-panel">
          <PanelHead title="全部访问与询价趋势" />
          <div className="chart">
            {timeline.length ? (
              <>
                <span>最大值 {chartMax}</span>
                <svg viewBox="0 0 700 180" preserveAspectRatio="none">
                  <polyline points={chartPoints("page_views")} />
                  <polyline className="line-two" points={chartPoints("inquiries")} />
                </svg>
                <footer>
                  <span>{new Date(timeline[0].date).toLocaleDateString("zh-CN")}</span>
                  <span>访问</span>
                  <span>询价</span>
                  <span>
                    {new Date(timeline[timeline.length - 1].date).toLocaleDateString("zh-CN")}
                  </span>
                </footer>
              </>
            ) : (
              <EmptyState
                title="暂无访问趋势"
                description="页面产生真实访问事件后，这里会按日期展示趋势。"
              />
            )}
          </div>
        </section>
        <section className="panel">
          <PanelHead title="运营操作" />
          <div className="action-list">
            <button disabled={!publicUrl} onClick={() => setQrOpen(true)}>
              <QrCode />
              <span>
                <strong>分享二维码</strong>
                <small>用于展会或产品包装</small>
              </span>
              <ChevronRight />
            </button>
            <button disabled={!publicUrl} onClick={() => void copyShareText("wechat")}>
              <MessageCircle />
              <span>
                <strong>复制微信分享文案</strong>
                <small>包含图册名称、链接和询价提示</small>
              </span>
              <ChevronRight />
            </button>
            <button disabled={!publicUrl} onClick={() => void copyShareText("whatsapp")}>
              <Send />
              <span>
                <strong>复制 WhatsApp 文案</strong>
                <small>英文文案，可直接粘贴发送</small>
              </span>
              <ChevronRight />
            </button>
            {canManage && (
              <button onClick={openNewLink}>
                <Link2 />
                <span>
                  <strong>创建客户专属链接</strong>
                  <small>单独追踪重点客户</small>
                </span>
                <ChevronRight />
              </button>
            )}
            <button
              onClick={() => {
                const blob = new Blob([JSON.stringify(analytics, null, 2)], {
                  type: "application/json",
                });
                const url = URL.createObjectURL(blob);
                const anchor = document.createElement("a");
                anchor.href = url;
                anchor.download = `${page.public_slug || page.id}-analytics.json`;
                anchor.click();
                URL.revokeObjectURL(url);
              }}
            >
              <Download />
              <span>
                <strong>导出分析数据（JSON）</strong>
                <small>访问、产品和询价数据</small>
              </span>
              <ChevronRight />
            </button>
          </div>
        </section>
        <section className="panel wide">
          <PanelHead title="热门产品" />
          <Table>
            <thead>
              <tr>
                <th>产品</th>
                <th>浏览</th>
                <th>加入清单</th>
                <th>询价</th>
                <th>转化率</th>
              </tr>
            </thead>
            <tbody>
              {products.slice(0, 4).map((p, i) => (
                <tr key={p.id}>
                  <td>
                    <div className="product-cell">
                      <ProductThumb tone={p.tone} asset={p.asset} />
                      <strong>{p.name}</strong>
                    </div>
                  </td>
                  <td>
                    {analytics?.top_products.find((item) => item.product_id === p.id)?.views || 0}
                  </td>
                  <td>
                    {analytics?.top_products.find((item) => item.product_id === p.id)?.cart_adds ||
                      0}
                  </td>
                  <td>按页面汇总</td>
                  <td>
                    {(() => {
                      const item = analytics?.top_products.find(
                        (entry) => entry.product_id === p.id,
                      );
                      return item?.views
                        ? `${((item.cart_adds / item.views) * 100).toFixed(1)}%`
                        : "0.0%";
                    })()}
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        </section>
      </div>
      {qrOpen && publicUrl && (
        <Modal
          title={
            selectedShareLink
              ? `${selectedShareLink.recipient_name || selectedShareLink.label || "客户"}的专属二维码`
              : "页面二维码"
          }
          onClose={() => setQrOpen(false)}
        >
          <div className="real-qr">
            <QRCodeSVG value={publicUrl} size={200} level="M" />
          </div>
          <p className="muted">扫码将打开当前已发布页面：{publicUrl}</p>
          <Button
            variant="secondary"
            onClick={() =>
              void navigator.clipboard.writeText(publicUrl).then(() => setMessage("页面地址已复制"))
            }
          >
            <Copy /> 复制页面地址
          </Button>
        </Modal>
      )}
      {linkEditorOpen && (
        <Modal
          title={editingLinkId ? "编辑客户链接" : "创建可归因的客户链接"}
          onClose={() => setLinkEditorOpen(false)}
        >
          <div className="editor-form link-editor-form">
            <label className="wide">
              客户名称
              <input
                autoFocus
                value={linkDraft.recipient}
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, recipient: event.target.value }))
                }
                placeholder="例如 Hanul Engineering"
              />
            </label>
            <label>
              客户从哪里来
              <select
                value={linkDraft.source}
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, source: event.target.value }))
                }
              >
                <option value="DIRECT">直接联系</option>
                <option value="EMAIL">邮件</option>
                <option value="WHATSAPP">WhatsApp</option>
                <option value="WECHAT">微信</option>
                <option value="TRADE_SHOW">展会</option>
                <option value="PARTNER">合作伙伴</option>
                <option value="OTHER">其他</option>
              </select>
            </label>
            <label>
              活动名称
              <input
                value={linkDraft.campaign}
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, campaign: event.target.value }))
                }
                placeholder="例如 2026 秋季展会"
              />
            </label>
            <label className="wide">
              负责人
              <select
                value={linkDraft.ownerId}
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, ownerId: event.target.value }))
                }
              >
                <option value="">暂不指定</option>
                {ctx.members
                  .filter((member) => member.is_active !== false)
                  .map((member) => (
                    <option value={String(member.user_id)} key={String(member.id)}>
                      {String(member.email)}
                    </option>
                  ))}
              </select>
              <small>这里只列出当前企业的有效成员。</small>
            </label>
            <label>
              到期日期
              <input
                type="date"
                value={linkDraft.expiresAt}
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, expiresAt: event.target.value }))
                }
              />
              <small>留空表示长期有效。</small>
            </label>
            <label>
              设置新密码
              <input
                type="password"
                value={linkDraft.newPassword}
                autoComplete="new-password"
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, newPassword: event.target.value }))
                }
                placeholder={editingLinkId ? "留空则不修改原密码" : "可选"}
              />
              <small>原密码永不回显；这里只能设置新密码。</small>
            </label>
            <label className="toggle-row wide">
              <span>
                <strong>允许访问</strong>
                <small>关闭后该客户链接立即失效，可稍后重新启用。</small>
              </span>
              <input
                type="checkbox"
                checked={linkDraft.isActive}
                onChange={(event) =>
                  setLinkDraft((current) => ({ ...current, isActive: event.target.checked }))
                }
              />
            </label>
          </div>
          <Button
            disabled={linkBusy || !linkDraft.recipient.trim()}
            onClick={() => void saveLink()}
          >
            {linkBusy ? <LoaderCircle className="spin" /> : editingLinkId ? <Save /> : <Link2 />}
            {editingLinkId ? "保存修改" : "创建并复制链接"}
          </Button>
        </Modal>
      )}
      {pendingAction && (
        <Modal
          title={
            pendingAction === "publish" || pendingAction === "resume"
              ? "发布这个页面？"
              : pendingAction === "pause"
                ? "暂停这个页面？"
                : "归档这个页面？"
          }
          onClose={() => setPendingAction("")}
        >
          <div className="confirm-dialog-content">
            <p>
              页面“{page.name}”包含 {page.product_count} 个产品。
              {page.type === "PUBLIC_CATALOG"
                ? "任何获得公开地址的人都能访问。"
                : `仅获得对应客户专属链接的人能访问；当前共有 ${page.share_links.length} 条独立链接，各自有单独的启停与到期设置。`}
              {pendingAction === "pause"
                ? "暂停后访客将立即无法打开页面。"
                : pendingAction === "archive"
                  ? "归档后页面不再公开，且不能直接恢复。"
                  : "发布后访客会立即看到页面中的公开产品信息。"}
            </p>
            {(pendingAction === "publish" || pendingAction === "resume") &&
              pageBlockers.length > 0 && (
                <div className="blocking">
                  <AlertTriangle />
                  <span>
                    <strong>服务端返回 {pageBlockers.length} 个阻断项</strong>
                    <small>{pageBlockers.join("；")}</small>
                  </span>
                </div>
              )}
            <div>
              <Button variant="secondary" onClick={() => setPendingAction("")}>
                取消
              </Button>
              <Button
                variant={pendingAction === "archive" ? "danger" : "primary"}
                disabled={
                  (pendingAction === "publish" || pendingAction === "resume") &&
                  pageBlockers.length > 0
                }
                onClick={() => void action(pendingAction)}
              >
                确认
                {pendingAction === "pause" ? "暂停" : pendingAction === "archive" ? "归档" : "发布"}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}

export function InquiriesPage() {
  const ctx = useShowra();
  const inquiryRouteParams = new URLSearchParams(window.location.search);
  const [inquiryFrom, setInquiryFrom] = useState(
    inquiryRouteParams.get("from") || inquiryRouteParams.get("closed_from") || "",
  );
  const [inquiryTo, setInquiryTo] = useState(
    inquiryRouteParams.get("to") || inquiryRouteParams.get("closed_to") || "",
  );
  const [closedRange, setClosedRange] = useState(
    Boolean(
      inquiryRouteParams.get("closed_from") ||
      inquiryRouteParams.get("closed_to") ||
      inquiryRouteParams.get("status") === "closed" ||
      inquiryRouteParams.get("closed_range") === "1",
    ),
  );
  const accessibleInquiries =
    ctx.organization?.role === "SALES"
      ? ctx.inquiries.filter(
          (inquiry) => !inquiry.assigned_to_email || inquiry.assigned_to_email === ctx.me?.email,
        )
      : ctx.inquiries;
  const [statusFilter, setStatusFilter] = useState(
    inquiryRouteParams.get("status") === "closed"
      ? "CLOSED"
      : inquiryRouteParams.get("status") || "",
  );
  const [query, setQuery] = useState("");
  const [countryFilter, setCountryFilter] = useState("");
  const [assigneeFilter, setAssigneeFilter] = useState(() => {
    const value = inquiryRouteParams.get("assignee") || "";
    return value === "unassigned" ? "__unassigned" : value;
  });
  const [attentionFilter, setAttentionFilter] = useState("");
  const [linkSourceFilter, setLinkSourceFilter] = useState(
    inquiryRouteParams.get("link_source") || "",
  );
  const [linkOwnerFilter, setLinkOwnerFilter] = useState(
    inquiryRouteParams.get("link_owner") || "",
  );
  const [campaignFilter, setCampaignFilter] = useState(inquiryRouteParams.get("campaign") || "");
  const [pageIdFilter, setPageIdFilter] = useState(inquiryRouteParams.get("page_id") || "");
  const attributionDrilldown = [
    "link_source",
    "link_owner",
    "campaign",
    "page_id",
    "closed_range",
    "attribution",
  ].some((key) => inquiryRouteParams.has(key));
  const [retrying, setRetrying] = useState(false);
  const statusTabs = [
    ["全部", ""],
    ["新询价", "SUBMITTED"],
    ["待跟进", "ACKNOWLEDGED"],
    ["报价中", "QUOTING"],
    ["洽谈中", "NEGOTIATING"],
    ["已成交", "WON"],
    ["已流失", "LOST"],
    ["垃圾信息", "SPAM"],
    ["已结案", "CLOSED"],
  ] as const;
  const countries = Array.from(
    new Set(accessibleInquiries.map((inquiry) => inquiry.contact.country).filter(Boolean)),
  ).sort();
  const normalizedQuery = query.trim().toLowerCase();
  const filteredInquiries = accessibleInquiries.filter((inquiry) => {
    const attentionFlags = inquiryAttentionFlags(inquiry);
    const queryMatches =
      !normalizedQuery ||
      [inquiry.number, inquiry.contact.name, inquiry.contact.company, inquiry.contact.email]
        .join(" ")
        .toLowerCase()
        .includes(normalizedQuery);
    const assigneeMatches =
      !assigneeFilter ||
      (assigneeFilter === "__unassigned"
        ? !inquiry.assigned_to_email
        : inquiry.assigned_to_email === assigneeFilter);
    const link = ctx.pages
      .flatMap((page) => page.share_links)
      .find((item) => item.id === inquiry.share_link);
    return (
      queryMatches &&
      (!statusFilter ||
        (statusFilter === "CLOSED"
          ? ["WON", "LOST"].includes(inquiry.status)
          : inquiry.status === statusFilter)) &&
      (!countryFilter || inquiry.contact.country === countryFilter) &&
      assigneeMatches &&
      (!attributionDrilldown || Boolean(inquiry.share_link)) &&
      (!pageIdFilter ||
        (pageIdFilter === "unassigned" ? !inquiry.page : inquiry.page === pageIdFilter)) &&
      (!linkSourceFilter || (link?.source || "DIRECT") === linkSourceFilter) &&
      (!linkOwnerFilter || String(link?.owner_id || "unassigned") === linkOwnerFilter) &&
      (!campaignFilter ||
        (campaignFilter === "__unassigned"
          ? !link?.campaign
          : link?.campaign === campaignFilter)) &&
      dateWithin(
        closedRange ? inquiry.closed_at || undefined : inquiry.created_at,
        inquiryFrom,
        inquiryTo,
      ) &&
      (!attentionFilter || attentionFlags.includes(attentionFilter as InquiryAttentionKind))
    );
  });
  const rows = filteredInquiries.map(uiInquiry);
  const inquiriesUnavailable = Boolean(ctx.inquiriesError && !accessibleInquiries.length);
  const hasFilters = Boolean(
    query ||
    statusFilter ||
    countryFilter ||
    assigneeFilter ||
    attentionFilter ||
    inquiryFrom ||
    inquiryTo ||
    linkSourceFilter ||
    linkOwnerFilter ||
    campaignFilter ||
    pageIdFilter,
  );
  const clearFilters = () => {
    setQuery("");
    setStatusFilter("");
    setCountryFilter("");
    setAssigneeFilter("");
    setAttentionFilter("");
    setInquiryFrom("");
    setInquiryTo("");
    setClosedRange(false);
    setLinkSourceFilter("");
    setLinkOwnerFilter("");
    setCampaignFilter("");
    setPageIdFilter("");
  };
  const retryInquiries = async () => {
    setRetrying(true);
    try {
      await ctx.refresh();
    } finally {
      setRetrying(false);
    }
  };
  return (
    <>
      <PageHeader
        eyebrow="询价与线索"
        title="买家意向"
        description="从浏览信号到主动询价，在同一个上下文中持续跟进。"
        actions={
          <Button
            variant="secondary"
            disabled={inquiriesUnavailable}
            onClick={() => {
              const csv = [
                "编号,买家,企业,国家,需求,意向,状态",
                ...accessibleInquiries
                  .map(uiInquiry)
                  .map((q) =>
                    [
                      q.number,
                      q.buyer,
                      q.company,
                      countryName(q.country),
                      q.items,
                      q.score,
                      q.status,
                    ]
                      .map((value) => `"${String(value).replaceAll('"', '""')}"`)
                      .join(","),
                  ),
              ].join("\n");
              const blob = new Blob([`\ufeff${csv}`], {
                type: "text/csv;charset=utf-8",
              });
              const url = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = url;
              a.download = "showra-inquiries.csv";
              a.click();
              URL.revokeObjectURL(url);
            }}
          >
            <Download /> 导出
          </Button>
        }
      />
      {ctx.inquiriesError && (
        <div className="inquiries-error-banner" role="alert">
          <AlertTriangle />
          <span>
            <strong>
              询价加载失败
              {accessibleInquiries.length ? "，当前显示上次数据" : "，目前无法显示询价"}
            </strong>
            <small>{ctx.inquiriesError}</small>
          </span>
          <Button variant="secondary" disabled={retrying} onClick={() => void retryInquiries()}>
            <RefreshCw className={retrying ? "spin" : ""} />
            {retrying ? "正在重试" : "重新加载"}
          </Button>
        </div>
      )}
      <div className="tabs inquiry-status-tabs" aria-label="询价状态">
        {statusTabs.map(([label, value]) => (
          <button
            key={value || "all"}
            className={statusFilter === value ? "active" : ""}
            onClick={() => setStatusFilter(value)}
            aria-pressed={statusFilter === value}
          >
            {label}
            {value === "" && <b>{inquiriesUnavailable ? "—" : accessibleInquiries.length}</b>}
          </button>
        ))}
      </div>
      {!inquiriesUnavailable && (
        <section className="panel table-panel">
          <div className="filterbar inquiry-filterbar">
            <div className="searchbox">
              <Search />
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索买家、公司或询价编号"
                aria-label="搜索询价"
              />
            </div>
            <select
              value={attentionFilter}
              onChange={(event) => setAttentionFilter(event.target.value)}
              aria-label="待办情况"
            >
              <option value="">全部待办情况</option>
              <option value="overdue">已逾期</option>
              <option value="unassigned">未认领</option>
              <option value="due_today">今天要联系</option>
            </select>
            <select
              value={countryFilter}
              onChange={(event) => setCountryFilter(event.target.value)}
              aria-label="国家或地区"
            >
              <option value="">全部国家/地区</option>
              {countries.map((country) => (
                <option key={country} value={country}>
                  {countryName(country)}
                </option>
              ))}
            </select>
            <select
              value={assigneeFilter}
              onChange={(event) => setAssigneeFilter(event.target.value)}
              aria-label="负责人"
            >
              <option value="">全部负责人</option>
              <option value="__unassigned">未认领</option>
              {ctx.members
                .filter((member) => member.is_active !== false && member.email)
                .map((member) => (
                  <option key={String(member.id)} value={String(member.email)}>
                    {String(member.email)}
                  </option>
                ))}
            </select>
            <span className="filter-count">
              {hasFilters
                ? `${rows.length} / ${accessibleInquiries.length} 条`
                : `共 ${rows.length} 条`}
            </span>
          </div>
          {hasFilters && (
            <div className="active-filter-row">
              <Filter />
              <span>正在显示筛选结果</span>
              <button onClick={clearFilters}>清除全部</button>
            </div>
          )}
          <Table key={`${statusFilter}:${countryFilter}:${assigneeFilter}:${attentionFilter}`}>
            <thead>
              <tr>
                <th>买家与企业</th>
                <th>采购需求</th>
                <th>意向分</th>
                <th>状态</th>
                <th>负责人</th>
                <th>更新时间</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((q) => (
                <tr key={q.id} onClick={() => navigate(`/inquiries/${q.id}`)}>
                  <td>
                    <strong>{q.buyer}</strong>
                    <small>
                      {q.company || "企业名称待补充"} · {countryName(q.country)}
                    </small>
                  </td>
                  <td>
                    <strong>{q.items || "采购内容待确认"}</strong>
                    <small>{q.number}</small>
                  </td>
                  <td>
                    <span className={`intent ${q.score > 85 ? "high" : ""}`}>{q.score}</span>
                  </td>
                  <td>
                    <div className="inquiry-row-status">
                      <Badge>{q.status}</Badge>
                      {inquiryAttentionFlags(q.source).map((kind) => (
                        <span className={`attention-chip ${kind.replace("_", "-")}`} key={kind}>
                          {attentionLabel(kind)}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td>
                    {q.source.assigned_to_email ? (
                      <>
                        <span className="avatar tiny">{q.assignee.slice(0, 2).toUpperCase()}</span>{" "}
                        {q.assignee}
                      </>
                    ) : (
                      <strong className="unassigned-owner">等待认领</strong>
                    )}
                  </td>
                  <td>{q.time}</td>
                  <td>
                    <ChevronRight />
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
          {!rows.length && !ctx.inquiriesError && (
            <div className="inquiry-list-empty">
              <Search />
              <strong>没有符合条件的询价</strong>
              <span>可以清除筛选条件后再查看。</span>
              <Button variant="secondary" onClick={clearFilters}>
                清除筛选
              </Button>
            </div>
          )}
        </section>
      )}
    </>
  );
}

export function InquiryDetail() {
  const ctx = useShowra();
  const salesRestricted = ctx.organization?.role === "SALES";
  const matchedInquiry = ctx.inquiries.find((item) => item.id === currentPathId());
  const inquiry =
    salesRestricted &&
    matchedInquiry?.assigned_to_email &&
    matchedInquiry.assigned_to_email !== ctx.me?.email
      ? undefined
      : matchedInquiry;
  const [status, setStatus] = useState("");
  const [assignedTo, setAssignedTo] = useState("");
  const [nextFollowUp, setNextFollowUp] = useState("");
  const [lostReason, setLostReason] = useState("");
  const [activityChannel, setActivityChannel] = useState("EMAIL");
  const [activityResult, setActivityResult] = useState("");
  const [activityNote, setActivityNote] = useState("");
  const [contactedAt, setContactedAt] = useState(() =>
    toLocalDateTimeInput(new Date().toISOString()),
  );
  const [activityNextFollowUp, setActivityNextFollowUp] = useState("");
  const [note, setNote] = useState("");
  const [message, setMessage] = useState("");
  const [formError, setFormError] = useState("");
  const [statusFollowUpError, setStatusFollowUpError] = useState("");
  const [activityFormError, setActivityFormError] = useState("");
  const [detailRetrying, setDetailRetrying] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (inquiry) {
      setStatus(inquiry.status);
      const member = ctx.members.find(
        (item) => String(item.email || "") === inquiry.assigned_to_email,
      );
      setAssignedTo(String(member?.user_id || ""));
      setNextFollowUp(toLocalDateTimeInput(inquiry.next_follow_up_at));
      setLostReason(inquiry.lost_reason || "");
    }
  }, [inquiry?.id, inquiry?.status, inquiry?.assigned_to_email]);
  const retryInquiryDetail = async () => {
    setDetailRetrying(true);
    try {
      await ctx.refresh();
    } finally {
      setDetailRetrying(false);
    }
  };
  if (!inquiry && ctx.inquiriesError)
    return (
      <section className="panel inquiry-detail-load-error" role="alert">
        <AlertTriangle />
        <h2>询价加载失败</h2>
        <p>当前无法确认这条询价的最新内容，请重新加载后再处理。</p>
        <small>{ctx.inquiriesError}</small>
        <Button
          variant="secondary"
          disabled={detailRetrying}
          onClick={() => void retryInquiryDetail()}
        >
          <RefreshCw className={detailRetrying ? "spin" : ""} />
          {detailRetrying ? "正在重试" : "重新加载询价"}
        </Button>
      </section>
    );
  if (!inquiry)
    return (
      <EmptyState
        title="未找到询价"
        description="询价可能已删除，或你没有访问权限。"
        action={<Button onClick={() => navigate("/inquiries")}>返回询价列表</Button>}
      />
    );
  const display = uiInquiry(inquiry);
  const sourcePage = ctx.pages.find((page) => page.id === inquiry.page);
  const sourceResponseHours = Number(
    sourcePage?.response_hours || sourcePage?.configuration.response_hours || 24,
  );
  const canAct =
    !salesRestricted || !inquiry.assigned_to_email || inquiry.assigned_to_email === ctx.me?.email;
  const initials = (inquiry.contact.name || "?")
    .split(/\s+/)
    .map((x) => x[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
  const timelineItems = [
    ...(inquiry.activities || []).map((activity) => ({
      id: `activity-${activity.id}`,
      title: `${
        { EMAIL: "邮件", PHONE: "电话", WHATSAPP: "WhatsApp", OTHER: "其他方式" }[
          activity.channel
        ] || "联系客户"
      }：${activity.result || "已联系"}`,
      detail: [
        activity.note,
        activity.next_follow_up_at
          ? `下次联系：${formatInquiryDate(activity.next_follow_up_at)}`
          : "",
        activity.actor_email,
      ]
        .filter(Boolean)
        .join(" · "),
      at: activity.contacted_at,
      tone: "contact" as const,
    })),
    ...inquiry.notes.map((item) => ({
      id: `note-${item.id}`,
      title: item.body,
      detail: `${item.author_email} · 内部备注`,
      at: item.created_at,
      tone: "note" as const,
    })),
  ].sort((left, right) => new Date(right.at).getTime() - new Date(left.at).getTime());
  const saveStatus = async (target = status, ownerId = assignedTo) => {
    setStatusFollowUpError("");
    if (scheduledFollowUpStatuses.has(target) && !nextFollowUp) {
      setStatusFollowUpError("请安排下次联系时间，不安排下次联系容易漏掉客户。");
      return;
    }
    if (target === "LOST" && !lostReason.trim()) {
      setFormError("请填写流失原因，方便团队以后复盘。 ");
      return;
    }
    setBusy(true);
    setMessage("");
    setFormError("");
    try {
      await ctx.api(`/inquiries/${inquiry.id}/status`, {
        method: "POST",
        body: JSON.stringify({
          status: target,
          assigned_to_id: ownerId || null,
          next_follow_up_at: toApiDateTime(nextFollowUp),
          lost_reason: target === "LOST" ? lostReason.trim() : "",
        }),
      });
      await ctx.refresh();
      setMessage(
        ownerId === ctx.me?.id && !inquiry.assigned_to_email
          ? "这条询价已经由你负责"
          : "跟进安排已保存",
      );
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "状态保存失败");
    } finally {
      setBusy(false);
    }
  };
  const claimInquiry = async () => {
    if (!ctx.me?.id) {
      setFormError("暂时无法确认当前账号，请刷新页面后重试。");
      return;
    }
    setAssignedTo(ctx.me.id);
    await saveStatus(inquiry.status, ctx.me.id);
  };
  const saveActivity = async () => {
    setActivityFormError("");
    if (!activityResult) {
      setFormError("请选择本次联系结果。");
      return;
    }
    if (!contactedAt) {
      setFormError("请填写实际联系时间。");
      return;
    }
    if (!activityNextFollowUp) {
      setActivityFormError("请安排下一次联系时间，避免这条询价被漏掉。");
      return;
    }
    setBusy(true);
    setMessage("");
    setFormError("");
    try {
      await ctx.api(`/inquiries/${inquiry.id}/activities`, {
        method: "POST",
        idempotencyKey: idempotencyKey("inquiry-activity"),
        body: JSON.stringify({
          channel: activityChannel,
          result: activityResult,
          note: activityNote.trim(),
          contacted_at: toApiDateTime(contactedAt),
          next_follow_up_at: toApiDateTime(activityNextFollowUp),
        }),
      });
      setActivityResult("");
      setActivityNote("");
      setActivityNextFollowUp("");
      setActivityFormError("");
      setContactedAt(toLocalDateTimeInput(new Date().toISOString()));
      await ctx.refresh();
      setMessage("联系结果已记录，团队都能看到");
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "联系结果保存失败，请重试。");
    } finally {
      setBusy(false);
    }
  };
  const saveNote = async () => {
    if (!note.trim()) return;
    setBusy(true);
    try {
      await ctx.api(`/inquiries/${inquiry.id}/notes`, {
        method: "POST",
        idempotencyKey: idempotencyKey("note"),
        body: JSON.stringify({ body: note }),
      });
      setNote("");
      await ctx.refresh();
      setMessage("内部备注已保存");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "备注保存失败");
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <div className="crumbs">
        <Link to="/inquiries">
          <ArrowLeft /> 询价与线索
        </Link>
        <ChevronRight /> {inquiry.number}
      </div>
      <PageHeader
        eyebrow={inquiry.number}
        title={`${inquiry.contact.company || inquiry.contact.name} 的采购询价`}
        description={`提交于 ${new Date(inquiry.created_at).toLocaleString("zh-CN")} · ${inquiry.items.length} 个产品`}
        actions={
          <>
            <Button
              variant="secondary"
              disabled={!inquiry.contact.email || !canAct}
              onClick={() =>
                (window.location.href = `mailto:${inquiry.contact.email}?subject=${encodeURIComponent(`回复 ${inquiry.number}`)}`)
              }
            >
              <Mail /> 写邮件
            </Button>
            {!inquiry.assigned_to_email ? (
              <Button disabled={busy || !canAct} onClick={() => void claimInquiry()}>
                <UserCheck /> 我来负责
              </Button>
            ) : inquiry.status === "SUBMITTED" ? (
              <Button disabled={busy || !canAct} onClick={() => void saveStatus("ACKNOWLEDGED")}>
                已开始跟进
              </Button>
            ) : null}
          </>
        }
      />
      {message && (
        <p className={message.includes("失败") ? "form-error" : "insight"} role="status">
          {message}
        </p>
      )}
      {formError && (
        <p className="form-error" role="alert">
          <AlertTriangle /> {formError}
        </p>
      )}
      <div className="inquiry-layout">
        <div>
          <section className="panel buyer-card">
            <div className="buyer-head">
              <span className="avatar xl">{initials}</span>
              <span>
                <h2>{inquiry.contact.name}</h2>
                <p>{inquiry.contact.company || "个人买家"}</p>
              </span>
              <span className="intent-ring">
                <b>{inquiry.intent_score}</b>
                <small>{inquiry.intent_score >= 80 ? "高意向" : "待评估"}</small>
              </span>
            </div>
            <dl>
              <dt>邮箱</dt>
              <dd>
                {inquiry.contact.email ? (
                  <a className="contact-link" href={`mailto:${inquiry.contact.email}`}>
                    <Mail /> {inquiry.contact.email}
                  </a>
                ) : (
                  "未提供"
                )}
              </dd>
              <dt>电话</dt>
              <dd>
                {inquiry.contact.phone ? (
                  <a className="contact-link" href={`tel:${inquiry.contact.phone}`}>
                    <Phone /> {inquiry.contact.phone}
                  </a>
                ) : (
                  "未提供"
                )}
              </dd>
              <dt>WhatsApp</dt>
              <dd>
                {inquiry.contact.phone ? (
                  <a
                    className="contact-link"
                    href={`https://wa.me/${inquiry.contact.phone.replace(/\D/g, "")}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <MessageCircle /> 打开 WhatsApp
                  </a>
                ) : (
                  "未提供"
                )}
              </dd>
              <dt>国家 / 地区</dt>
              <dd>{countryName(inquiry.contact.country)}</dd>
              <dt>负责人</dt>
              <dd>
                {inquiry.assigned_to_email ? (
                  <>
                    <span className="avatar tiny">
                      {inquiry.assigned_to_email.slice(0, 2).toUpperCase()}
                    </span>{" "}
                    {inquiry.assigned_to_email}
                  </>
                ) : (
                  <button
                    className="claim-inline"
                    onClick={() => void claimInquiry()}
                    disabled={busy || !canAct}
                  >
                    <UserCheck /> 认领这条询价
                  </button>
                )}
              </dd>
            </dl>
          </section>
          <section className="panel">
            <PanelHead title="采购清单" action={<Badge>{inquiry.items.length} 个产品</Badge>} />
            {inquiry.items.map((item, index) => (
              <div className="quote-product" key={item.id}>
                <ProductThumb
                  tone={tones[index % tones.length]}
                  asset={item.product.assets.find((asset) => asset.mime_type.startsWith("image/"))}
                />
                <span>
                  <strong>
                    {item.product.name.value || "未命名产品"} ·{" "}
                    {item.product.model_number.value || "型号待确认"}
                  </strong>
                  <small>
                    {Object.entries(item.variant_selection || {})
                      .map(([key, value]) => `${key}: ${String(value)}`)
                      .join(" · ") || "标准配置"}
                    {item.sample_requested ? " · 需要样品" : ""}
                  </small>
                </span>
                <b>{item.quantity} 件</b>
              </div>
            ))}
            <div className="requirement-grid">
              <span>
                <small>目标交期</small>
                <strong>
                  {inquiry.target_delivery
                    ? new Date(inquiry.target_delivery).toLocaleDateString("zh-CN")
                    : "待协商"}
                </strong>
              </span>
              <span>
                <small>目的地</small>
                <strong>{inquiry.destination || "待确认"}</strong>
              </span>
              <span>
                <small>样品需求</small>
                <strong>
                  {inquiry.items.some((item) => item.sample_requested) ? "需要样品" : "暂不需要"}
                </strong>
              </span>
              <span>
                <small>贸易条款</small>
                <strong>{inquiry.trade_terms || "待协商"}</strong>
              </span>
            </div>
            <blockquote className="buyer-note">
              {inquiry.requirements || "买家未填写补充要求。"}
            </blockquote>
          </section>
          <InquiryTransactionWorkspace inquiry={inquiry} canAct={canAct} />
          <section className="panel">
            <PanelHead title="客户联系时间线" />
            <div className="timeline">
              {timelineItems.map((item) => (
                <div key={item.id} className={item.tone}>
                  <i aria-hidden="true" />
                  <span>
                    <strong>{item.title}</strong>
                    {item.detail && <small>{item.detail}</small>}
                    <small>{new Date(item.at).toLocaleString("zh-CN")}</small>
                  </span>
                </div>
              ))}
              <div>
                <i aria-hidden="true" />
                <span>
                  <strong>买家提交询价</strong>
                  <small>
                    {new Date(inquiry.created_at).toLocaleString("zh-CN")} · {inquiry.items.length}{" "}
                    个产品
                  </small>
                </span>
              </div>
            </div>
          </section>
        </div>
        <aside>
          <section className="panel follow-up-panel">
            <PanelHead title="负责人和下一步" />
            <div className="follow-up-deadline">
              <Clock3 />
              <span>
                <strong>{inquiry.acknowledged_at ? "最近一次联系后的安排" : "首次回复要求"}</strong>
                <small>
                  {inquiry.acknowledged_at
                    ? inquiry.next_follow_up_at
                      ? `下次联系 ${formatInquiryDate(inquiry.next_follow_up_at)}`
                      : "还没有安排下次联系"
                    : `请在 ${formatInquiryDate(inquiry.first_response_due_at)} 前回复`}
                </small>
                {!inquiry.acknowledged_at && (
                  <small>页面承诺：{formatResponseHours(sourceResponseHours)}</small>
                )}
              </span>
            </div>
            <label>
              当前阶段
              <select
                disabled={!canAct}
                value={status}
                onChange={(event) => {
                  setStatus(event.target.value);
                  setStatusFollowUpError("");
                }}
              >
                {availableInquiryStatuses(inquiry.status).map((value) => (
                  <option value={value} key={value}>
                    {inquiryStatus[value] || "当前阶段"}
                  </option>
                ))}
              </select>
            </label>
            <label>
              负责人
              <select
                disabled={salesRestricted || !canAct}
                value={assignedTo}
                onChange={(event) => setAssignedTo(event.target.value)}
              >
                <option value="">未分配</option>
                {ctx.members
                  .filter((item) => item.is_active !== false)
                  .map((item) => (
                    <option key={String(item.id)} value={String(item.user_id)}>
                      {String(item.email || "未命名成员")}
                    </option>
                  ))}
              </select>
            </label>
            <label>
              下次联系时间{scheduledFollowUpStatuses.has(status) ? "（必填）" : ""}
              <input
                type="datetime-local"
                value={nextFollowUp}
                required={scheduledFollowUpStatuses.has(status)}
                aria-invalid={Boolean(statusFollowUpError)}
                onChange={(event) => {
                  setNextFollowUp(event.target.value);
                  if (event.target.value) setStatusFollowUpError("");
                }}
              />
              {statusFollowUpError && (
                <small className="field-error" role="alert">
                  {statusFollowUpError}
                </small>
              )}
            </label>
            {status === "LOST" && (
              <label>
                流失原因（必填）
                <textarea
                  value={lostReason}
                  onChange={(event) => setLostReason(event.target.value)}
                  placeholder="例如：价格超出预算、交期不合适、客户暂缓项目"
                />
              </label>
            )}
            <Button disabled={busy || !canAct} onClick={() => void saveStatus()}>
              保存负责人和下一步
            </Button>
          </section>
          <section className="panel contact-result-panel">
            <PanelHead title="记录本次联系" />
            <p className="panel-help">打完电话或发完消息后在这里记一笔，下一位同事不用再猜。</p>
            <label>
              联系方式
              <select
                value={activityChannel}
                onChange={(event) => setActivityChannel(event.target.value)}
              >
                <option value="EMAIL">邮件</option>
                <option value="PHONE">电话</option>
                <option value="WHATSAPP">WhatsApp</option>
                <option value="OTHER">其他方式</option>
              </select>
            </label>
            <label>
              联系结果（必填）
              <select
                value={activityResult}
                onChange={(event) => setActivityResult(event.target.value)}
              >
                <option value="">请选择结果</option>
                <option value="已联系，等待客户回复">已联系，等待客户回复</option>
                <option value="客户已回复，需要准备报价">客户已回复，需要准备报价</option>
                <option value="已发送报价">已发送报价</option>
                <option value="暂时没有联系上">暂时没有联系上</option>
                <option value="客户要求稍后再联系">客户要求稍后再联系</option>
              </select>
            </label>
            <label>
              实际联系时间
              <input
                type="datetime-local"
                value={contactedAt}
                onChange={(event) => setContactedAt(event.target.value)}
              />
            </label>
            <label>
              下次联系时间（必填）
              <input
                type="datetime-local"
                value={activityNextFollowUp}
                aria-invalid={Boolean(activityFormError)}
                onChange={(event) => {
                  setActivityNextFollowUp(event.target.value);
                  if (event.target.value) setActivityFormError("");
                }}
              />
              {activityFormError && (
                <small className="field-error" role="alert">
                  {activityFormError}
                </small>
              )}
            </label>
            <label>
              补充说明
              <textarea
                value={activityNote}
                onChange={(event) => setActivityNote(event.target.value)}
                placeholder="例如：客户关心 500 件的交期，需要明天下午回复"
              />
            </label>
            <Button
              disabled={busy || !canAct || !activityResult}
              onClick={() => void saveActivity()}
            >
              {busy ? "正在保存…" : "保存联系结果"}
            </Button>
          </section>
          <section className="panel intent-breakdown">
            <PanelHead title="意向构成" />
            {Object.entries(inquiry.signal_summary)
              .filter(([, value]) => typeof value === "number")
              .map(([key, value]) => (
                <ScoreBar
                  key={key}
                  label={
                    {
                      event_score: "行为事件得分",
                      product_breadth_bonus: "产品覆盖加分",
                      identity_bonus: "身份确认加分",
                    }[key] || key
                  }
                  value={Math.min(100, Number(value))}
                />
              ))}
            <p>
              <Sparkles /> 关键行为：
              {Array.isArray(inquiry.signal_summary.strongest_signals)
                ? inquiry.signal_summary.strongest_signals.join("、")
                : "仅记录了询价提交"}
            </p>
            <p>
              <Sparkles /> 评分为辅助判断，不代替销售确认。
            </p>
          </section>
          <section className="panel">
            <PanelHead title="内部备注" />
            <textarea
              disabled={!canAct}
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder="记录仅团队成员可见的跟进信息…"
            />
            <Button
              variant="secondary"
              disabled={busy || !canAct || !note.trim()}
              onClick={() => void saveNote()}
            >
              保存备注
            </Button>
          </section>
        </aside>
      </div>
    </>
  );
}

export function JobsPage() {
  const ctx = useShowra();
  const canRetry = canEditProducts(ctx.organization?.role);
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [taskFilter, setTaskFilter] = useState("");
  const normalizedQuery = query.trim().toLowerCase();
  const jobs = ctx.jobs
    .map(uiJob)
    .filter(
      (job) =>
        (!normalizedQuery ||
          `${job.id} ${job.product} ${job.task}`.toLowerCase().includes(normalizedQuery)) &&
        (!statusFilter || job.status === statusFilter) &&
        (!taskFilter || job.task === taskFilter),
    );
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState("");
  const retry = async (id: string) => {
    setBusy(id);
    setMessage("");
    try {
      await ctx.api(`/jobs/${id}/retry`, { method: "POST", body: "{}" });
      await ctx.refresh();
      setMessage("任务已重新进入队列");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "重试失败");
    } finally {
      setBusy("");
    }
  };
  return (
    <>
      <PageHeader
        eyebrow="任务中心"
        title="处理任务"
        description="查看与本企业产品相关的 AI 处理进度、失败原因和重试状态。"
        actions={
          <Button variant="secondary" onClick={() => void ctx.refresh()}>
            <RefreshCw /> 刷新状态
          </Button>
        }
      />
      {message && (
        <p className="insight" role="status">
          {message}
        </p>
      )}
      <div className="metric-grid four">
        <Metric
          label="处理中"
          value={String(ctx.jobs.filter((j) => j.status === "RUNNING").length)}
        />
        <Metric
          label="等待重试"
          value={String(
            ctx.jobs.filter((j) => ["QUEUED", "FAILED_RETRYABLE"].includes(j.status)).length,
          )}
        />
        <Metric
          label="需要处理"
          value={String(ctx.jobs.filter((j) => j.status === "FAILED_FINAL").length)}
        />
        <Metric
          label="已完成"
          value={String(ctx.jobs.filter((j) => j.status === "SUCCEEDED").length)}
        />
      </div>
      <section className="panel table-panel">
        <div className="filterbar">
          <div className="searchbox">
            <Search />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索任务或产品"
            />
          </div>
          <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
            <option value="">全部任务状态</option>
            {Array.from(new Set(ctx.jobs.map((job) => jobStatus[job.status] || job.status))).map(
              (value) => (
                <option key={value}>{value}</option>
              ),
            )}
          </select>
          <select value={taskFilter} onChange={(event) => setTaskFilter(event.target.value)}>
            <option value="">全部任务类型</option>
            {Array.from(new Set(ctx.jobs.map((job) => job.logical_task))).map((value) => (
              <option key={value}>{value}</option>
            ))}
          </select>
        </div>
        <Table>
          <thead>
            <tr>
              <th>任务 ID</th>
              <th>产品</th>
              <th>任务类型</th>
              <th>状态</th>
              <th>耗时</th>
              <th>创建时间</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((j) => (
              <tr key={j.id}>
                <td>
                  <strong>{j.id}</strong>
                </td>
                <td>{j.product}</td>
                <td>{j.task}</td>
                <td>
                  <Badge>{j.status}</Badge>
                </td>
                <td>{j.duration}</td>
                <td>{j.created}</td>
                <td>
                  {(j.status === "等待重试" || j.status === "需要处理") && canRetry ? (
                    <button
                      className="text-button"
                      disabled={busy === j.id}
                      onClick={() => void retry(j.id)}
                    >
                      重试
                    </button>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      </section>
    </>
  );
}

type ChannelConnection = {
  id: string;
  name: string;
  provider_key: string;
  status: "DRAFT" | "ACTIVE" | "PAUSED" | "ERROR";
  config: Record<string, unknown>;
  credentials_configured: boolean;
  last_health: { healthy?: boolean };
  tested_at: string | null;
  activated_at: string | null;
  paused_at: string | null;
  last_error_code: string;
  last_error_message: string;
  last_error_at: string | null;
};
type ChannelValidationError = {
  code: string;
  message: string;
  field: string;
  product_id: string | null;
  language: string;
  fix_url: string;
};
type ChannelRun = {
  id: string;
  operation: string;
  status: string;
  error_code: string;
  error_message: string;
  attempt_count: number;
  next_retry_at: string | null;
  created_at: string;
};
type ChannelPublication = {
  id: string;
  connection: string;
  page: string;
  language: string;
  external_id: string;
  status: string;
  error_code: string;
  error_message: string;
  version: number;
  published_at: string | null;
  channel_updated_at: string | null;
  last_callback_at: string | null;
  latest_run: ChannelRun | null;
  items: Array<{
    id: string;
    product: string;
    sku_list: string[];
    status: string;
    external_id: string;
    error_code: string;
    error_message: string;
  }>;
};
type ChannelCallback = {
  id: string;
  publication: string | null;
  event_id: string;
  event_type: string;
  status: string;
  error_code: string;
  error_message: string;
  occurred_at: string;
  processed_at: string | null;
};

export function ChannelsPage() {
  const ctx = useShowra();
  const canPublish = ["OWNER", "ADMIN"].includes(ctx.organization?.role || "");
  const canPrepare = canPublish || ctx.organization?.role === "EDITOR";
  const [connections, setConnections] = useState<ChannelConnection[]>([]);
  const [publications, setPublications] = useState<ChannelPublication[]>([]);
  const [callbacks, setCallbacks] = useState<ChannelCallback[]>([]);
  const [selectedConnectionId, setSelectedConnectionId] = useState("");
  const [pageId, setPageId] = useState("");
  const [language, setLanguage] = useState<"zh-CN" | "en">("en");
  const [validation, setValidation] = useState<{
    valid: boolean;
    product_count: number;
    errors: ChannelValidationError[];
  } | null>(null);
  const [draft, setDraft] = useState({
    name: "海外渠道演示连接",
    publicOrigin: "https://channel.example.test",
    token: "",
    callbackSecret: "",
  });
  const [busy, setBusy] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const selectedConnection = connections.find((item) => item.id === selectedConnectionId);
  const publicPages = ctx.pages.filter(
    (page) => page.type === "PUBLIC_CATALOG" && page.status === "PUBLISHED",
  );
  const selectedPublication = publications.find(
    (item) =>
      item.connection === selectedConnectionId &&
      item.page === pageId &&
      item.language === language,
  );
  const load = async () => {
    setLoading(true);
    setError("");
    const results = await Promise.allSettled([
      ctx.api<ChannelConnection[]>("/channel-connections"),
      ctx.api<ChannelPublication[]>("/channel-publications"),
    ]);
    if (results[0].status === "fulfilled") {
      const loadedConnections = results[0].value;
      setConnections(loadedConnections);
      setSelectedConnectionId((current) => current || loadedConnections[0]?.id || "");
    }
    if (results[1].status === "fulfilled") setPublications(results[1].value);
    if (results.some((item) => item.status === "rejected"))
      setError("渠道状态暂时无法完整刷新；页面保留最后成功数据，不代表实时状态。");
    setLoading(false);
  };
  const loadCallbacks = async (connectionId = selectedConnectionId) => {
    if (!connectionId) return;
    try {
      setCallbacks(
        await ctx.api<ChannelCallback[]>(`/channel-connections/${connectionId}/callbacks`),
      );
    } catch {
      setError("渠道回执暂时无法刷新；下方保留最后成功记录。");
    }
  };
  useEffect(() => {
    void load();
  }, [ctx.organization?.id]);
  useEffect(() => {
    if (selectedConnectionId) void loadCallbacks(selectedConnectionId);
  }, [selectedConnectionId]);
  useEffect(() => {
    if (!pageId && publicPages[0]) {
      setPageId(publicPages[0].id);
      setLanguage(publicPages[0].language === "zh-CN" ? "zh-CN" : "en");
    }
  }, [publicPages.map((page) => page.id).join("|")]);
  useEffect(() => {
    if (
      !publications.some((item) =>
        ["PENDING", "RUNNING", "RETRYING"].includes(item.latest_run?.status || ""),
      )
    )
      return;
    const timer = window.setInterval(() => {
      void load();
      void loadCallbacks();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [publications.map((item) => `${item.id}:${item.latest_run?.status}`).join("|")]);
  const createConnection = async () => {
    if (!draft.name.trim() || !draft.token || !draft.callbackSecret) {
      setError("请填写连接名称、访问凭据和回执密钥。保存后凭据不会回显。");
      return;
    }
    setBusy("create");
    setError("");
    try {
      const created = await ctx.api<ChannelConnection>("/channel-connections", {
        method: "POST",
        idempotencyKey: idempotencyKey("channel"),
        body: JSON.stringify({
          name: draft.name.trim(),
          provider_key: "mock_channel",
          config: {
            require_token: true,
            public_origin: draft.publicOrigin.trim(),
            mock_behavior: {},
          },
          credentials: { token: draft.token, callback_secret: draft.callbackSecret },
        }),
      });
      setDraft((current) => ({ ...current, token: "", callbackSecret: "" }));
      setSelectedConnectionId(created.id);
      await load();
      setMessage("渠道连接已保存；凭据已单向写入，下一步请测试连接。");
    } catch (createError) {
      setError(createError instanceof Error ? createError.message : "渠道连接创建失败");
    } finally {
      setBusy("");
    }
  };
  const connectionAction = async (action: "test" | "activate" | "pause") => {
    if (!selectedConnectionId) return;
    setBusy(action);
    setError("");
    try {
      await ctx.api(`/channel-connections/${selectedConnectionId}/${action}`, {
        method: "POST",
        body: "{}",
      });
      await load();
      setMessage(
        action === "test"
          ? "连接测试通过。"
          : action === "activate"
            ? "渠道连接已激活，可以校验并发布。"
            : "渠道连接已暂停，不会继续发布或更新。",
      );
    } catch (actionError) {
      await load();
      setError(actionError instanceof Error ? actionError.message : "渠道连接操作失败");
    } finally {
      setBusy("");
    }
  };
  const validate = async () => {
    if (!selectedConnectionId || !pageId) return;
    setBusy("validate");
    setError("");
    setValidation(null);
    const payload = { connection_id: selectedConnectionId, page_id: pageId, language };
    try {
      const result = await ctx.api<{
        valid: boolean;
        product_count: number;
        errors: ChannelValidationError[];
      }>("/channel-publications/validate", { method: "POST", body: JSON.stringify(payload) });
      setValidation(result);
      setMessage(`校验通过：${result.product_count} 个产品可以发布。`);
    } catch (validationError) {
      if (validationError instanceof ApiError) {
        const errors = Array.isArray(validationError.payload.errors)
          ? (validationError.payload.errors as ChannelValidationError[])
          : [];
        setValidation({ valid: false, product_count: 0, errors });
      }
      setError(validationError instanceof Error ? validationError.message : "渠道校验失败");
    } finally {
      setBusy("");
    }
  };
  const publish = async () => {
    if (!validation?.valid || !selectedConnectionId || !pageId) return;
    setBusy("publish");
    setError("");
    try {
      await ctx.api("/channel-publications/publish", {
        method: "POST",
        idempotencyKey: idempotencyKey("channel-publish"),
        body: JSON.stringify({ connection_id: selectedConnectionId, page_id: pageId, language }),
      });
      await load();
      setValidation(null);
      setMessage("发布任务已提交，运行状态会自动刷新。");
    } catch (publishError) {
      setError(publishError instanceof Error ? publishError.message : "渠道发布失败");
    } finally {
      setBusy("");
    }
  };
  const publicationAction = async (
    publication: ChannelPublication,
    action: "update" | "unpublish",
  ) => {
    setBusy(`${action}-${publication.id}`);
    setError("");
    try {
      await ctx.api(`/channel-publications/${action}`, {
        method: "POST",
        idempotencyKey: idempotencyKey(`channel-${action}`),
        body: JSON.stringify({ publication_id: publication.id }),
      });
      await load();
      setMessage(action === "update" ? "渠道更新任务已提交。" : "渠道撤回任务已提交。");
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : "渠道操作失败");
    } finally {
      setBusy("");
    }
  };
  const downloadFeed = async () => {
    if (!pageId) return;
    setBusy("feed");
    try {
      await downloadApiFile(
        `/channel-publications/feed.csv?page_id=${encodeURIComponent(pageId)}&language=${encodeURIComponent(language)}`,
        `showra-channel-${language}.csv`,
      );
      setMessage("Feed CSV 已下载；这是手工交付文件，不代表已自动连接渠道。");
    } catch (feedError) {
      setError(feedError instanceof Error ? feedError.message : "Feed CSV 下载失败");
    } finally {
      setBusy("");
    }
  };
  return (
    <>
      <PageHeader
        eyebrow="外部销售渠道"
        title="渠道中心"
        description="把已发布公开目录按指定语言校验后发送到外部渠道，并追踪每次运行和回执。"
      />
      {error && (
        <p className="integration-feedback error" role="alert">
          <AlertTriangle />
          {error}
        </p>
      )}
      {message && (
        <p className="integration-feedback success" role="status">
          <CheckCircle2 />
          {message}
        </p>
      )}
      <div className="channel-grid">
        <section className="panel channel-connection-panel">
          <div className="integration-panel-head">
            <div>
              <p className="eyebrow">第一步</p>
              <h2>连接渠道</h2>
            </div>
            <Badge tone={selectedConnection?.status === "ACTIVE" ? "success" : "warning"}>
              {selectedConnection
                ? channelConnectionStatusLabel(selectedConnection.status)
                : "未连接"}
            </Badge>
          </div>
          {connections.length > 0 && (
            <div className="automatic-connection-picker">
              {connections.map((item) => (
                <button
                  key={item.id}
                  className={item.id === selectedConnectionId ? "active" : ""}
                  onClick={() => setSelectedConnectionId(item.id)}
                >
                  <Send />
                  <span>
                    <strong>{item.name}</strong>
                    <small>
                      {channelConnectionStatusLabel(item.status)} ·{" "}
                      {item.credentials_configured ? "凭据已保存" : "缺少凭据"}
                    </small>
                  </span>
                </button>
              ))}
            </div>
          )}
          {!selectedConnection ? (
            <div className="wms-wizard-grid">
              <label>
                连接名称
                <input
                  value={draft.name}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, name: event.target.value }))
                  }
                />
              </label>
              <label>
                产品图片公开地址
                <input
                  value={draft.publicOrigin}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, publicOrigin: event.target.value }))
                  }
                />
                <small>渠道从这里读取已公开的产品图片；通常由实施人员提供。</small>
              </label>
              <label>
                渠道访问凭据
                <input
                  type="password"
                  autoComplete="new-password"
                  value={draft.token}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, token: event.target.value }))
                  }
                />
              </label>
              <label>
                渠道回执密钥
                <input
                  type="password"
                  autoComplete="new-password"
                  value={draft.callbackSecret}
                  onChange={(event) =>
                    setDraft((current) => ({ ...current, callbackSecret: event.target.value }))
                  }
                />
                <small>两项凭据保存后清空且永不回显。</small>
              </label>
              <Button
                disabled={!canPublish || busy === "create"}
                onClick={() => void createConnection()}
              >
                {busy === "create" ? <LoaderCircle className="spin" /> : <Plus />}保存连接
              </Button>
            </div>
          ) : (
            <div className="channel-connection-actions">
              <Button
                variant="secondary"
                disabled={!canPublish || Boolean(busy)}
                onClick={() => void connectionAction("test")}
              >
                <RefreshCw />
                测试连接
              </Button>
              {selectedConnection.status !== "ACTIVE" ? (
                <Button
                  disabled={!canPublish || Boolean(busy)}
                  onClick={() => void connectionAction("activate")}
                >
                  <PlayCircle />
                  测试并激活
                </Button>
              ) : (
                <Button
                  variant="danger"
                  disabled={!canPublish || Boolean(busy)}
                  onClick={() => void connectionAction("pause")}
                >
                  <PauseCircle />
                  暂停渠道
                </Button>
              )}
              <small>最近测试：{formatConnectionTime(selectedConnection.tested_at)}</small>
            </div>
          )}
        </section>
        <section className="panel channel-publish-panel">
          <div className="integration-panel-head">
            <div>
              <p className="eyebrow">第二步</p>
              <h2>选择目录与语言</h2>
            </div>
            <Globe2 />
          </div>
          <div className="channel-selection">
            <label>
              公开目录
              <select
                value={pageId}
                onChange={(event) => {
                  setPageId(event.target.value);
                  setValidation(null);
                }}
              >
                <option value="">请选择已发布公开目录</option>
                {publicPages.map((page) => (
                  <option value={page.id} key={page.id}>
                    {page.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              发布语言
              <select
                value={language}
                onChange={(event) => {
                  setLanguage(event.target.value as "zh-CN" | "en");
                  setValidation(null);
                }}
              >
                <option value="zh-CN">简体中文</option>
                <option value="en">English</option>
              </select>
            </label>
          </div>
          {!publicPages.length && (
            <p className="muted">还没有已发布的公开目录。客户专属页面不能发送到公共渠道。</p>
          )}
          <div className="channel-actions">
            <Button
              variant="secondary"
              disabled={!canPrepare || !pageId || !selectedConnectionId || busy === "validate"}
              onClick={() => void validate()}
            >
              {busy === "validate" ? <LoaderCircle className="spin" /> : <FileCheck2 />}逐产品校验
            </Button>
            <Button
              disabled={
                !canPublish ||
                !validation?.valid ||
                selectedConnection?.status !== "ACTIVE" ||
                busy === "publish" ||
                Boolean(selectedPublication)
              }
              onClick={() => void publish()}
            >
              <Send />
              发布到渠道
            </Button>
            <Button
              variant="secondary"
              disabled={!pageId || busy === "feed"}
              onClick={() => void downloadFeed()}
            >
              <FileDown />
              下载 Feed CSV（手工）
            </Button>
          </div>
          <p className="manual-feed-note">
            <Info />
            Feed CSV 只是手工交付备用方案，下载成功不等于已经连接或发布到渠道。
          </p>
          {validation && (
            <div className={`channel-validation ${validation.valid ? "valid" : "invalid"}`}>
              <strong>
                {validation.valid
                  ? `校验通过 · ${validation.product_count} 个产品`
                  : `有 ${validation.errors.length} 个问题需要修复`}
              </strong>
              {validation.errors.map((item, index) => (
                <div key={`${item.code}-${item.product_id}-${index}`}>
                  <span>
                    <b>
                      {item.product_id
                        ? ctx.products.find((product) => product.id === item.product_id)?.name
                            .value || "产品"
                        : "连接设置"}
                    </b>
                    <small>{item.message}</small>
                  </span>
                  {item.fix_url && (
                    <Button variant="secondary" onClick={() => navigate(item.fix_url)}>
                      去修复
                    </Button>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
      <section className="panel channel-publications">
        <PanelHead title="渠道发布记录" />
        {publications.length ? (
          publications.map((item) => {
            const page = ctx.pages.find((candidate) => candidate.id === item.page);
            return (
              <article key={item.id}>
                <span>
                  <strong>
                    {page?.name || "公开目录"} · {item.language === "en" ? "English" : "简体中文"}
                  </strong>
                  <small>渠道最近更新：{formatConnectionTime(item.channel_updated_at)}</small>
                </span>
                <Badge
                  tone={
                    item.status === "PUBLISHED"
                      ? "success"
                      : item.status === "FAILED"
                        ? "danger"
                        : "info"
                  }
                >
                  {channelPublicationStatusLabel(item.status)}
                </Badge>
                <span>
                  <strong>
                    {item.latest_run ? channelRunStatusLabel(item.latest_run.status) : "暂无运行"}
                  </strong>
                  <small>
                    {item.latest_run?.error_message ||
                      (item.latest_run ? "渠道正在处理这次操作" : "还没有运行记录")}
                  </small>
                  <details className="channel-technical-details">
                    <summary>查看技术详情</summary>
                    <dl>
                      <div>
                        <dt>外部编号</dt>
                        <dd>{item.external_id || "尚未返回"}</dd>
                      </div>
                      <div>
                        <dt>内部版本</dt>
                        <dd>{item.version}</dd>
                      </div>
                      <div>
                        <dt>语言代码</dt>
                        <dd>{item.language}</dd>
                      </div>
                      <div>
                        <dt>运行次数</dt>
                        <dd>{item.latest_run?.attempt_count || 0}</dd>
                      </div>
                      {item.error_code && (
                        <div>
                          <dt>错误码</dt>
                          <dd>{item.error_code}</dd>
                        </div>
                      )}
                    </dl>
                  </details>
                </span>
                <div>
                  <Button
                    variant="secondary"
                    disabled={
                      !canPublish ||
                      Boolean(busy) ||
                      !["PUBLISHED", "OUTDATED", "FAILED"].includes(item.status)
                    }
                    onClick={() => void publicationAction(item, "update")}
                  >
                    <RefreshCw />
                    更新
                  </Button>
                  <Button
                    variant="danger"
                    disabled={
                      !canPublish ||
                      Boolean(busy) ||
                      !item.external_id ||
                      item.status === "UNPUBLISHED"
                    }
                    onClick={() => void publicationAction(item, "unpublish")}
                  >
                    <Archive />
                    撤回
                  </Button>
                </div>
              </article>
            );
          })
        ) : (
          <EmptyState
            title="尚无渠道发布记录"
            description="先选择公开目录和语言，通过逐产品校验后再发布。"
          />
        )}
      </section>
      <section className="panel channel-callbacks">
        <PanelHead title="渠道回执" />
        {callbacks.length ? (
          callbacks.slice(0, 12).map((item) => (
            <div key={item.id}>
              <span>
                <strong>渠道状态通知</strong>
                <small>{formatConnectionTime(item.occurred_at)}</small>
              </span>
              <Badge
                tone={
                  item.status === "PROCESSED"
                    ? "success"
                    : item.status === "FAILED"
                      ? "danger"
                      : "info"
                }
              >
                {channelCallbackStatusLabel(item.status)}
              </Badge>
              <span>
                <small>{item.error_message || "渠道已确认收到并处理"}</small>
                <details className="channel-technical-details">
                  <summary>查看技术详情</summary>
                  <dl>
                    <div>
                      <dt>事件类型</dt>
                      <dd>{item.event_type || "—"}</dd>
                    </div>
                    <div>
                      <dt>事件编号</dt>
                      <dd>{item.event_id}</dd>
                    </div>
                    {item.error_code && (
                      <div>
                        <dt>错误码</dt>
                        <dd>{item.error_code}</dd>
                      </div>
                    )}
                  </dl>
                </details>
              </span>
            </div>
          ))
        ) : (
          <p className="muted">
            {loading ? "正在读取…" : error ? "— 回执暂时无法读取。" : "尚未收到渠道回执。"}
          </p>
        )}
      </section>
    </>
  );
}

type ExternalConnection = {
  id: string;
  name: string;
  provider_key: string;
  kind: "WMS" | "ERP" | "INVENTORY" | "CUSTOM";
  direction: "IMPORT_ONLY" | "EXPORT_ONLY" | "BIDIRECTIONAL";
  status: "DRAFT" | "ACTIVE" | "PAUSED" | "ERROR";
  mapping_count: number;
  snapshot_count: number;
  sync_run_count: number;
  last_sync_at: string | null;
  last_success_at: string | null;
  last_error_at: string | null;
  last_error_code: string;
  tested_at: string | null;
  activated_at: string | null;
  cursor: string;
  retry_count: number;
  next_retry_at: string | null;
  last_health: { healthy?: boolean; provider?: string; warehouses?: number };
  schedule_enabled: boolean;
  schedule_interval_minutes: number;
  next_scheduled_at: string | null;
  credentials_configured: boolean;
  capabilities: string[];
  config: Record<string, unknown>;
};

type IntegrationSyncRun = {
  id: string;
  type: "PRODUCT_IMPORT" | "PRODUCT_EXPORT" | "INVENTORY_IMPORT" | "PROVIDER_PULL" | "WEBHOOK";
  status: "RUNNING" | "SUCCEEDED" | "FAILED" | "RETRYING";
  source_filename: string;
  total_rows: number;
  processed_rows: number;
  result: Record<string, unknown>;
  error_summary: Record<string, unknown>;
  started_at: string;
  finished_at: string | null;
};

type IntegrationWarehouse = {
  warehouse_id: string;
  warehouse_name: string;
  locations: Array<{ location_id: string; location_name: string }>;
};
type IntegrationMappingError = {
  id: string;
  external_sku_id: string;
  error_code: string;
  message: string;
  occurrence_count: number;
  last_seen_at: string;
  resolved_at: string | null;
};
type IntegrationWebhookEvent = {
  id: string;
  event_id: string;
  event_type: string;
  status: string;
  error_code: string;
  occurred_at: string;
  received_at: string;
};
type InventorySnapshot = {
  id: string;
  source_updated_at: string;
  synced_at: string;
  external_sku_id: string;
  sku: string;
  warehouse_id: string;
  warehouse_name: string;
  location_id: string;
  location_name: string;
  on_hand_quantity: string;
  available_quantity: string;
  reserved_quantity: string;
  inventory_status: string;
};
type AutomaticInventoryProvider = "inventree" | "fixture_wms";
type AutomaticConnectionDraft = {
  providerKey: AutomaticInventoryProvider;
  name: string;
  baseUrl: string;
  sourceTimezone: string;
  token: string;
  webhookSecret: string;
};
type ProductVariantOption = { id: string; sku: string; productName: string };
type FixtureScenario =
  | "update"
  | "duplicate"
  | "out_of_order"
  | "bad_signature"
  | "rate_limited"
  | "timeout"
  | "stale"
  | "provider_down"
  | "recover";
type FixtureScenarioResult = {
  classification?: string;
  event_id?: string;
  simulated?: boolean;
  http_status?: number;
};
type InventoryAlertRule = {
  id: string;
  name: string;
  type: "LOW_STOCK" | "CONNECTION_FAILURE" | "STALE";
  connection: string | null;
  threshold: number;
  stale_after_minutes: number;
  enabled: boolean;
};
type InventoryAlert = {
  id: string;
  rule: string;
  rule_name: string;
  connection: string;
  sku: string | null;
  status: "OPEN" | "RESOLVED";
  opened_at: string;
  resolved_at: string | null;
  acknowledged_at: string | null;
  assigned_to: number | null;
  assigned_to_email: string | null;
  assigned_by: number | null;
  assigned_at: string | null;
  last_observed_at: string;
  details: Record<string, unknown>;
};

type ProductImportPreview = {
  total_rows: number;
  product_groups: number;
  new_products: number;
  updated_products: number;
  new_variants: number;
  updated_variants: number;
  mappings_to_create: number;
  ignored_columns: string[];
  conflict_policy: string;
};

type ProductImportError = {
  row: number;
  field: string;
  message: string;
  original_row: Record<string, unknown>;
};

type InventoryPolicy = {
  mode: "HIDDEN" | "STATUS_ONLY" | "EXACT_AVAILABLE";
  targeted_only: boolean;
  stale_after_minutes: number;
  hide_when_stale: boolean;
  allow_inquiry_when_unavailable: boolean;
};

const defaultInventoryPolicy: InventoryPolicy = {
  mode: "HIDDEN",
  targeted_only: false,
  stale_after_minutes: 60,
  hide_when_stale: true,
  allow_inquiry_when_unavailable: true,
};

export function IntegrationsPage() {
  const ctx = useShowra();
  const [dataMode, setDataMode] = useState<"automatic" | "csv">("automatic");
  const [connections, setConnections] = useState<ExternalConnection[]>([]);
  const [policy, setPolicy] = useState<InventoryPolicy>(defaultInventoryPolicy);
  const [connectionName, setConnectionName] = useState("仓库库存文件");
  const [connectionKind, setConnectionKind] = useState<ExternalConnection["kind"]>("WMS");
  const [selectedConnectionId, setSelectedConnectionId] = useState("");
  const [importKind, setImportKind] = useState<"products" | "inventory">("products");
  const [productFile, setProductFile] = useState<File | null>(null);
  const [productConflictPolicy, setProductConflictPolicy] = useState("FILL_MISSING");
  const [productPreview, setProductPreview] = useState<ProductImportPreview | null>(null);
  const [productErrors, setProductErrors] = useState<ProductImportError[]>([]);
  const [inventoryFile, setInventoryFile] = useState<File | null>(null);
  const [syncRuns, setSyncRuns] = useState<IntegrationSyncRun[]>([]);
  const [warehouses, setWarehouses] = useState<IntegrationWarehouse[]>([]);
  const [selectedWarehouseIds, setSelectedWarehouseIds] = useState<string[]>([]);
  const [mappingErrors, setMappingErrors] = useState<IntegrationMappingError[]>([]);
  const [webhookEvents, setWebhookEvents] = useState<IntegrationWebhookEvent[]>([]);
  const [inventorySnapshots, setInventorySnapshots] = useState<InventorySnapshot[]>([]);
  const [alertRules, setAlertRules] = useState<InventoryAlertRule[]>([]);
  const [alerts, setAlerts] = useState<InventoryAlert[]>([]);
  const [detailError, setDetailError] = useState("");
  const [connectionDraft, setConnectionDraft] = useState<AutomaticConnectionDraft>({
    providerKey: "inventree",
    name: "InvenTree 库存",
    baseUrl: "http://localhost:8123",
    sourceTimezone: "Asia/Shanghai",
    token: "",
    webhookSecret: "",
  });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const canManage = ["OWNER", "ADMIN"].includes(ctx.organization?.role || "");
  const variantCount = ctx.products.reduce((total, product) => total + product.variants.length, 0);
  const selectedConnection = connections.find((item) => item.id === selectedConnectionId);
  const automaticUsesManualSync = connectionDraft.providerKey === "inventree";
  const variantOptions: ProductVariantOption[] = ctx.products.flatMap((product) =>
    product.variants.map((variant) => ({
      id: String(variant.id),
      sku: String(variant.sku),
      productName: String(product.name.value || "未命名产品"),
    })),
  );

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const [loadedConnections, loadedPolicy] = await Promise.all([
        ctx.api<ExternalConnection[]>("/integrations"),
        ctx.api<InventoryPolicy>("/inventory-display-policy"),
      ]);
      setConnections(loadedConnections);
      setPolicy(loadedPolicy);
      setSelectedConnectionId((current) => current || loadedConnections[0]?.id || "");
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "系统连接加载失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [ctx.organization?.id]);

  useEffect(() => {
    if (!connections.length) return;
    const current = connections.find((item) => item.id === selectedConnectionId);
    const matchesMode =
      dataMode === "automatic" ? current?.provider_key !== "csv" : current?.provider_key === "csv";
    if (!matchesMode)
      setSelectedConnectionId(
        connections.find((item) =>
          dataMode === "automatic" ? item.provider_key !== "csv" : item.provider_key === "csv",
        )?.id || "",
      );
  }, [dataMode, connections.map((item) => `${item.id}:${item.provider_key}`).join("|")]);

  useEffect(() => {
    if (!selectedConnectionId) {
      setSyncRuns([]);
      return;
    }
    setSyncRuns([]);
    setWarehouses([]);
    setMappingErrors([]);
    setWebhookEvents([]);
    setAlerts([]);
    setInventorySnapshots([]);
    void loadConnectionDetails(selectedConnectionId);
  }, [selectedConnectionId]);

  const loadConnectionDetails = async (connectionId = selectedConnectionId) => {
    if (!connectionId) return;
    setDetailError("");
    const requests = await Promise.allSettled([
      ctx.api<IntegrationSyncRun[]>(`/integrations/${connectionId}/sync-runs`),
      ctx.api<{ warehouses: IntegrationWarehouse[] }>(`/integrations/${connectionId}/warehouses`),
      ctx.api<IntegrationMappingError[]>(`/integrations/${connectionId}/mapping-errors`),
      ctx.api<IntegrationWebhookEvent[]>(`/integrations/${connectionId}/webhook-events`),
      ctx.api<InventoryAlertRule[]>("/inventory-alert-rules"),
      ctx.api<InventoryAlert[]>(`/inventory-alerts?connection_id=${connectionId}`),
      ctx.api<InventorySnapshot[]>(`/integrations/${connectionId}/inventory-snapshots`),
    ]);
    if (requests[0].status === "fulfilled") setSyncRuns(requests[0].value);
    if (requests[1].status === "fulfilled") setWarehouses(requests[1].value.warehouses);
    if (requests[2].status === "fulfilled") setMappingErrors(requests[2].value);
    if (requests[3].status === "fulfilled") setWebhookEvents(requests[3].value);
    if (requests[4].status === "fulfilled") setAlertRules(requests[4].value);
    if (requests[5].status === "fulfilled") setAlerts(requests[5].value);
    if (requests[6].status === "fulfilled") setInventorySnapshots(requests[6].value);
    const failures = requests.filter((item) => item.status === "rejected").length;
    if (failures)
      setDetailError(
        `${failures} 项连接详情暂时无法刷新；下面保留的是最后成功数据，不代表实时状态。`,
      );
  };

  useEffect(() => {
    if (
      !selectedConnectionId ||
      !syncRuns.some((run) => ["RUNNING", "RETRYING"].includes(run.status))
    )
      return;
    const timer = window.setInterval(() => void loadConnectionDetails(selectedConnectionId), 3000);
    return () => window.clearInterval(timer);
  }, [selectedConnectionId, syncRuns.map((run) => `${run.id}:${run.status}`).join("|")]);

  const createAutomaticConnection = async () => {
    const isInvenTree = connectionDraft.providerKey === "inventree";
    if (!connectionDraft.name.trim() || !connectionDraft.token) {
      setError("请填写连接名称和访问令牌。凭据保存后不会回显。");
      return;
    }
    if (isInvenTree && !safeHttpUrl(connectionDraft.baseUrl)) {
      setError("InvenTree 地址需要是完整的 http:// 或 https:// 地址。");
      return;
    }
    if (isInvenTree && !connectionDraft.sourceTimezone.trim()) {
      setError("请选择 InvenTree 库存时间所在时区。");
      return;
    }
    if (!isInvenTree && !connectionDraft.webhookSecret) {
      setError("本地演示 WMS 还需要填写 Webhook 密钥。");
      return;
    }
    setBusy("connection-create");
    setError("");
    setMessage("");
    const firstVariant = ctx.products.flatMap((product) => product.variants)[0];
    const externalSku = "FIX-001";
    let createdConnection: ExternalConnection | null = null;
    try {
      createdConnection = await ctx.api<ExternalConnection>("/integrations", {
        method: "POST",
        idempotencyKey: idempotencyKey(isInvenTree ? "inventree" : "fixture-wms"),
        body: JSON.stringify({
          name: connectionDraft.name.trim(),
          provider_key: connectionDraft.providerKey,
          kind: "WMS",
          direction: "IMPORT_ONLY",
          status: "DRAFT",
          capabilities: isInvenTree
            ? ["health", "warehouses.locations", "inventory.pull.full"]
            : ["health", "warehouses.locations", "inventory.pull.incremental"],
          config: isInvenTree
            ? {
                base_url: connectionDraft.baseUrl.trim().replace(/\/$/, ""),
                source_timezone: connectionDraft.sourceTimezone,
                sku_field: "ipn",
                timeout_seconds: 10,
                page_size: 100,
                verify_ssl: true,
              }
            : { require_token: true },
          credentials: isInvenTree
            ? { token: connectionDraft.token }
            : {
                token: connectionDraft.token,
                webhook_secret: connectionDraft.webhookSecret,
              },
        }),
      });
      setConnectionDraft((current) => ({ ...current, token: "", webhookSecret: "" }));
      setSelectedConnectionId(createdConnection.id);
      let mappingFailed = false;
      if (!isInvenTree && firstVariant) {
        try {
          await ctx.api(`/integrations/${createdConnection.id}/sku-mappings`, {
            method: "POST",
            idempotencyKey: idempotencyKey("fixture-map"),
            body: JSON.stringify({ variant_id: firstVariant.id, external_sku_id: externalSku }),
          });
        } catch {
          mappingFailed = true;
        }
      }
      await load();
      await loadConnectionDetails(createdConnection.id);
      if (mappingFailed)
        setError(
          "本地演示仓连接已创建且凭据已安全保存，但首个商品匹配失败。请保留当前连接并在“未匹配商品”中修复，不要重复创建。",
        );
      else
        setMessage(
          `${isInvenTree ? "InvenTree" : "本地演示 WMS"} 连接已保存。下一步请测试连接并选择仓库。`,
        );
    } catch (createError) {
      setError(
        createdConnection
          ? "连接已经创建，但后续初始化失败。请保留并继续处理当前连接，不要重复创建。"
          : createError instanceof Error
            ? createError.message
            : "WMS 连接创建失败",
      );
    } finally {
      setBusy("");
    }
  };

  const updateAutomaticCredentials = async () => {
    const isInvenTree = selectedConnection?.provider_key === "inventree";
    if (!selectedConnectionId || !connectionDraft.token) {
      setError("请填写新的访问令牌。");
      return;
    }
    if (!isInvenTree && !connectionDraft.webhookSecret) {
      setError("本地演示 WMS 更新凭据时需要同时填写 Webhook 密钥。");
      return;
    }
    setBusy("credentials");
    setError("");
    try {
      await ctx.api(`/integrations/${selectedConnectionId}`, {
        method: "PATCH",
        body: JSON.stringify({
          credentials: isInvenTree
            ? { token: connectionDraft.token }
            : {
                token: connectionDraft.token,
                webhook_secret: connectionDraft.webhookSecret,
              },
        }),
      });
      setConnectionDraft((current) => ({ ...current, token: "", webhookSecret: "" }));
      await load();
      setMessage("新凭据已保存且输入框已清空；服务端不会返回任何凭据内容。");
    } catch (credentialError) {
      setError(credentialError instanceof Error ? credentialError.message : "凭据更新失败");
    } finally {
      setBusy("");
    }
  };

  const updateInvenTreeSettings = async () => {
    if (!selectedConnectionId || selectedConnection?.provider_key !== "inventree") return false;
    if (!safeHttpUrl(connectionDraft.baseUrl)) {
      setError("InvenTree 地址需要是完整的 http:// 或 https:// 地址。");
      return false;
    }
    if (!connectionDraft.sourceTimezone.trim()) {
      setError("请选择 InvenTree 库存时间所在时区。");
      return false;
    }
    setBusy("settings");
    setError("");
    setMessage("");
    try {
      await ctx.api(`/integrations/${selectedConnectionId}`, {
        method: "PATCH",
        body: JSON.stringify({
          config: {
            ...selectedConnection.config,
            base_url: connectionDraft.baseUrl.trim().replace(/\/$/, ""),
            source_timezone: connectionDraft.sourceTimezone,
          },
        }),
      });
      await load();
      await loadConnectionDetails(selectedConnectionId);
      setMessage("InvenTree 连接设置已保存；已选仓库保持不变，请重新测试连接。");
      return true;
    } catch (settingsError) {
      setError(
        settingsError instanceof Error ? settingsError.message : "InvenTree 连接设置保存失败",
      );
      return false;
    } finally {
      setBusy("");
    }
  };

  const testConnection = async () => {
    if (!selectedConnectionId) return;
    setBusy("test");
    setError("");
    try {
      await ctx.api(`/integrations/${selectedConnectionId}/test`, { method: "POST", body: "{}" });
      await load();
      await loadConnectionDetails(selectedConnectionId);
      setMessage("连接测试通过，已读取可访问仓库。");
    } catch (testError) {
      await load();
      setError(testError instanceof Error ? testError.message : "连接测试失败");
    } finally {
      setBusy("");
    }
  };

  const activateConnection = async () => {
    if (!selectedConnectionId || !selectedConnection) return;
    if (
      !selectedWarehouseIds.length &&
      (selectedConnection.provider_key === "inventree" || warehouses.length > 0)
    ) {
      setError(
        selectedConnection.provider_key === "inventree" && !warehouses.length
          ? "未读取到可选仓库。请先在 InvenTree 建立仓库，然后重新测试连接。"
          : "请至少选择一个要同步的仓库。",
      );
      return;
    }
    setBusy("activate");
    setError("");
    try {
      const isInvenTree = selectedConnection.provider_key === "inventree";
      await ctx.api(`/integrations/${selectedConnectionId}`, {
        method: "PATCH",
        body: JSON.stringify({
          config: { ...selectedConnection.config, selected_warehouse_ids: selectedWarehouseIds },
        }),
      });
      await ctx.api(`/integrations/${selectedConnectionId}/activate`, {
        method: "POST",
        body: "{}",
      });
      if (!isInvenTree)
        await ctx.api(`/integrations/${selectedConnectionId}/schedule`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: true, interval_minutes: 15 }),
        });
      await load();
      setMessage(
        isInvenTree
          ? "InvenTree 连接已激活，可立即执行首次同步。"
          : "连接已激活，并按每 15 分钟自动同步。可立即执行首次同步。",
      );
    } catch (activateError) {
      setError(activateError instanceof Error ? activateError.message : "连接激活失败");
    } finally {
      setBusy("");
    }
  };

  const syncNow = async () => {
    if (!selectedConnectionId || !selectedConnection) return;
    setBusy("sync");
    setError("");
    setMessage("");
    try {
      const immediate = selectedConnection.provider_key === "inventree";
      const run = await ctx.api<IntegrationSyncRun>(`/integrations/${selectedConnectionId}/sync`, {
        method: "POST",
        idempotencyKey: idempotencyKey("wms-sync"),
        body: JSON.stringify(immediate ? { mode: "IMMEDIATE", auto_map_exact_skus: true } : {}),
      });
      await load();
      await loadConnectionDetails(selectedConnectionId);
      if (immediate) {
        if (run.status === "FAILED") throw new Error(syncErrorSummary(run.error_summary || {}));
        const mappingsCreated = Number(run.result.auto_mappings_created || 0);
        setMessage(
          `InvenTree 库存已同步：处理 ${run.processed_rows}/${run.total_rows} 条${mappingsCreated ? `，自动建立 ${mappingsCreated} 个同名 SKU 映射` : "，没有新增同名 SKU 映射"}。`,
        );
      } else {
        setMessage("同步任务已开始；失败时系统会按计划重试，进度会自动刷新。");
      }
    } catch (syncError) {
      await Promise.allSettled([load(), loadConnectionDetails(selectedConnectionId)]);
      setError(syncError instanceof Error ? syncError.message : "立即同步失败");
    } finally {
      setBusy("");
    }
  };

  const pauseConnection = async () => {
    if (!selectedConnectionId || !selectedConnection) return;
    setBusy("pause");
    setError("");
    try {
      await ctx.api(`/integrations/${selectedConnectionId}`, {
        method: "PATCH",
        body: JSON.stringify({ status: "PAUSED" }),
      });
      await ctx.api(`/integrations/${selectedConnectionId}/schedule`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: false, interval_minutes: 15 }),
      });
      await load();
      setMessage(
        selectedConnection.provider_key === "inventree"
          ? "InvenTree 连接已暂停；最后成功库存快照仍保留，但不会标成实时数据。"
          : "自动同步已暂停；最后成功库存快照仍保留，但不会标成实时数据。",
      );
    } catch (pauseError) {
      await load();
      setError(pauseError instanceof Error ? pauseError.message : "暂停连接失败");
    } finally {
      setBusy("");
    }
  };

  const createDefaultAlerts = async () => {
    if (!selectedConnectionId) return;
    setBusy("alerts");
    setError("");
    try {
      const definitions: Array<{
        name: string;
        type: InventoryAlertRule["type"];
        threshold?: number;
        stale_after_minutes?: number;
      }> = [
        { name: "低库存（少于 10）", type: "LOW_STOCK", threshold: 10 },
        { name: "WMS 连接失败", type: "CONNECTION_FAILURE" },
        { name: "库存超过 60 分钟未更新", type: "STALE", stale_after_minutes: 60 },
      ];
      for (const definition of definitions) {
        const existing = alertRules.find(
          (rule) => rule.connection === selectedConnectionId && rule.type === definition.type,
        );
        await ctx.api(
          existing ? `/inventory-alert-rules/${existing.id}` : "/inventory-alert-rules",
          {
            method: existing ? "PATCH" : "POST",
            body: JSON.stringify({
              ...definition,
              ...(existing ? {} : { connection: selectedConnectionId }),
              enabled: true,
            }),
          },
        );
      }
      await loadConnectionDetails(selectedConnectionId);
      setMessage("三条经营告警已启用：低库存、连接失败、数据陈旧。");
    } catch (alertError) {
      setError(alertError instanceof Error ? alertError.message : "告警规则创建失败");
    } finally {
      setBusy("");
    }
  };

  const toggleAlertRule = async (rule: InventoryAlertRule) => {
    setBusy(`rule-${rule.id}`);
    try {
      await ctx.api(`/inventory-alert-rules/${rule.id}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: !rule.enabled }),
      });
      await loadConnectionDetails(selectedConnectionId);
    } catch (ruleError) {
      setError(ruleError instanceof Error ? ruleError.message : "告警规则更新失败");
    } finally {
      setBusy("");
    }
  };

  const acknowledgeAlert = async (alertId: string) => {
    setBusy(`alert-${alertId}`);
    try {
      await ctx.api(`/inventory-alerts/${alertId}/acknowledge`, { method: "POST", body: "{}" });
      await loadConnectionDetails(selectedConnectionId);
    } catch (ackError) {
      setError(ackError instanceof Error ? ackError.message : "告警确认失败");
    } finally {
      setBusy("");
    }
  };

  const assignAlert = async (alertId: string, assignedToId: string) => {
    setBusy(`assign-${alertId}`);
    setError("");
    try {
      await ctx.api(`/inventory-alerts/${alertId}/assign`, {
        method: "POST",
        body: JSON.stringify({ assigned_to_id: assignedToId ? Number(assignedToId) : null }),
      });
      await loadConnectionDetails(selectedConnectionId);
      setMessage(assignedToId ? "告警负责人已指派。" : "告警负责人已取消。 ");
    } catch (assignError) {
      setError(assignError instanceof Error ? assignError.message : "告警负责人指派失败");
    } finally {
      setBusy("");
    }
  };

  const repairSkuMapping = async (mappingError: IntegrationMappingError, variantId: string) => {
    if (!selectedConnectionId || !variantId) return;
    setBusy(`mapping-${mappingError.id}`);
    setError("");
    try {
      await ctx.api(`/integrations/${selectedConnectionId}/sku-mappings`, {
        method: "POST",
        idempotencyKey: idempotencyKey("repair-mapping"),
        body: JSON.stringify({
          external_sku_id: mappingError.external_sku_id,
          variant_id: variantId,
        }),
      });
      await loadConnectionDetails(selectedConnectionId);
      setMessage("SKU 映射已建立；现有错误记录会保留审计，下次同步将按新映射生效。");
    } catch (mappingErrorResponse) {
      setError(
        mappingErrorResponse instanceof Error ? mappingErrorResponse.message : "SKU 映射建立失败",
      );
    } finally {
      setBusy("");
    }
  };

  const runFixtureScenario = async (
    scenario: FixtureScenario,
    eventId?: string,
  ): Promise<FixtureScenarioResult> => {
    if (!selectedConnectionId || !selectedConnection) throw new Error("请先选择本地演示仓连接");
    setBusy(`scenario-${scenario}`);
    setError("");
    const fixtureSnapshot =
      inventorySnapshots.find((item) => item.external_sku_id === "FIX-001") ||
      inventorySnapshots[0];
    const inventory =
      scenario === "update" || scenario === "out_of_order" || scenario === "recover"
        ? {
            external_sku_id: fixtureSnapshot?.external_sku_id || "FIX-001",
            warehouse_id: fixtureSnapshot?.warehouse_id || "WH-1",
            warehouse_name: fixtureSnapshot?.warehouse_name || "本地演示仓 1",
            location_id: fixtureSnapshot?.location_id || "BIN-001",
            location_name: fixtureSnapshot?.location_name || "1 号货位",
            on_hand_quantity: "100",
            available_quantity:
              scenario === "recover" ? "20" : scenario === "out_of_order" ? "1" : "8",
            reserved_quantity: "2",
          }
        : undefined;
    if (["update", "out_of_order", "recover"].includes(scenario) && !inventory)
      throw new Error("本地演示仓没有可用的库存记录，无法执行该场景。");
    const body: Record<string, unknown> = { scenario };
    if (["update", "out_of_order", "recover"].includes(scenario) && inventory)
      body.inventory = inventory;
    if (eventId) body.event_id = eventId;
    if (scenario === "out_of_order")
      body.occurred_at = new Date(
        (inventorySnapshots
          .map((item) => new Date(item.source_updated_at).getTime())
          .filter(Number.isFinite)
          .sort((a, b) => b - a)[0] || Date.now()) - 60_000,
      ).toISOString();
    try {
      const result = await ctx.api<FixtureScenarioResult>(
        `/integrations/${selectedConnectionId}/fixture/events`,
        { method: "POST", body: JSON.stringify(body) },
      );
      await Promise.all([load(), loadConnectionDetails(selectedConnectionId)]);
      return { ...result, http_status: scenario === "stale" ? 200 : 202 };
    } catch (scenarioError) {
      if (scenarioError instanceof ApiError && scenarioError.payload.classification) {
        await loadConnectionDetails(selectedConnectionId);
        return {
          ...(scenarioError.payload as FixtureScenarioResult),
          http_status: scenarioError.status,
        };
      }
      throw scenarioError;
    } finally {
      setBusy("");
    }
  };

  const createConnection = async () => {
    if (!connectionName.trim()) {
      setError("请填写连接名称。");
      return;
    }
    setBusy("create");
    setError("");
    setMessage("");
    try {
      const connection = await ctx.api<ExternalConnection>("/integrations", {
        method: "POST",
        idempotencyKey: idempotencyKey("integration"),
        body: JSON.stringify({
          name: connectionName.trim(),
          provider_key: "csv",
          kind: connectionKind,
          direction: "BIDIRECTIONAL",
          status: "ACTIVE",
          capabilities: ["PRODUCT_IMPORT", "PRODUCT_EXPORT", "INVENTORY_IMPORT"],
          config: {},
        }),
      });
      setSelectedConnectionId(connection.id);
      setMessage("文件连接已建立，可以导出商品或导入库存快照。");
      await load();
    } catch (createError) {
      setError(createError instanceof Error ? createError.message : "连接创建失败");
    } finally {
      setBusy("");
    }
  };

  const previewProducts = async () => {
    if (!selectedConnectionId || !productFile) {
      setError("请先选择连接和商品 CSV 文件。");
      return;
    }
    setBusy("product-preview");
    setError("");
    setMessage("");
    setProductPreview(null);
    setProductErrors([]);
    try {
      const body = new FormData();
      body.append("file", productFile);
      body.append("conflict_policy", productConflictPolicy);
      body.append("dry_run", "true");
      const preview = await ctx.api<ProductImportPreview>(
        `/integrations/${selectedConnectionId}/products/import`,
        { method: "POST", body },
      );
      setProductPreview(preview);
      setMessage("预检通过。确认统计无误后即可写入商品档案。");
    } catch (previewError) {
      if (previewError instanceof ApiError && Array.isArray(previewError.payload.errors))
        setProductErrors(previewError.payload.errors as ProductImportError[]);
      setError(previewError instanceof Error ? previewError.message : "商品预检失败");
    } finally {
      setBusy("");
    }
  };

  const importProducts = async () => {
    if (!selectedConnectionId || !productFile || !productPreview) {
      setError("请先完成商品文件预检。");
      return;
    }
    setBusy("product-import");
    setError("");
    setMessage("");
    try {
      const body = new FormData();
      body.append("file", productFile);
      body.append("conflict_policy", productConflictPolicy);
      body.append("dry_run", "false");
      const result = await ctx.api<{
        products_created: number;
        products_updated: number;
        variants_created: number;
        variants_updated: number;
        mappings_created: number;
      }>(`/integrations/${selectedConnectionId}/products/import`, {
        method: "POST",
        body,
      });
      setMessage(
        `商品导入完成：新建 ${result.products_created} 个 SPU、${result.variants_created} 个 SKU，更新 ${result.products_updated} 个 SPU，并建立 ${result.mappings_created} 个映射。`,
      );
      setProductFile(null);
      setProductPreview(null);
      await Promise.all([ctx.refresh(), load()]);
      const runs = await ctx.api<IntegrationSyncRun[]>(
        `/integrations/${selectedConnectionId}/sync-runs`,
      );
      setSyncRuns(runs);
    } catch (importError) {
      if (importError instanceof ApiError && Array.isArray(importError.payload.errors))
        setProductErrors(importError.payload.errors as ProductImportError[]);
      setError(
        `正式导入失败，整份文件没有写入（新增和修改均为 0）。${importError instanceof Error ? ` ${importError.message}` : ""}`,
      );
    } finally {
      setBusy("");
    }
  };

  const importInventory = async () => {
    if (!selectedConnectionId || !inventoryFile) {
      setError("请先选择连接和库存 CSV 文件。");
      return;
    }
    setBusy("inventory-import");
    setError("");
    setMessage("");
    try {
      const body = new FormData();
      body.append("file", inventoryFile);
      const result = await ctx.api<{
        imported: number;
        skipped_older: number;
        mappings_created: number;
      }>(`/integrations/${selectedConnectionId}/inventory/import`, {
        method: "POST",
        body,
      });
      setMessage(
        `已写入 ${result.imported} 条库存快照，新建 ${result.mappings_created} 个 SKU 映射，跳过 ${result.skipped_older} 条旧数据。`,
      );
      setInventoryFile(null);
      await load();
      const runs = await ctx.api<IntegrationSyncRun[]>(
        `/integrations/${selectedConnectionId}/sync-runs`,
      );
      setSyncRuns(runs);
    } catch (importError) {
      setError(importError instanceof Error ? importError.message : "库存导入失败");
    } finally {
      setBusy("");
    }
  };

  const savePolicy = async () => {
    setBusy("policy");
    setError("");
    setMessage("");
    try {
      const saved = await ctx.api<InventoryPolicy>("/inventory-display-policy", {
        method: "PATCH",
        body: JSON.stringify(policy),
      });
      setPolicy(saved);
      setMessage("库存展示策略已保存。");
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "展示策略保存失败");
    } finally {
      setBusy("");
    }
  };

  const exportProducts = async () => {
    setBusy("export");
    setError("");
    try {
      const query = selectedConnectionId
        ? `?connection_id=${encodeURIComponent(selectedConnectionId)}`
        : "";
      await downloadApiFile(`/products/export.csv${query}`, "showra-products.csv");
      setMessage("商品 CSV 已导出。");
    } catch (exportError) {
      setError(exportError instanceof Error ? exportError.message : "商品导出失败");
    } finally {
      setBusy("");
    }
  };

  const downloadCsvExample = (kind: "products" | "inventory", example: boolean) => {
    const rows =
      kind === "products"
        ? [
            "external_product_id,external_sku_id,sku,product_name,model_number,price,currency,moq,lead_time_days,product_attributes_json",
            ...(example
              ? [
                  'P-1001,P-1001-BLACK,SKU-1001-BLACK,工业风机,FAN-1001,128.50,USD,10,15,"{""power"":""2.2kW""}"',
                ]
              : []),
          ]
        : [
            "sku,external_sku_id,on_hand_quantity,available_quantity,source_updated_at",
            ...(example ? ["SKU-1001-BLACK,P-1001-BLACK,120,96,2026-08-02T08:00:00+08:00"] : []),
          ];
    const blob = new Blob([`\ufeff${rows.join("\n")}\n`], { type: "text/csv;charset=utf-8" });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = href;
    anchor.download = `${kind}-${example ? "example" : "template"}.csv`;
    anchor.click();
    URL.revokeObjectURL(href);
  };

  const downloadProductErrors = async () => {
    if (!selectedConnectionId || !productFile) return;
    setBusy("error-csv");
    try {
      const body = new FormData();
      body.append("file", productFile);
      body.append("conflict_policy", productConflictPolicy);
      body.append("dry_run", "true");
      await downloadApiFile(
        `/integrations/${selectedConnectionId}/products/import?error_format=csv`,
        "showra-import-errors.csv",
        { method: "POST", body },
      );
    } catch (downloadError) {
      setError(downloadError instanceof Error ? downloadError.message : "错误清单下载失败");
    } finally {
      setBusy("");
    }
  };

  return (
    <>
      <PageHeader
        eyebrow="库存数据入口"
        title="导入与库存"
        description="连接仓库系统并拉取库存，或使用 CSV 文件做可控的人工交换。每个数字都标明同步时间。"
        actions={
          dataMode === "csv" ? (
            <Button
              variant="secondary"
              disabled={busy === "export"}
              onClick={() => void exportProducts()}
            >
              {busy === "export" ? <LoaderCircle className="spin" /> : <FileDown />}
              导出商品 CSV
            </Button>
          ) : undefined
        }
      />
      <TransactionProviderPanel />
      <div className="integration-mode-switch" role="tablist" aria-label="库存接入方式">
        <button
          role="tab"
          aria-selected={dataMode === "automatic"}
          className={dataMode === "automatic" ? "active" : ""}
          onClick={() => setDataMode("automatic")}
        >
          <Database />
          <span>
            <strong>自动连接</strong>
            <small>
              {automaticUsesManualSync
                ? "从 InvenTree 立即拉取，无需等待后台队列"
                : "从 WMS 拉取，适合持续经营"}
            </small>
          </span>
        </button>
        <button
          role="tab"
          aria-selected={dataMode === "csv"}
          className={dataMode === "csv" ? "active" : ""}
          onClick={() => setDataMode("csv")}
        >
          <FileUp />
          <span>
            <strong>CSV 文件</strong>
            <small>人工预检后导入，适合一次性迁移</small>
          </span>
        </button>
      </div>
      {error && (
        <p className="integration-feedback error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      {message && (
        <p className="integration-feedback success" role="status" aria-live="polite">
          <CheckCircle2 /> {message}
        </p>
      )}
      <section className="source-boundary" aria-label="数据所有权说明">
        <ShieldCheck />
        <div>
          <strong>
            {dataMode === "automatic"
              ? "自动连接不会把快照冒充实时库存"
              : "CSV 文件交换不是自动连接"}
          </strong>
          <span>
            {dataMode === "automatic"
              ? automaticUsesManualSync
                ? "Showra 按你的操作立即从 InvenTree 拉取，并明确显示源更新时间；失败时保留最后数据并标记陈旧。"
                : "Showra 按连接计划拉取，并明确显示最后成功时间；失败时保留最后数据并标记陈旧。"
              : "你需要手动导出、上传文件；库存真相仍在原 WMS / ERP，Showra 只保存带来源时间的快照。"}
          </span>
        </div>
        <div className="integration-flow" aria-label="数据流向">
          <span>
            <Database /> WMS / ERP
          </span>
          <i aria-hidden="true" />
          <span>
            <PackageCheck /> Showra 产品资产
          </span>
          <i aria-hidden="true" />
          <span>
            <Globe2 /> 图册与客户页面
          </span>
        </div>
      </section>

      {dataMode === "automatic" && (
        <AutomaticInventoryPanel
          loading={loading}
          canManage={canManage}
          connections={connections.filter((item) => item.provider_key !== "csv")}
          selectedConnectionId={selectedConnectionId}
          onSelect={setSelectedConnectionId}
          selectedConnection={selectedConnection}
          connectionDraft={connectionDraft}
          onConnectionDraft={setConnectionDraft}
          busy={busy}
          warehouses={warehouses}
          selectedWarehouseIds={selectedWarehouseIds}
          onSelectedWarehouseIds={setSelectedWarehouseIds}
          syncRuns={syncRuns}
          mappingErrors={mappingErrors}
          webhookEvents={webhookEvents}
          inventorySnapshots={inventorySnapshots}
          staleAfterMinutes={policy.stale_after_minutes}
          variantOptions={variantOptions}
          alertRules={alertRules.filter(
            (rule) => !rule.connection || rule.connection === selectedConnectionId,
          )}
          alerts={alerts}
          alertAssignees={ctx.members
            .filter((member) => member.is_active !== false)
            .map((member) => ({ id: Number(member.user_id), email: String(member.email) }))}
          detailError={detailError}
          onCreate={() => void createAutomaticConnection()}
          onCredentials={() => void updateAutomaticCredentials()}
          onSettings={updateInvenTreeSettings}
          onTest={() => void testConnection()}
          onActivate={() => void activateConnection()}
          onSync={() => void syncNow()}
          onPause={() => void pauseConnection()}
          onRefresh={() => void loadConnectionDetails()}
          onCreateAlerts={() => void createDefaultAlerts()}
          onToggleRule={(rule) => void toggleAlertRule(rule)}
          onAcknowledge={(id) => void acknowledgeAlert(id)}
          onAssignAlert={(id, memberId) => void assignAlert(id, memberId)}
          onRepairMapping={(item, variantId) => void repairSkuMapping(item, variantId)}
          onFixtureScenario={runFixtureScenario}
        />
      )}

      <div className={`integration-grid ${dataMode === "csv" ? "" : "integration-mode-hidden"}`}>
        <section className="panel integration-panel connection-panel">
          <div className="integration-panel-head">
            <div>
              <p className="eyebrow">连接与映射</p>
              <h2>数据来源</h2>
            </div>
            <Badge tone={connections.length ? "success" : "neutral"}>
              {connections.length ? `${connections.length} 个连接` : "尚未连接"}
            </Badge>
          </div>
          {loading ? (
            <div className="integration-loading" role="status">
              <LoaderCircle className="spin" /> 正在读取连接状态…
            </div>
          ) : connections.length ? (
            <div className="connection-list">
              {connections.map((connection) => (
                <button
                  type="button"
                  key={connection.id}
                  className={selectedConnectionId === connection.id ? "selected" : ""}
                  onClick={() => setSelectedConnectionId(connection.id)}
                >
                  <span className="connection-icon">
                    <Database />
                  </span>
                  <span>
                    <strong>{connection.name}</strong>
                    <small>
                      {connection.kind} · {connection.provider_key.toUpperCase()} · 最近同步{" "}
                      {formatConnectionTime(connection.last_sync_at)}
                    </small>
                  </span>
                  <span className="connection-counts">
                    <b>
                      {connection.mapping_count}/{variantCount}
                    </b>
                    <small>SKU 已映射</small>
                  </span>
                  <Badge tone={connection.status === "ACTIVE" ? "success" : "warning"}>
                    {connection.status === "ACTIVE" ? "已启用" : connection.status}
                  </Badge>
                </button>
              ))}
            </div>
          ) : (
            <div className="integration-empty">
              <Database />
              <strong>先建立一个文件连接</strong>
              <span>第一阶段使用 CSV 验证字段映射；后续连接器沿用同一份 SKU 和库存契约。</span>
            </div>
          )}
          <fieldset className="connection-create" disabled={!canManage || busy === "create"}>
            <legend>{connections.length ? "添加另一个文件连接" : "建立文件连接"}</legend>
            <label>
              连接名称
              <input
                value={connectionName}
                onChange={(event) => setConnectionName(event.target.value)}
              />
            </label>
            <label>
              外部系统类型
              <select
                value={connectionKind}
                onChange={(event) =>
                  setConnectionKind(event.target.value as ExternalConnection["kind"])
                }
              >
                <option value="WMS">WMS 仓储系统</option>
                <option value="ERP">ERP</option>
                <option value="INVENTORY">库存系统</option>
                <option value="CUSTOM">其他系统</option>
              </select>
            </label>
            <Button
              disabled={!canManage || busy === "create"}
              onClick={() => void createConnection()}
            >
              {busy === "create" ? <LoaderCircle className="spin" /> : <Plus />}
              建立连接
            </Button>
            {!canManage && <small>仅企业所有者或管理员可维护连接。</small>}
          </fieldset>
        </section>

        <section className="panel integration-panel import-panel">
          <div className="integration-panel-head">
            <div>
              <p className="eyebrow">文件交换</p>
              <h2>{importKind === "products" ? "导入商品档案" : "导入库存快照"}</h2>
            </div>
            <FileUp />
          </div>
          <div className="import-tabs" role="tablist" aria-label="导入数据类型">
            <button
              type="button"
              role="tab"
              aria-selected={importKind === "products"}
              className={importKind === "products" ? "active" : ""}
              onClick={() => setImportKind("products")}
            >
              <PackageCheck /> 商品档案
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={importKind === "inventory"}
              className={importKind === "inventory" ? "active" : ""}
              onClick={() => setImportKind("inventory")}
            >
              <Database /> 库存快照
            </button>
          </div>
          <div className="content-switch" key={importKind}>
            {importKind === "products" ? (
              <>
                <p className="panel-description">
                  先预检再写入。确认事实不会被覆盖，新增动态属性会自动进入对应分类模板。
                </p>
                <div className="template-actions" aria-label="商品 CSV 下载">
                  <button type="button" onClick={() => downloadCsvExample("products", false)}>
                    <FileDown /> 下载空白模板
                  </button>
                  <button type="button" onClick={() => downloadCsvExample("products", true)}>
                    <Download /> 下载填写示例
                  </button>
                </div>
                <label className="file-drop">
                  <FileUp />
                  <strong>{productFile?.name || "选择商品 CSV 文件"}</strong>
                  <span>
                    {productFile
                      ? `${Math.ceil(productFile.size / 1024)} KB`
                      : "最多 10 MB，单次最多 10,000 行"}
                  </span>
                  <input
                    type="file"
                    accept=".csv,text/csv"
                    disabled={!canManage || !connections.length}
                    onChange={(event) => {
                      setProductFile(event.target.files?.[0] || null);
                      setProductPreview(null);
                      setProductErrors([]);
                    }}
                  />
                </label>
                <label className="conflict-policy">
                  <span>
                    <strong>冲突策略</strong>
                    <small>任何策略都不会覆盖用户确认或现场采集的事实</small>
                  </span>
                  <select
                    value={productConflictPolicy}
                    onChange={(event) => {
                      setProductConflictPolicy(event.target.value);
                      setProductPreview(null);
                    }}
                  >
                    <option value="FILL_MISSING">安全补全缺失值</option>
                    <option value="OVERWRITE_IMPORTED">覆盖此前导入值</option>
                    <option value="CREATE_ONLY">只允许新建</option>
                  </select>
                </label>
                <div className="csv-columns">
                  <strong>关键列</strong>
                  <code>external_product_id / model_number</code>
                  <code>sku</code>
                  <code>product_name</code>
                  <code>product_attributes_json</code>
                </div>
                {productPreview && (
                  <div className="import-preview" role="status" aria-live="polite">
                    <span>
                      <b>{productPreview.total_rows}</b>
                      <small>数据行</small>
                    </span>
                    <span>
                      <b>{productPreview.new_products}</b>
                      <small>新建 SPU</small>
                    </span>
                    <span>
                      <b>{productPreview.updated_products}</b>
                      <small>更新 SPU</small>
                    </span>
                    <span>
                      <b>{productPreview.new_variants}</b>
                      <small>新建 SKU</small>
                    </span>
                  </div>
                )}
                {productErrors.length > 0 && (
                  <div
                    className="import-errors"
                    role="region"
                    aria-labelledby="import-errors-title"
                  >
                    <div>
                      <span>
                        <strong id="import-errors-title">发现 {productErrors.length} 个问题</strong>
                        <small>预检不会写入任何数据；请按建议修改原 CSV 后重新上传。</small>
                      </span>
                      <Button
                        variant="secondary"
                        disabled={busy === "error-csv"}
                        onClick={() => void downloadProductErrors()}
                      >
                        {busy === "error-csv" ? <LoaderCircle className="spin" /> : <FileDown />}{" "}
                        下载错误 CSV
                      </Button>
                    </div>
                    <div className="import-error-table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>行</th>
                            <th>字段</th>
                            <th>原因</th>
                            <th>怎么改</th>
                            <th>原值</th>
                          </tr>
                        </thead>
                        <tbody>
                          {productErrors.map((item, index) => (
                            <tr key={`${item.row}-${item.field}-${index}`}>
                              <td>{item.row}</td>
                              <td>
                                <code>{item.field || "—"}</code>
                              </td>
                              <td>{item.message}</td>
                              <td>{importErrorAdvice(item)}</td>
                              <td>
                                <code>
                                  {String(
                                    item.original_row?.[item.field] ??
                                      JSON.stringify(item.original_row),
                                  )}
                                </code>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
                <p className="zero-write-note">
                  <ShieldCheck /> 正式导入也会先完整校验：任意一行失败，整份文件新增 0 条、修改 0
                  条。
                </p>
                <div className="import-actions">
                  <Button
                    variant="secondary"
                    disabled={
                      !canManage ||
                      !productFile ||
                      !selectedConnectionId ||
                      busy === "product-preview" ||
                      busy === "product-import"
                    }
                    onClick={() => void previewProducts()}
                  >
                    {busy === "product-preview" ? (
                      <LoaderCircle className="spin" />
                    ) : (
                      <FileCheck2 />
                    )}
                    预检文件
                  </Button>
                  <Button
                    disabled={
                      !canManage ||
                      !productPreview ||
                      busy === "product-preview" ||
                      busy === "product-import"
                    }
                    onClick={() => void importProducts()}
                  >
                    {busy === "product-import" ? <LoaderCircle className="spin" /> : <FileUp />}
                    确认导入
                  </Button>
                </div>
              </>
            ) : (
              <>
                <p className="panel-description">
                  文件会先完整校验。任意一行有误时整份文件都不会写入，较旧数据不会覆盖新快照。
                </p>
                <div className="template-actions" aria-label="库存 CSV 下载">
                  <button type="button" onClick={() => downloadCsvExample("inventory", false)}>
                    <FileDown /> 下载空白模板
                  </button>
                  <button type="button" onClick={() => downloadCsvExample("inventory", true)}>
                    <Download /> 下载填写示例
                  </button>
                </div>
                <label className="file-drop">
                  <FileUp />
                  <strong>{inventoryFile?.name || "选择库存 CSV 文件"}</strong>
                  <span>
                    {inventoryFile
                      ? `${Math.ceil(inventoryFile.size / 1024)} KB`
                      : "最多 5 MB，单次最多 10,000 行"}
                  </span>
                  <input
                    type="file"
                    accept=".csv,text/csv"
                    disabled={!canManage || !connections.length}
                    onChange={(event) => setInventoryFile(event.target.files?.[0] || null)}
                  />
                </label>
                <div className="csv-columns">
                  <strong>必填列</strong>
                  <code>sku / external_sku_id</code>
                  <code>on_hand_quantity</code>
                  <code>available_quantity</code>
                  <code>source_updated_at</code>
                </div>
                <Button
                  disabled={
                    !canManage ||
                    !inventoryFile ||
                    !selectedConnectionId ||
                    busy === "inventory-import"
                  }
                  onClick={() => void importInventory()}
                >
                  {busy === "inventory-import" ? <LoaderCircle className="spin" /> : <FileUp />}
                  校验并导入
                </Button>
              </>
            )}
          </div>
        </section>

        <section className="panel integration-panel policy-panel">
          <div className="integration-panel-head">
            <div>
              <p className="eyebrow">买家可见性</p>
              <h2>库存展示策略</h2>
            </div>
            <ShieldCheck />
          </div>
          <fieldset disabled={!canManage || busy === "policy"}>
            <legend>页面显示内容</legend>
            <div className="policy-options">
              {[
                ["HIDDEN", "不显示库存", "买家页完全不出现库存信息"],
                ["STATUS_ONLY", "只显示状态", "仅显示有货、低库存或缺货"],
                ["EXACT_AVAILABLE", "显示可用量", "显示外部系统提供的确切可用数量"],
              ].map(([value, label, help]) => (
                <label key={value} className={policy.mode === value ? "selected" : ""}>
                  <input
                    type="radio"
                    name="inventory-mode"
                    value={value}
                    checked={policy.mode === value}
                    onChange={() =>
                      setPolicy((current) => ({
                        ...current,
                        mode: value as InventoryPolicy["mode"],
                      }))
                    }
                  />
                  <span>
                    <strong>{label}</strong>
                    <small>{help}</small>
                  </span>
                </label>
              ))}
            </div>
            <label className="stale-threshold">
              <span>
                <strong>快照陈旧阈值</strong>
                <small>超过此时间后不再视为当前库存</small>
              </span>
              <select
                value={policy.stale_after_minutes}
                onChange={(event) =>
                  setPolicy((current) => ({
                    ...current,
                    stale_after_minutes: Number(event.target.value),
                  }))
                }
              >
                <option value={30}>30 分钟</option>
                <option value={60}>1 小时</option>
                <option value={360}>6 小时</option>
                <option value={1440}>24 小时</option>
              </select>
            </label>
            <label className="toggle-row">
              <span>
                <strong>陈旧时自动隐藏</strong>
                <small>避免把旧数值误认为实时库存</small>
              </span>
              <input
                type="checkbox"
                checked={policy.hide_when_stale}
                onChange={(event) =>
                  setPolicy((current) => ({ ...current, hide_when_stale: event.target.checked }))
                }
              />
            </label>
            <label className="toggle-row">
              <span>
                <strong>仅客户专属页面可见</strong>
                <small>公开图册继续隐藏库存</small>
              </span>
              <input
                type="checkbox"
                checked={policy.targeted_only}
                onChange={(event) =>
                  setPolicy((current) => ({ ...current, targeted_only: event.target.checked }))
                }
              />
            </label>
          </fieldset>
          <Button disabled={!canManage || busy === "policy"} onClick={() => void savePolicy()}>
            {busy === "policy" ? <LoaderCircle className="spin" /> : <Save />}
            保存展示策略
          </Button>
        </section>
        <section className="panel integration-panel sync-history-panel">
          <div className="integration-panel-head">
            <div>
              <p className="eyebrow">可追溯同步</p>
              <h2>最近同步记录</h2>
            </div>
            <Badge tone={syncRuns.some((run) => run.status === "FAILED") ? "warning" : "neutral"}>
              {syncRuns.length} 次
            </Badge>
          </div>
          {syncRuns.length ? (
            <div className="sync-run-list">
              {syncRuns.slice(0, 8).map((run) => (
                <div key={run.id}>
                  <span className={`sync-run-icon ${run.status.toLowerCase()}`}>
                    {run.status === "SUCCEEDED" ? (
                      <CheckCircle2 />
                    ) : run.status === "FAILED" ? (
                      <AlertTriangle />
                    ) : (
                      <LoaderCircle className="spin" />
                    )}
                  </span>
                  <span>
                    <strong>
                      {run.type === "PRODUCT_IMPORT"
                        ? "商品导入"
                        : run.type === "INVENTORY_IMPORT"
                          ? "库存导入"
                          : run.type}
                    </strong>
                    <small>{run.source_filename || "自动同步"}</small>
                  </span>
                  <span className="sync-progress-text">
                    <b>
                      {run.processed_rows}/{run.total_rows}
                    </b>
                    <small>已处理</small>
                  </span>
                  <Badge
                    tone={
                      run.status === "SUCCEEDED"
                        ? "success"
                        : run.status === "FAILED"
                          ? "danger"
                          : "info"
                    }
                  >
                    {run.status === "SUCCEEDED"
                      ? "成功"
                      : run.status === "FAILED"
                        ? "失败"
                        : "执行中"}
                  </Badge>
                  <small className="sync-error-summary">
                    {run.status === "FAILED" && Object.keys(run.error_summary || {}).length > 0
                      ? syncErrorSummary(run.error_summary)
                      : ""}
                  </small>
                  <time dateTime={run.started_at}>{formatConnectionTime(run.started_at)}</time>
                </div>
              ))}
            </div>
          ) : (
            <div className="sync-empty">
              <FileCheck2 />
              <span>完成第一次商品或库存导入后，这里会显示处理结果。</span>
            </div>
          )}
        </section>
      </div>
    </>
  );
}

function AutomaticInventoryPanel({
  loading,
  canManage,
  connections,
  selectedConnectionId,
  onSelect,
  selectedConnection,
  connectionDraft,
  onConnectionDraft,
  busy,
  warehouses,
  selectedWarehouseIds,
  onSelectedWarehouseIds,
  syncRuns,
  mappingErrors,
  webhookEvents,
  inventorySnapshots,
  staleAfterMinutes,
  variantOptions,
  alertRules,
  alerts,
  alertAssignees,
  detailError,
  onCreate,
  onCredentials,
  onSettings,
  onTest,
  onActivate,
  onSync,
  onPause,
  onRefresh,
  onCreateAlerts,
  onToggleRule,
  onAcknowledge,
  onAssignAlert,
  onRepairMapping,
  onFixtureScenario,
}: {
  loading: boolean;
  canManage: boolean;
  connections: ExternalConnection[];
  selectedConnectionId: string;
  onSelect: (id: string) => void;
  selectedConnection?: ExternalConnection;
  connectionDraft: AutomaticConnectionDraft;
  onConnectionDraft: Dispatch<SetStateAction<AutomaticConnectionDraft>>;
  busy: string;
  warehouses: IntegrationWarehouse[];
  selectedWarehouseIds: string[];
  onSelectedWarehouseIds: Dispatch<SetStateAction<string[]>>;
  syncRuns: IntegrationSyncRun[];
  mappingErrors: IntegrationMappingError[];
  webhookEvents: IntegrationWebhookEvent[];
  inventorySnapshots: InventorySnapshot[];
  staleAfterMinutes: number;
  variantOptions: ProductVariantOption[];
  alertRules: InventoryAlertRule[];
  alerts: InventoryAlert[];
  alertAssignees: Array<{ id: number; email: string }>;
  detailError: string;
  onCreate: () => void;
  onCredentials: () => void;
  onSettings: () => Promise<boolean>;
  onTest: () => void;
  onActivate: () => void;
  onSync: () => void;
  onPause: () => void;
  onRefresh: () => void;
  onCreateAlerts: () => void;
  onToggleRule: (rule: InventoryAlertRule) => void;
  onAcknowledge: (id: string) => void;
  onAssignAlert: (id: string, memberId: string) => void;
  onRepairMapping: (item: IntegrationMappingError, variantId: string) => void;
  onFixtureScenario: (
    scenario: FixtureScenario,
    eventId?: string,
  ) => Promise<FixtureScenarioResult>;
}) {
  const [creatingNew, setCreatingNew] = useState(!selectedConnection);
  const [editingSettings, setEditingSettings] = useState(false);
  const [pausePending, setPausePending] = useState(false);
  const [fixtureDangerPending, setFixtureDangerPending] = useState(false);
  const [mappingDrafts, setMappingDrafts] = useState<Record<string, string>>({});
  const [lastFixtureEventId, setLastFixtureEventId] = useState("");
  const [fixtureScenarioResult, setFixtureScenarioResult] = useState("");
  const [fixtureScenarioError, setFixtureScenarioError] = useState("");
  const connection =
    !creatingNew && selectedConnection?.provider_key !== "csv" ? selectedConnection : undefined;
  const isInvenTree = connection?.provider_key === "inventree";
  const connectionBaseUrl = isInvenTree ? safeHttpUrl(connection.config.base_url) : "";
  const latestSourceUpdatedAt = inventorySnapshots
    .map((item) => item.source_updated_at)
    .filter(Boolean)
    .sort()
    .at(-1);
  const stale = Boolean(
    latestSourceUpdatedAt &&
    Date.now() - new Date(latestSourceUpdatedAt).getTime() > staleAfterMinutes * 60_000,
  );
  const selectedConfigWarehouses = Array.isArray(connection?.config.selected_warehouse_ids)
    ? (connection?.config.selected_warehouse_ids as string[])
    : [];
  const defaultAlertTypes: InventoryAlertRule["type"][] = [
    "LOW_STOCK",
    "CONNECTION_FAILURE",
    "STALE",
  ];
  const alertSetupComplete = defaultAlertTypes.every((type) =>
    alertRules.some((rule) => rule.type === type && rule.enabled),
  );
  useEffect(() => {
    if (!selectedConnectionId || !selectedConnection) return;
    setCreatingNew(false);
    setEditingSettings(false);
    onConnectionDraft((current) => ({
      ...current,
      providerKey: selectedConnection.provider_key === "fixture_wms" ? "fixture_wms" : "inventree",
      name: selectedConnection.name,
      baseUrl: String(selectedConnection.config.base_url || ""),
      sourceTimezone: String(selectedConnection.config.source_timezone || "Asia/Shanghai"),
      token: "",
      webhookSecret: "",
    }));
  }, [selectedConnectionId, selectedConnection?.provider_key]);
  useEffect(() => {
    onSelectedWarehouseIds(selectedConfigWarehouses);
  }, [connection?.id]);
  useEffect(() => {
    if (connection && !Array.isArray(connection.config.selected_warehouse_ids) && warehouses.length)
      onSelectedWarehouseIds(warehouses.map((warehouse) => warehouse.warehouse_id));
  }, [connection?.id, warehouses.map((warehouse) => warehouse.warehouse_id).join("|")]);
  const runScenario = async (scenario: FixtureScenario) => {
    if (scenario === "duplicate" && !lastFixtureEventId) {
      setFixtureScenarioError("请先执行一次“库存降到 8”，再验证重复事件。");
      return;
    }
    setFixtureScenarioError("");
    const eventId =
      scenario === "duplicate"
        ? lastFixtureEventId
        : ["update", "out_of_order", "recover"].includes(scenario)
          ? `demo-${scenario}-${Date.now()}`
          : undefined;
    try {
      const result = await onFixtureScenario(scenario, eventId);
      if (scenario === "update" && eventId) setLastFixtureEventId(eventId);
      setFixtureScenarioResult(
        `${fixtureScenarioLabel(scenario)}：HTTP ${result.http_status || "—"} · ${fixtureClassificationLabel(result.classification || "ACCEPTED")}`,
      );
    } catch (scenarioError) {
      setFixtureScenarioError(
        scenarioError instanceof Error ? scenarioError.message : "演示场景执行失败",
      );
    }
  };
  const startCreating = (providerKey: AutomaticInventoryProvider = "inventree") => {
    setCreatingNew(true);
    onConnectionDraft(defaultAutomaticConnectionDraft(providerKey));
  };
  return (
    <div className="automatic-inventory">
      <section className="panel automatic-connections">
        <div className="integration-panel-head">
          <div>
            <p className="eyebrow">{isInvenTree ? "InvenTree 库存连接" : "自动连接向导"}</p>
            <h2>
              {connection?.name ||
                (connectionDraft.providerKey === "inventree"
                  ? "连接 InvenTree"
                  : "连接本地演示 WMS")}
            </h2>
          </div>
          <div className="integration-panel-heading-actions">
            {connection && canManage && (
              <Button variant="secondary" disabled={Boolean(busy)} onClick={() => startCreating()}>
                <Plus />
                添加 InvenTree
              </Button>
            )}
            <Badge tone={connection?.status === "ACTIVE" ? "success" : "warning"}>
              {connection?.status === "ACTIVE" ? "已激活" : connection ? "待完成" : "未连接"}
            </Badge>
          </div>
        </div>
        {loading ? (
          <div className="integration-loading">
            <LoaderCircle className="spin" />
            读取连接…
          </div>
        ) : connections.length ? (
          <div className="automatic-connection-picker" role="tablist" aria-label="WMS 连接">
            {connections.map((item) => (
              <button
                role="tab"
                aria-selected={!creatingNew && item.id === selectedConnectionId}
                className={!creatingNew && item.id === selectedConnectionId ? "active" : ""}
                onClick={() => {
                  setCreatingNew(false);
                  onConnectionDraft((current) => ({
                    ...current,
                    providerKey: item.provider_key === "fixture_wms" ? "fixture_wms" : "inventree",
                    name: item.name,
                    baseUrl: String(item.config.base_url || ""),
                    sourceTimezone: String(item.config.source_timezone || "Asia/Shanghai"),
                    token: "",
                    webhookSecret: "",
                  }));
                  onSelect(item.id);
                }}
                key={item.id}
              >
                <Database />
                <span>
                  <strong>{item.name}</strong>
                  <small>
                    {inventoryProviderLabel(item.provider_key)} ·{" "}
                    {item.credentials_configured ? "凭据已保存" : "缺少凭据"}
                  </small>
                </span>
                <Badge tone={item.status === "ACTIVE" ? "success" : "warning"}>
                  {item.status === "ACTIVE" ? "已激活" : "待完成"}
                </Badge>
              </button>
            ))}
          </div>
        ) : null}
        {!connection && (
          <fieldset className="wms-provider-picker" disabled={!canManage || Boolean(busy)}>
            <legend>选择连接器</legend>
            <label className={connectionDraft.providerKey === "inventree" ? "selected" : ""}>
              <input
                type="radio"
                name="automatic-inventory-provider"
                value="inventree"
                checked={connectionDraft.providerKey === "inventree"}
                onChange={() => onConnectionDraft(defaultAutomaticConnectionDraft("inventree"))}
              />
              <Database />
              <span>
                <strong>InvenTree</strong>
                <small>真实 WMS；读取仓库、库位与库存快照</small>
              </span>
              <Badge tone="success">默认</Badge>
            </label>
            <label className={connectionDraft.providerKey === "fixture_wms" ? "selected" : ""}>
              <input
                type="radio"
                name="automatic-inventory-provider"
                value="fixture_wms"
                checked={connectionDraft.providerKey === "fixture_wms"}
                onChange={() => onConnectionDraft(defaultAutomaticConnectionDraft("fixture_wms"))}
              />
              <Database />
              <span>
                <strong>本地演示 WMS</strong>
                <small>仅用于开发回归和故障场景演示</small>
              </span>
            </label>
          </fieldset>
        )}
        <div className="wms-wizard-grid">
          <label>
            连接名称
            <input
              required
              value={connection?.name || connectionDraft.name}
              disabled={Boolean(connection)}
              onChange={(event) =>
                onConnectionDraft((current) => ({ ...current, name: event.target.value }))
              }
            />
          </label>
          {(isInvenTree || (!connection && connectionDraft.providerKey === "inventree")) && (
            <>
              <label>
                InvenTree 地址
                <input
                  type="url"
                  required
                  inputMode="url"
                  autoComplete="url"
                  value={connectionDraft.baseUrl}
                  disabled={Boolean(connection) && !editingSettings}
                  placeholder="http://localhost:8123"
                  onChange={(event) =>
                    onConnectionDraft((current) => ({
                      ...current,
                      baseUrl: event.target.value,
                    }))
                  }
                />
                <small>填写 InvenTree 首页地址，不需要追加 /api。</small>
              </label>
              <label>
                库存源时区
                <select
                  required
                  value={connectionDraft.sourceTimezone}
                  disabled={Boolean(connection) && !editingSettings}
                  onChange={(event) =>
                    onConnectionDraft((current) => ({
                      ...current,
                      sourceTimezone: event.target.value,
                    }))
                  }
                >
                  <option value="Asia/Shanghai">中国标准时间（Asia/Shanghai）</option>
                  <option value="Asia/Singapore">新加坡（Asia/Singapore）</option>
                  <option value="UTC">协调世界时（UTC）</option>
                  <option value="Europe/London">伦敦（Europe/London）</option>
                  <option value="America/New_York">纽约（America/New_York）</option>
                </select>
                <small>用于解释 InvenTree 返回的无时区时间。</small>
              </label>
            </>
          )}
          <label>
            {connection ? "新 API Token" : "API Token"}
            <input
              type="password"
              required={!connection}
              autoComplete="new-password"
              value={connectionDraft.token}
              placeholder={
                connection
                  ? "不会回显；填写后可更新"
                  : connectionDraft.providerKey === "inventree"
                    ? "粘贴 InvenTree API Token"
                    : "输入本地 Sandbox 演示令牌"
              }
              onChange={(event) =>
                onConnectionDraft((current) => ({ ...current, token: event.target.value }))
              }
            />
            {!connection && connectionDraft.providerKey === "fixture_wms" && (
              <small>
                演示访问令牌：<code>showra-sandbox-token</code>（仅本地 Sandbox）
              </small>
            )}
          </label>
          {(connection?.provider_key === "fixture_wms" ||
            (!connection && connectionDraft.providerKey === "fixture_wms")) && (
            <label>
              {connection ? "新 Webhook 密钥" : "Webhook 密钥"}
              <input
                type="password"
                required={!connection}
                autoComplete="new-password"
                value={connectionDraft.webhookSecret}
                placeholder="保存后立即清空，服务端永不回显"
                onChange={(event) =>
                  onConnectionDraft((current) => ({
                    ...current,
                    webhookSecret: event.target.value,
                  }))
                }
              />
              {!connection && <small>Webhook 密钥可自行设置，仅用于本地演示通知验签。</small>}
            </label>
          )}
          <div className="credential-boundary">
            <ShieldCheck />
            <span>
              <strong>凭据单向写入</strong>
              <small>页面只显示“已配置”，不会读取、复制或回显原值。</small>
            </span>
          </div>
        </div>
        <div className="wms-wizard-actions">
          {!connection ? (
            <>
              <Button disabled={!canManage || Boolean(busy)} onClick={onCreate}>
                {busy === "connection-create" ? <LoaderCircle className="spin" /> : <Plus />}
                保存连接
              </Button>
              {connections.length > 0 && (
                <Button
                  variant="secondary"
                  disabled={Boolean(busy)}
                  onClick={() => {
                    setCreatingNew(false);
                    if (selectedConnection)
                      onConnectionDraft((current) => ({
                        ...current,
                        providerKey:
                          selectedConnection.provider_key === "fixture_wms"
                            ? "fixture_wms"
                            : "inventree",
                        name: selectedConnection.name,
                        baseUrl: String(selectedConnection.config.base_url || ""),
                        sourceTimezone: String(
                          selectedConnection.config.source_timezone || "Asia/Shanghai",
                        ),
                        token: "",
                        webhookSecret: "",
                      }));
                  }}
                >
                  取消
                </Button>
              )}
            </>
          ) : (
            <>
              <Button
                variant="secondary"
                disabled={
                  !canManage ||
                  Boolean(busy) ||
                  !connectionDraft.token ||
                  (!isInvenTree && !connectionDraft.webhookSecret)
                }
                onClick={onCredentials}
              >
                {busy === "credentials" ? <LoaderCircle className="spin" /> : <ShieldCheck />}
                {isInvenTree ? "更新 Token" : "更新凭据"}
              </Button>
              <Button
                variant="secondary"
                disabled={!canManage || Boolean(busy) || editingSettings}
                onClick={onTest}
              >
                {busy === "test" ? <LoaderCircle className="spin" /> : <RefreshCw />}测试连接
              </Button>
              {isInvenTree && !editingSettings && (
                <Button
                  variant="secondary"
                  disabled={!canManage || Boolean(busy)}
                  onClick={() => setEditingSettings(true)}
                >
                  <PencilLine />
                  编辑连接设置
                </Button>
              )}
              {isInvenTree && editingSettings && (
                <>
                  <Button
                    disabled={!canManage || Boolean(busy)}
                    onClick={() =>
                      void onSettings().then((saved) => {
                        if (saved) setEditingSettings(false);
                      })
                    }
                  >
                    {busy === "settings" ? <LoaderCircle className="spin" /> : <Save />}保存设置
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={Boolean(busy)}
                    onClick={() => {
                      setEditingSettings(false);
                      onConnectionDraft((current) => ({
                        ...current,
                        baseUrl: String(connection.config.base_url || ""),
                        sourceTimezone: String(
                          connection.config.source_timezone || "Asia/Shanghai",
                        ),
                      }));
                    }}
                  >
                    取消编辑
                  </Button>
                </>
              )}
              {isInvenTree && connectionBaseUrl && (
                <a
                  className="button secondary"
                  href={connectionBaseUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <ExternalLink />
                  打开 InvenTree
                </a>
              )}
            </>
          )}
        </div>
        {connection && (
          <div className="warehouse-selector">
            <strong>选择同步仓库</strong>
            {warehouses.length ? (
              warehouses.map((warehouse) => (
                <label key={warehouse.warehouse_id}>
                  <input
                    type="checkbox"
                    disabled={!canManage || Boolean(busy)}
                    checked={selectedWarehouseIds.includes(warehouse.warehouse_id)}
                    onChange={(event) =>
                      onSelectedWarehouseIds((current) =>
                        event.target.checked
                          ? [...new Set([...current, warehouse.warehouse_id])]
                          : current.filter((id) => id !== warehouse.warehouse_id),
                      )
                    }
                  />
                  <span>
                    <strong>{warehouse.warehouse_name || warehouse.warehouse_id}</strong>
                    <small>{warehouse.locations.length} 个库位</small>
                  </span>
                </label>
              ))
            ) : (
              <span className="muted">
                {detailError
                  ? "— 仓库列表暂时无法读取，不能用上次测试时间代替。"
                  : "测试连接后显示服务端返回的仓库；暂不假设存在仓库。"}
              </span>
            )}
            {["DRAFT", "ERROR"].includes(connection.status) && (
              <Button
                disabled={
                  !canManage ||
                  Boolean(busy) ||
                  (connection.status === "DRAFT" && !connection.last_health?.healthy)
                }
                onClick={onActivate}
              >
                {busy === "activate" ? <LoaderCircle className="spin" /> : <PlayCircle />}
                {connection.status === "ERROR"
                  ? "重新测试并恢复"
                  : isInvenTree
                    ? "激活 InvenTree 连接"
                    : "激活并每 15 分钟同步"}
              </Button>
            )}
          </div>
        )}
      </section>

      {connection && (
        <>
          {detailError && (
            <p className="integration-feedback error" role="alert">
              <AlertTriangle /> {detailError} <button onClick={onRefresh}>重试刷新</button>
            </p>
          )}
          <section className="wms-health-grid" aria-label="WMS 连接健康">
            <div>
              <span>连接健康</span>
              <strong>
                {connection.status === "ERROR"
                  ? "失败"
                  : connection.last_health?.healthy
                    ? "正常"
                    : connection.last_error_code
                      ? "失败"
                      : "未测试"}
              </strong>
              <small>
                {connection.tested_at
                  ? `测试于 ${formatConnectionTime(connection.tested_at)}`
                  : "尚无测试结果"}
              </small>
            </div>
            <div>
              <span>最后成功同步</span>
              <strong>
                {connection.last_success_at
                  ? formatConnectionTime(connection.last_success_at)
                  : "—"}
              </strong>
              <small>{connection.last_success_at ? "同步任务完成时间" : "尚无成功数据"}</small>
            </div>
            <div>
              <span>库存源更新时间</span>
              <strong>
                {latestSourceUpdatedAt ? formatConnectionTime(latestSourceUpdatedAt) : "—"}
              </strong>
              <small>
                {latestSourceUpdatedAt
                  ? stale
                    ? `已超过 ${staleAfterMinutes} 分钟，库存陈旧`
                    : `按 ${staleAfterMinutes} 分钟阈值仍有效`
                  : detailError
                    ? "快照读取失败，当前新鲜度未知"
                    : "尚无库存源数据"}
              </small>
            </div>
            <div>
              <span>下次计划</span>
              <strong>
                {connection.schedule_enabled && connection.next_scheduled_at
                  ? formatConnectionTime(connection.next_scheduled_at)
                  : "—"}
              </strong>
              <small>
                {connection.schedule_enabled
                  ? `每 ${connection.schedule_interval_minutes} 分钟`
                  : isInvenTree
                    ? "手动立即同步"
                    : "计划未开启"}
              </small>
            </div>
            <div>
              <span>失败重试</span>
              <strong>
                {connection.next_retry_at ? formatConnectionTime(connection.next_retry_at) : "—"}
              </strong>
              <small>
                {(connection.last_error_code ? "连接异常，请查看技术详情" : "") ||
                  (connection.retry_count ? `已重试 ${connection.retry_count} 次` : "无待重试错误")}
              </small>
            </div>
          </section>
          <div className="wms-primary-actions">
            <Button
              disabled={!canManage || connection.status !== "ACTIVE" || Boolean(busy)}
              onClick={onSync}
            >
              {busy === "sync" ? <LoaderCircle className="spin" /> : <RefreshCw />}立即同步
            </Button>
            <Button variant="secondary" disabled={Boolean(busy)} onClick={onRefresh}>
              <RefreshCw />
              刷新运行状态
            </Button>
            {connection.status === "ACTIVE" && (
              <Button
                variant="danger"
                disabled={!canManage || Boolean(busy)}
                onClick={() => setPausePending(true)}
              >
                <PauseCircle />
                {isInvenTree ? "暂停连接" : "暂停自动同步"}
              </Button>
            )}
            {connection.status === "PAUSED" && (
              <Button disabled={!canManage || Boolean(busy)} onClick={onActivate}>
                {busy === "activate" ? <LoaderCircle className="spin" /> : <PlayCircle />}
                重新测试并恢复
              </Button>
            )}
            <small>库存数量来自最后成功快照，不表示此刻实时库存。</small>
          </div>

          <section
            className="panel inventory-snapshot-panel"
            aria-labelledby="inventory-snapshot-title"
          >
            <div className="integration-panel-head">
              <div>
                <p className="eyebrow">只读库存快照</p>
                <h2 id="inventory-snapshot-title">{isInvenTree ? "InvenTree 库存" : "WMS 库存"}</h2>
              </div>
              <Badge tone={inventorySnapshots.length ? "success" : "neutral"}>
                {inventorySnapshots.length ? `${inventorySnapshots.length} 条` : "暂无数据"}
              </Badge>
            </div>
            {inventorySnapshots.length ? (
              <div className="inventory-snapshot-table-wrap">
                <table className="inventory-snapshot-table">
                  <thead>
                    <tr>
                      <th scope="col">SKU</th>
                      <th scope="col">仓库 / 库位</th>
                      <th scope="col">在库</th>
                      <th scope="col">预留</th>
                      <th scope="col">可用</th>
                      <th scope="col">源更新时间</th>
                      <th scope="col">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {inventorySnapshots.slice(0, 50).map((snapshot) => (
                      <tr key={snapshot.id}>
                        <td data-label="SKU">
                          <strong>{snapshot.sku || snapshot.external_sku_id}</strong>
                          {snapshot.sku && snapshot.sku !== snapshot.external_sku_id && (
                            <small>外部：{snapshot.external_sku_id}</small>
                          )}
                        </td>
                        <td data-label="仓库 / 库位">
                          <strong>{snapshot.warehouse_name || snapshot.warehouse_id || "—"}</strong>
                          <small>
                            {snapshot.location_name || snapshot.location_id || "未指定库位"}
                          </small>
                        </td>
                        <td data-label="在库" className="inventory-quantity">
                          {formatInventoryQuantity(snapshot.on_hand_quantity)}
                        </td>
                        <td data-label="预留" className="inventory-quantity">
                          {formatInventoryQuantity(snapshot.reserved_quantity)}
                        </td>
                        <td data-label="可用" className="inventory-quantity inventory-available">
                          {formatInventoryQuantity(snapshot.available_quantity)}
                        </td>
                        <td data-label="源更新时间">
                          <time dateTime={snapshot.source_updated_at}>
                            {formatConnectionTime(snapshot.source_updated_at)}
                          </time>
                        </td>
                        <td data-label="状态">
                          <Badge tone={inventoryStatusTone(snapshot.inventory_status)}>
                            {inventoryStatusLabel(snapshot.inventory_status)}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {inventorySnapshots.length > 50 && (
                  <small className="inventory-snapshot-limit">
                    当前显示最新 50 条，共 {inventorySnapshots.length} 条快照。
                  </small>
                )}
              </div>
            ) : (
              <div className="integration-empty inventory-snapshot-empty">
                <PackageCheck />
                <strong>还没有库存快照</strong>
                <span>
                  {connection.status === "ACTIVE"
                    ? "点击“立即同步”读取已选仓库；同名 SKU 会自动匹配。"
                    : "先测试连接、选择仓库并激活，再执行首次同步。"}
                </span>
              </div>
            )}
          </section>

          {connection.provider_key === "fixture_wms" && (
            <section className="panel fixture-scenarios">
              <div className="integration-panel-head">
                <div>
                  <p className="eyebrow">仅本地演示仓</p>
                  <h2>演示库存变化与故障恢复</h2>
                </div>
                <Badge tone="warning">演示工具</Badge>
              </div>
              <p className="panel-description">
                这些按钮调用服务端场景接口并留下同步、Webhook 与告警记录，便于不查数据库完成验收。
              </p>
              <div className="fixture-scenario-flow">
                <div>
                  <strong>1. 库存与告警</strong>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("update")}
                  >
                    库存 100 → 8
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy) || !lastFixtureEventId}
                    onClick={() => void runScenario("duplicate")}
                  >
                    重复事件
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("out_of_order")}
                  >
                    乱序旧库存（应拒绝）
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("stale")}
                  >
                    模拟库存信息过时
                  </Button>
                </div>
                <div>
                  <strong>2. 接入异常</strong>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("bad_signature")}
                  >
                    错误签名（应拒绝）
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("rate_limited")}
                  >
                    限流
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("timeout")}
                  >
                    上游超时
                  </Button>
                </div>
                <div>
                  <strong>3. 故障恢复</strong>
                  <Button
                    variant="danger"
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => setFixtureDangerPending(true)}
                  >
                    模拟 WMS 宕机
                  </Button>
                  <Button
                    disabled={!canManage || Boolean(busy)}
                    onClick={() => void runScenario("recover")}
                  >
                    恢复连接，库存回到 20
                  </Button>
                </div>
              </div>
              {busy.startsWith("scenario-") && (
                <p className="integration-feedback" role="status">
                  <LoaderCircle className="spin" /> 服务端正在执行演示场景…
                </p>
              )}
              {fixtureScenarioResult && (
                <p className="integration-feedback success" role="status">
                  <CheckCircle2 /> {fixtureScenarioResult}
                </p>
              )}
              {fixtureScenarioError && (
                <p className="integration-feedback error" role="alert">
                  <AlertTriangle /> {fixtureScenarioError}
                </p>
              )}
            </section>
          )}

          <section className="panel wms-alert-center">
            <div className="integration-panel-head">
              <div>
                <p className="eyebrow">经营告警</p>
                <h2>低库存、连接失败与数据陈旧</h2>
              </div>
              <Button
                disabled={
                  !canManage || busy === "alerts" || alertSetupComplete || Boolean(detailError)
                }
                onClick={onCreateAlerts}
              >
                {busy === "alerts" ? <LoaderCircle className="spin" /> : <Plus />}
                {alertSetupComplete
                  ? "三条默认规则已启用"
                  : alertRules.length
                    ? "补齐并启用默认规则"
                    : "启用三条默认规则"}
              </Button>
            </div>
            <div className="alert-rule-list">
              {alertRules.map((rule) => (
                <label key={rule.id} className="toggle-row">
                  <span>
                    <strong>{rule.name}</strong>
                    <small>
                      {rule.type === "LOW_STOCK"
                        ? `可用量低于 ${rule.threshold}`
                        : rule.type === "STALE"
                          ? `超过 ${rule.stale_after_minutes} 分钟未更新`
                          : "连接测试或同步持续失败"}
                    </small>
                  </span>
                  <input
                    type="checkbox"
                    checked={rule.enabled}
                    disabled={!canManage || busy === `rule-${rule.id}`}
                    onChange={() => onToggleRule(rule)}
                  />
                </label>
              ))}
              {!alertRules.length && (
                <p className="muted">
                  {detailError
                    ? "— 告警规则暂时无法读取，刷新成功前不会重复创建。"
                    : "尚未建立告警规则；启用后由服务端真实评估和去重。"}
                </p>
              )}
            </div>
            <div className="inventory-alert-list">
              {alerts.map((alert) => (
                <article key={alert.id} className={alert.status === "RESOLVED" ? "resolved" : ""}>
                  <AlertTriangle />
                  <span>
                    <strong>
                      {alert.rule_name}
                      {alert.sku ? ` · ${alert.sku}` : ""}
                    </strong>
                    <small>
                      {alert.status === "RESOLVED"
                        ? `已恢复 ${formatConnectionTime(alert.resolved_at)}`
                        : `发现于 ${formatConnectionTime(alert.opened_at)}`}
                    </small>
                  </span>
                  <Badge tone={alert.status === "RESOLVED" ? "success" : "danger"}>
                    {alert.status === "RESOLVED"
                      ? "已恢复"
                      : alert.acknowledged_at
                        ? "已确认"
                        : "待处理"}
                  </Badge>
                  <label className="alert-assignee">
                    <span className="sr-only">负责人</span>
                    <select
                      aria-label={`${alert.rule_name}负责人`}
                      value={alert.assigned_to == null ? "" : String(alert.assigned_to)}
                      disabled={!canManage || busy === `assign-${alert.id}`}
                      onChange={(event) => onAssignAlert(alert.id, event.target.value)}
                    >
                      <option value="">未指派</option>
                      {alertAssignees.map((member) => (
                        <option value={member.id} key={member.id}>
                          {member.email}
                        </option>
                      ))}
                    </select>
                    {alert.assigned_at && (
                      <small>
                        {alert.assigned_to_email || "企业成员"} ·{" "}
                        {formatConnectionTime(alert.assigned_at)}
                      </small>
                    )}
                  </label>
                  {alert.status === "OPEN" && !alert.acknowledged_at && (
                    <Button
                      variant="secondary"
                      disabled={busy === `alert-${alert.id}`}
                      onClick={() => onAcknowledge(alert.id)}
                    >
                      确认处理
                    </Button>
                  )}
                </article>
              ))}
              {!alerts.length && (
                <p className="muted">
                  {detailError ? "— 告警记录暂时无法读取。" : "目前没有服务端返回的告警记录。"}
                </p>
              )}
            </div>
          </section>

          <div className="wms-audit-grid">
            <section className="panel">
              <PanelHead title="同步运行" />
              {syncRuns.length ? (
                syncRuns.slice(0, 8).map((run) => (
                  <div className="wms-audit-row" key={run.id}>
                    <span>
                      <strong>{run.type === "PROVIDER_PULL" ? "WMS 拉取" : run.type}</strong>
                      <small>
                        {formatConnectionTime(run.started_at)} · {run.processed_rows}/
                        {run.total_rows} 条
                      </small>
                    </span>
                    <Badge
                      tone={
                        run.status === "SUCCEEDED"
                          ? "success"
                          : run.status === "FAILED"
                            ? "danger"
                            : "info"
                      }
                    >
                      {run.status === "SUCCEEDED"
                        ? "成功"
                        : run.status === "FAILED"
                          ? "失败"
                          : run.status === "RETRYING"
                            ? "等待重试"
                            : "运行中"}
                    </Badge>
                  </div>
                ))
              ) : (
                <p className="muted">
                  {detailError
                    ? "— 同步运行暂时无法读取。"
                    : "尚无同步运行；激活后可执行首次同步。"}
                </p>
              )}
            </section>
            <section className="panel">
              <PanelHead title="未匹配商品" />
              {mappingErrors.length ? (
                mappingErrors.slice(0, 8).map((item) => (
                  <div className="wms-audit-row" key={item.id}>
                    <span>
                      <strong>{item.external_sku_id}</strong>
                      <small>
                        {item.message} · 出现 {item.occurrence_count} 次
                      </small>
                    </span>
                    <Badge tone="danger">待匹配</Badge>
                    {item.error_code === "MAPPING_NOT_FOUND" && (
                      <div className="mapping-repair">
                        <select
                          aria-label={`为外部 SKU ${item.external_sku_id} 选择 Showra SKU`}
                          value={mappingDrafts[item.id] || ""}
                          disabled={!canManage || busy === `mapping-${item.id}`}
                          onChange={(event) =>
                            setMappingDrafts((current) => ({
                              ...current,
                              [item.id]: event.target.value,
                            }))
                          }
                        >
                          <option value="">选择 Showra SKU</option>
                          {variantOptions.map((variant) => (
                            <option value={variant.id} key={variant.id}>
                              {variant.sku} · {variant.productName}
                            </option>
                          ))}
                        </select>
                        <Button
                          variant="secondary"
                          disabled={
                            !canManage || !mappingDrafts[item.id] || busy === `mapping-${item.id}`
                          }
                          onClick={() => onRepairMapping(item, mappingDrafts[item.id])}
                        >
                          {busy === `mapping-${item.id}` ? (
                            <LoaderCircle className="spin" />
                          ) : (
                            <Link2 />
                          )}
                          建立映射
                        </Button>
                      </div>
                    )}
                  </div>
                ))
              ) : (
                <p className="muted">
                  {detailError
                    ? "— 映射错误暂时无法读取。"
                    : "最后成功读取中没有未解决的映射错误。"}
                </p>
              )}
            </section>
            <section className="panel">
              <PanelHead title="库存通知记录" />
              {webhookEvents.length ? (
                webhookEvents.slice(0, 8).map((event) => (
                  <div className="wms-audit-row" key={event.id}>
                    <span>
                      <strong>{event.event_type}</strong>
                      <small>
                        {event.event_id} · {formatConnectionTime(event.received_at)}
                      </small>
                    </span>
                    <Badge
                      tone={
                        event.status === "SUCCEEDED"
                          ? "success"
                          : ["EXPIRED", "OUT_OF_ORDER"].includes(event.status)
                            ? "warning"
                            : "info"
                      }
                    >
                      {inventoryEventStatusLabel(event.status)}
                    </Badge>
                  </div>
                ))
              ) : (
                <p className="muted">
                  {detailError
                    ? "— Webhook 事件暂时无法读取。"
                    : "尚未收到 Webhook 事件；这不代表连接异常。"}
                </p>
              )}
            </section>
          </div>
          <details className="wms-technical-details">
            <summary>技术详情（供实施或排障人员查看）</summary>
            <dl>
              <div>
                <dt>连接器</dt>
                <dd>{connection.provider_key}</dd>
              </div>
              <div>
                <dt>同步位置</dt>
                <dd>{connection.cursor || "—"}</dd>
              </div>
              <div>
                <dt>错误代码</dt>
                <dd>{connection.last_error_code || "—"}</dd>
              </div>
              <div>
                <dt>能力</dt>
                <dd>{connection.capabilities.join("、") || "—"}</dd>
              </div>
            </dl>
            {webhookEvents.slice(0, 5).map((event) => (
              <code key={event.id}>
                {event.event_id} · {event.status} {event.error_code ? `· ${event.error_code}` : ""}
              </code>
            ))}
          </details>
          {pausePending && (
            <Modal
              title={isInvenTree ? "暂停 InvenTree 连接？" : "暂停 WMS 自动同步？"}
              onClose={() => setPausePending(false)}
            >
              <div className="confirm-dialog-content">
                <p>
                  {isInvenTree
                    ? "暂停后将停止该连接的手动同步入口，不再拉取新库存。最后一次成功快照仍会保留，并按陈旧规则隐藏或标注。"
                    : "暂停后将关闭每 15 分钟计划任务，不再拉取新库存。最后一次成功快照仍会保留，并按陈旧规则隐藏或标注。"}
                </p>
                <div>
                  <Button variant="secondary" onClick={() => setPausePending(false)}>
                    取消
                  </Button>
                  <Button
                    variant="danger"
                    onClick={() => {
                      setPausePending(false);
                      onPause();
                    }}
                  >
                    确认暂停
                  </Button>
                </div>
              </div>
            </Modal>
          )}
          {fixtureDangerPending && (
            <Modal title="确认模拟 WMS 宕机？" onClose={() => setFixtureDangerPending(false)}>
              <div className="confirm-dialog-content">
                <p>
                  此操作会让本地演示仓真实进入连接失败和重试流程，并可能触发“连接失败”经营告警。不会影响其他连接。
                </p>
                <div>
                  <Button variant="secondary" onClick={() => setFixtureDangerPending(false)}>
                    取消
                  </Button>
                  <Button
                    variant="danger"
                    onClick={() => {
                      setFixtureDangerPending(false);
                      void runScenario("provider_down");
                    }}
                  >
                    确认模拟故障
                  </Button>
                </div>
              </div>
            </Modal>
          )}
        </>
      )}
    </div>
  );
}

function importErrorAdvice(error: ProductImportError) {
  const field = error.field.toLowerCase();
  if (["price", "moq", "lead_time_days", "on_hand_quantity", "available_quantity"].includes(field))
    return "只填写数字，不要带货币符号、单位或文字。";
  if (field.includes("currency")) return "填写三位币种代码，例如 CNY、USD。";
  if (field.includes("json")) return "检查英文双引号、逗号和大括号是否成对。";
  if (field.includes("sku")) return "补充唯一 SKU，并确认没有重复。";
  if (field.includes("date") || field.includes("time"))
    return "使用带时区的时间，例如 2026-08-02T08:00:00+08:00。";
  return "按原因修改该单元格；不确定时可对照填写示例。";
}

function syncErrorSummary(summary: Record<string, unknown>) {
  const rows = Array.isArray(summary.rows) ? summary.rows : [];
  if (rows.length) {
    const first = rows[0] as { row?: number | string; message?: string };
    return `第 ${first.row || "?"} 行：${first.message || "数据不符合要求"}${rows.length > 1 ? `，另有 ${rows.length - 1} 个问题` : ""}`;
  }
  const message = summary.message || summary.detail;
  return typeof message === "string" ? message : "同步失败，详情已保留供排查。";
}

function formatConnectionTime(value: string | null) {
  if (!value) return "从未";
  return new Date(value).toLocaleString("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function safeHttpUrl(value: unknown) {
  if (typeof value !== "string" || !value.trim()) return "";
  try {
    const url = new URL(value.trim());
    if (
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password ||
      url.search ||
      url.hash
    )
      return "";
    return url.toString();
  } catch {
    return "";
  }
}

function defaultAutomaticConnectionDraft(
  providerKey: AutomaticInventoryProvider,
): AutomaticConnectionDraft {
  return providerKey === "inventree"
    ? {
        providerKey,
        name: "InvenTree 库存",
        baseUrl: "http://localhost:8123",
        sourceTimezone: "Asia/Shanghai",
        token: "",
        webhookSecret: "",
      }
    : {
        providerKey,
        name: "本地演示仓自动库存",
        baseUrl: "",
        sourceTimezone: "Asia/Shanghai",
        token: "",
        webhookSecret: "",
      };
}

function inventoryProviderLabel(value: string) {
  return (
    {
      inventree: "InvenTree",
      fixture_wms: "本地演示 WMS",
      csv: "CSV",
    }[value] || value
  );
}

function formatInventoryQuantity(value: string) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return value || "—";
  return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 4 }).format(parsed);
}

function inventoryStatusLabel(value: string) {
  return (
    {
      IN_STOCK: "有货",
      LOW_STOCK: "低库存",
      OUT_OF_STOCK: "缺货",
      BACKORDER: "可预订",
      UNKNOWN: "未知",
    }[value] || value
  );
}

function inventoryStatusTone(value: string): "success" | "warning" | "danger" | "neutral" {
  if (value === "IN_STOCK") return "success";
  if (["LOW_STOCK", "BACKORDER"].includes(value)) return "warning";
  if (value === "OUT_OF_STOCK") return "danger";
  return "neutral";
}

function fixtureScenarioLabel(scenario: FixtureScenario) {
  return {
    update: "库存降到 8",
    duplicate: "重复事件",
    out_of_order: "乱序旧库存",
    bad_signature: "错误签名",
    rate_limited: "接口限流",
    timeout: "上游超时",
    stale: "库存信息过时",
    provider_down: "WMS 宕机",
    recover: "WMS 恢复并补货到 20",
  }[scenario];
}

function fixtureClassificationLabel(value: string) {
  return (
    {
      ACCEPTED: "已接受，等待后台处理",
      DUPLICATE: "已识别为重复，不会重复写入",
      OUT_OF_ORDER: "已拒绝旧数据，当前库存不回退",
      BAD_SIGNATURE: "已拒绝错误签名",
      RATE_LIMITED: "已触发限流并返回重试时间",
      UPSTREAM_TIMEOUT: "已模拟上游超时",
      STALE: "已暂停自动同步并标记为过时",
      PROVIDER_DOWN: "故障任务已建立，将进入真实重试流程",
    }[value] || value
  );
}

function inventoryEventStatusLabel(value: string) {
  return (
    {
      QUEUED: "等待处理",
      PROCESSING: "处理中",
      SUCCEEDED: "已处理",
      FAILED: "处理失败",
      DUPLICATE: "重复已忽略",
      EXPIRED: "已过期",
      OUT_OF_ORDER: "旧数据已拒绝",
    }[value] || "需查看"
  );
}

function channelConnectionStatusLabel(value: string) {
  return (
    { DRAFT: "待测试", ACTIVE: "已激活", PAUSED: "已暂停", ERROR: "连接异常" }[value] || "状态未知"
  );
}

function channelPublicationStatusLabel(value: string) {
  return (
    {
      DRAFT: "草稿",
      PUBLISHING: "发布中",
      PUBLISHED: "已发布",
      UPDATE_PENDING: "等待更新",
      OUTDATED: "内容已变化",
      REVIEW_PENDING: "渠道审核中",
      UNPUBLISHING: "撤回中",
      UNPUBLISHED: "已撤回",
      FAILED: "失败",
    }[value] || "状态未知"
  );
}

function channelRunStatusLabel(value: string) {
  return (
    {
      PENDING: "等待执行",
      RUNNING: "执行中",
      SUCCEEDED: "成功",
      RETRYING: "等待重试",
      REVIEW_PENDING: "等待渠道审核",
      FAILED: "失败",
    }[value] || "状态未知"
  );
}

function channelCallbackStatusLabel(value: string) {
  return (
    {
      RECEIVED: "已收到",
      PROCESSING: "处理中",
      PROCESSED: "已处理",
      IGNORED: "已忽略",
      FAILED: "失败",
    }[value] || "状态未知"
  );
}

function dateWithin(value: string | undefined, from: string, to: string) {
  if (!from && !to) return true;
  if (!value) return false;
  const date = value.slice(0, 10);
  return (!from || date >= from) && (!to || date <= to);
}

function shareSourceLabel(value?: string) {
  return (
    {
      DIRECT: "直接联系",
      EMAIL: "邮件",
      WHATSAPP: "WhatsApp",
      WECHAT: "微信",
      TRADE_SHOW: "展会",
      PARTNER: "合作伙伴",
      OTHER: "其他",
    }[value || "DIRECT"] ||
    value ||
    "直接联系"
  );
}

export function SettingsPage() {
  const ctx = useShowra();
  const canManage = canAdministerOrganization(ctx.organization?.role);
  const org = ctx.organization;
  const [tab, setTab] = useState("企业资料");
  const [draft, setDraft] = useState({
    name: "",
    brand_name: "",
    description: "",
    default_language: "zh-CN",
    default_currency: "USD",
    contact_settings: {} as Record<string, unknown>,
    business_defaults: {} as Record<string, unknown>,
    notification_preferences: {} as Record<string, unknown>,
    privacy_settings: {} as Record<string, unknown>,
  });
  const [logs, setLogs] = useState<
    Array<{
      id: string;
      action: string;
      actor_email?: string;
      created_at: string;
      entity_type: string;
    }>
  >([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (org)
      setDraft({
        name: org.name,
        brand_name: org.brand_name || "",
        description: org.description || "",
        default_language: org.default_language || "zh-CN",
        default_currency: org.default_currency || "USD",
        contact_settings: org.contact_settings || {},
        business_defaults: org.business_defaults || {},
        notification_preferences: org.notification_preferences || {},
        privacy_settings: org.privacy_settings || {},
      });
  }, [org?.id]);
  useEffect(() => {
    if (tab === "审计日志")
      void ctx
        .api<typeof logs>("/audit-logs")
        .then(setLogs)
        .catch(() => setLogs([]));
  }, [tab]);
  const save = async () => {
    if (!org) return;
    setBusy(true);
    setMessage("");
    try {
      await ctx.api(`/organizations/${org.id}`, {
        method: "PATCH",
        body: JSON.stringify(draft),
      });
      await ctx.refresh();
      setMessage("企业设置已保存");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "保存失败");
    } finally {
      setBusy(false);
    }
  };
  const tabs = [
    "企业资料",
    "品牌样式",
    "成员与角色",
    "联系方式",
    "业务默认值",
    "通知偏好",
    "隐私与追踪",
    "审计日志",
  ];
  return (
    <>
      <PageHeader
        eyebrow="企业设置"
        title={org?.name || "企业设置"}
        description="管理企业资料、成员权限与买家体验默认值。"
        actions={
          canManage ? (
            <Button disabled={busy} onClick={() => void save()}>
              <Save /> 保存更改
            </Button>
          ) : undefined
        }
      />
      {message && (
        <p className={message.includes("失败") ? "form-error" : "insight"} role="status">
          {message}
        </p>
      )}
      <div className="settings-layout">
        <aside className="panel settings-nav">
          {tabs.map((t) => (
            <button className={tab === t ? "active" : ""} onClick={() => setTab(t)} key={t}>
              {t}
              <ChevronRight />
            </button>
          ))}
        </aside>
        <section className="panel settings-main content-switch" key={tab}>
          <p className="eyebrow">{tab}</p>
          <h2>{tab}</h2>
          {tab === "成员与角色" ? (
            <MemberSettings />
          ) : tab === "通知偏好" || tab === "隐私与追踪" ? (
            <ToggleSettings
              privacy={tab.includes("隐私")}
              values={
                tab.includes("隐私") ? draft.privacy_settings : draft.notification_preferences
              }
              onChange={(values) =>
                setDraft((current) => ({
                  ...current,
                  [tab.includes("隐私") ? "privacy_settings" : "notification_preferences"]: values,
                }))
              }
            />
          ) : tab === "审计日志" ? (
            <div className="timeline">
              {logs.map((log) => (
                <div key={log.id}>
                  <i />
                  <span>
                    <strong>{log.action}</strong>
                    <small>
                      {log.actor_email || "系统"} · {log.entity_type} ·{" "}
                      {new Date(log.created_at).toLocaleString("zh-CN")}
                    </small>
                  </span>
                </div>
              ))}
            </div>
          ) : (
            <SettingsForm
              tab={tab}
              draft={draft}
              onChange={(key, value) => setDraft((current) => ({ ...current, [key]: value }))}
            />
          )}
        </section>
      </div>
    </>
  );
}
function SettingsForm({
  tab,
  draft,
  onChange,
}: {
  tab: string;
  draft: {
    name: string;
    brand_name: string;
    description: string;
    default_language: string;
    default_currency: string;
    contact_settings: Record<string, unknown>;
    business_defaults: Record<string, unknown>;
  };
  onChange: (key: string, value: unknown) => void;
}) {
  return (
    <div className="editor-form">
      <label>
        企业名称
        <input value={draft.name} onChange={(event) => onChange("name", event.target.value)} />
      </label>
      <label>
        英文名称
        <input
          value={draft.brand_name}
          onChange={(event) => onChange("brand_name", event.target.value)}
        />
      </label>
      <label className="wide">
        企业简介
        <textarea
          value={draft.description}
          onChange={(event) => onChange("description", event.target.value)}
        />
      </label>
      <div className="readonly-setting">
        <strong>所在国家 / 地区</strong>
        <span>当前企业资料接口尚未提供该字段，暂不在这里保存，避免误以为已经生效。</span>
      </div>
      <label>
        默认语言
        <select
          value={draft.default_language}
          onChange={(event) => onChange("default_language", event.target.value)}
        >
          <option value="zh-CN">简体中文</option>
          <option value="en">English</option>
        </select>
      </label>
      <label className="wide">
        {tab}说明
        <input
          value={String(
            (tab === "联系方式" ? draft.contact_settings : draft.business_defaults).note || "",
          )}
          onChange={(event) =>
            onChange(tab === "联系方式" ? "contact_settings" : "business_defaults", {
              ...(tab === "联系方式" ? draft.contact_settings : draft.business_defaults),
              note: event.target.value,
            })
          }
        />
      </label>
    </div>
  );
}
function MemberSettings() {
  const ctx = useShowra();
  const [busy, setBusy] = useState(false);
  const roleNames: Record<string, string> = {
    OWNER: "所有者",
    ADMIN: "管理员",
    SALES: "销售",
    EDITOR: "采集与编辑",
    PLATFORM_OPERATOR: "平台运营",
  };
  const invite = async () => {
    const email = window.prompt("请输入成员邮箱");
    if (!email || !ctx.organization) return;
    const role = window.prompt("请输入角色：ADMIN / SALES / EDITOR / VIEWER", "SALES") || "SALES";
    setBusy(true);
    try {
      await ctx.api(`/organizations/${ctx.organization.id}/members`, {
        method: "POST",
        idempotencyKey: idempotencyKey("member"),
        body: JSON.stringify({ email, role }),
      });
      await ctx.refresh();
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="member-list">
      {ctx.members.map((member) => (
        <div key={String(member.id)}>
          <span className="avatar">
            {String(member.email || "?")
              .slice(0, 1)
              .toUpperCase()}
          </span>
          <span>
            <strong>{String(member.email)}</strong>
            <small>{member.is_active ? "已启用" : "已停用"}</small>
          </span>
          <Badge>{roleNames[String(member.role)] || String(member.role)}</Badge>
          <MoreHorizontal />
        </div>
      ))}
      <Button variant="secondary" disabled={busy} onClick={() => void invite()}>
        <Plus /> 邀请成员
      </Button>
    </div>
  );
}
function ToggleSettings({
  privacy,
  values,
  onChange,
}: {
  privacy: boolean;
  values: Record<string, unknown>;
  onChange: (values: Record<string, unknown>) => void;
}) {
  const items = privacy
    ? [
        ["anonymous_analytics", "允许匿名访问统计"],
        ["session_linking", "询价提交后关联会话行为"],
        ["targeted_noindex", "客户专属页面默认禁止索引"],
        ["attachment_scan", "附件自动执行安全扫描"],
      ]
    : [
        ["new_inquiry", "新询价实时通知"],
        ["high_intent", "高意向线索通知"],
        ["job_failure", "任务最终失败通知"],
        ["weekly_summary", "每周页面表现摘要"],
      ];
  return (
    <div className="settings-list">
      {items.map(([key, label]) => (
        <label key={key}>
          <span>
            <strong>{label}</strong>
            <small>适用于企业内所有新建页面</small>
          </span>
          <input
            type="checkbox"
            checked={values[key] !== false}
            onChange={(event) => onChange({ ...values, [key]: event.target.checked })}
          />
        </label>
      ))}
    </div>
  );
}

export function ExceptionsPage() {
  const ctx = useShowra();
  const [query, setQuery] = useState("");
  const [tenant, setTenant] = useState("");
  const failedRuns = ctx.modelRuns.filter((run) => run.schema_valid === false);
  const normalizedQuery = query.trim().toLowerCase();
  const tenantOptions = Array.from(
    new Map(
      failedRuns.map((run) => [
        run.organization_id,
        run.organization_name || run.organization_id.slice(0, 8),
      ]),
    ),
  );
  const runs = failedRuns.filter(
    (run) =>
      (!tenant || run.organization_id === tenant) &&
      `${run.id} ${run.organization_name || run.organization_id} ${run.logical_task}`
        .toLowerCase()
        .includes(normalizedQuery),
  );
  return (
    <>
      <PageHeader
        eyebrow="PLATFORM OPERATIONS"
        title="异常任务队列"
        description="处理超过重试次数、Schema 校验失败与内容安全异常的模型任务。"
        actions={
          <>
            <Button variant="secondary" onClick={() => void ctx.refresh()}>
              <RefreshCw /> 刷新
            </Button>
          </>
        }
      />
      <div className="operator-alert">
        <AlertTriangle />
        <span>
          <strong>{failedRuns.length} 个任务需要平台人工介入</strong>
          <small>任何跨租户查看与重试操作都会记录审计日志。</small>
        </span>
      </div>
      <div className="metric-grid four">
        <Metric label="运行总数" value={String(ctx.modelRuns.length)} />
        <Metric label="Schema 异常" value={String(failedRuns.length)} />
        <Metric
          label="区域数"
          value={String(new Set(ctx.modelRuns.map((run) => run.region)).size)}
        />
        <Metric label="关联任务" value={String(ctx.modelRuns.filter((run) => run.job_id).length)} />
      </div>
      <section className="panel table-panel">
        <div className="filterbar">
          <div className="searchbox">
            <Search />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索运行 ID、组织或任务"
            />
          </div>
          <select
            value={tenant}
            onChange={(event) => setTenant(event.target.value)}
            aria-label="按租户筛选"
          >
            <option value="">所有租户</option>
            {tenantOptions.map(([id, name]) => (
              <option value={id} key={id}>
                {name}
              </option>
            ))}
          </select>
        </div>
        <Table>
          <thead>
            <tr>
              <th>运行</th>
              <th>租户 / 产品</th>
              <th>模型与任务</th>
              <th>异常</th>
              <th>重试</th>
              <th>发生时间</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.id} onClick={() => navigate(`/ops/runs/${run.id}`)}>
                <td>
                  <strong>{run.id.slice(0, 8)}</strong>
                </td>
                <td>
                  {run.organization_name || run.organization_id.slice(0, 8)} · {run.logical_task}
                </td>
                <td>
                  {run.model_id} · {run.provider}
                </td>
                <td>
                  <Badge>Schema 校验失败</Badge>
                </td>
                <td>{run.job_id ? "可重试" : "无关联任务"}</td>
                <td>{new Date(run.created_at).toLocaleString("zh-CN")}</td>
                <td>
                  <ChevronRight />
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      </section>
    </>
  );
}

export function ModelRunPage() {
  const ctx = useShowra();
  const listRun = ctx.modelRuns.find((item) => item.id === currentPathId());
  const [run, setRun] = useState(listRun);
  const [reason, setReason] = useState("排查模型运行异常并恢复任务");
  const [message, setMessage] = useState("");
  const [raw, setRaw] = useState(false);
  const [payloadTab, setPayloadTab] = useState<"output" | "input" | "validation">("output");
  useEffect(() => {
    if (!listRun) return;
    void ctx
      .api<RawRun>(`/operator/model-runs/${listRun.id}`, {
        organizationId: null,
        headers: { "X-Operator-Reason": reason },
      })
      .then(setRun)
      .catch((error) => setMessage(error instanceof Error ? error.message : "运行详情加载失败"));
  }, [listRun?.id]);
  if (!run)
    return (
      <EmptyState
        title="未找到模型运行"
        description="运行记录不存在，或当前账号没有平台权限。"
        action={<Button onClick={() => navigate("/ops/exceptions")}>返回异常队列</Button>}
      />
    );
  const retry = async () => {
    if (!run.job_id) return;
    try {
      await ctx.api(`/jobs/${run.job_id}/retry`, {
        method: "POST",
        organizationId: run.organization_id,
        body: "{}",
      });
      setMessage("关联任务已重新进入队列");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "重试失败");
    }
  };
  return (
    <>
      <div className="crumbs">
        <Link to="/ops/exceptions">
          <ArrowLeft /> 异常任务队列
        </Link>
        <ChevronRight /> {run.id.slice(0, 8)}
      </div>
      <PageHeader
        eyebrow="MODEL RUN"
        title={`${run.id.slice(0, 8)} · ${run.logical_task}`}
        description={`组织 ${run.organization_id} · 任务 ${run.job_id || "无关联任务"}`}
        actions={
          <>
            <Button variant="secondary" disabled={!run.job_id} onClick={() => void retry()}>
              <RotateCcw /> 使用原配置重试
            </Button>
          </>
        }
      />
      {message && (
        <p className="insight" role="status">
          {message}
        </p>
      )}
      <div className="run-meta">
        <Badge>
          {run.schema_valid === false
            ? "Schema 校验失败"
            : run.schema_valid === true
              ? "校验通过"
              : "等待校验"}
        </Badge>
        <span>模型：{run.model_id}</span>
        <span>区域：{run.region}</span>
        <span>总耗时：{(run.latency_ms / 1000).toFixed(2)} 秒</span>
        <span>成本：US${Number(run.estimated_cost).toFixed(4)}</span>
      </div>
      <div className="run-layout">
        <section className="panel run-flow">
          <PanelHead title="运行链路" />
          <div className="flow-steps">
            {[
              ["1", "输入校验", "已完成"],
              ["2", "模型调用", "已完成"],
              [
                "3",
                "结构化解析",
                run.schema_valid === false
                  ? "失败"
                  : run.schema_valid === true
                    ? "已完成"
                    : "未记录",
              ],
              ["4", "质量门禁", run.schema_valid === true ? "已完成" : "未执行"],
            ].map((x, i) => (
              <div
                className={
                  i < 2 || (run.schema_valid === true && i < 4)
                    ? "passed"
                    : run.schema_valid === false && i === 2
                      ? "failed"
                      : ""
                }
                key={x[0]}
              >
                <span>
                  {i < 2 || (run.schema_valid === true && i < 4) ? (
                    <Check />
                  ) : run.schema_valid === false && i === 2 ? (
                    <XCircle />
                  ) : (
                    x[0]
                  )}
                </span>
                <strong>{x[1]}</strong>
                <small>{x[2]}</small>
              </div>
            ))}
          </div>
        </section>
        <section className="panel">
          <PanelHead title="失败摘要" />
          <div className="error-box">
            <code>
              {run.schema_valid === false ? "SCHEMA_VALIDATION_ERROR" : "MODEL_RUN_RESULT"}
            </code>
            <strong>{run.logical_task}</strong>
            <p>
              {run.schema_valid === false
                ? "模型输出未通过结构化 Schema 校验，请检查原始响应和解析结果。"
                : "模型输出已通过校验。"}
            </p>
          </div>
          <dl className="run-details">
            <dt>尝试次数</dt>
            <dd>
              {run.job_attempt == null
                ? "未关联任务"
                : `${run.job_attempt} / ${run.job_max_attempts}`}
            </dd>
            <dt>Prompt 版本</dt>
            <dd>{run.prompt_version}</dd>
            <dt>路由策略</dt>
            <dd>{run.provider}</dd>
            <dt>Trace ID</dt>
            <dd>{String(run.request_metadata.trace_id || run.id)}</dd>
          </dl>
        </section>
        <section className="panel payload-panel">
          <PanelHead
            title="输入与输出"
            action={
              <button className="text-button" onClick={() => setRaw(!raw)}>
                {raw ? "结构化" : "查看原始 JSON"}
              </button>
            }
          />
          <div className="code-tabs">
            {[
              ["output", "输出"],
              ["input", "输入"],
              ["validation", "校验结果"],
            ].map(([value, label]) => (
              <button
                key={value}
                className={payloadTab === value ? "active" : ""}
                onClick={() => setPayloadTab(value as typeof payloadTab)}
              >
                {label}
              </button>
            ))}
          </div>
          <pre className="content-switch" key={`${payloadTab}:${raw ? "raw" : "structured"}`}>
            {JSON.stringify(
              payloadTab === "input"
                ? run.request_metadata
                : payloadTab === "validation"
                  ? {
                      schema_valid: run.schema_valid,
                      result:
                        run.schema_valid === false
                          ? "Schema 校验失败"
                          : run.schema_valid === true
                            ? "Schema 校验通过"
                            : "未记录 Schema 校验结果",
                    }
                  : raw
                    ? run.raw_response
                    : run.parsed_response,
              null,
              2,
            )}
          </pre>
        </section>
        <aside className="panel audit-panel">
          <PanelHead title="安全与审计" />
          <div className="audit-warning">
            <ShieldAlert />
            <p>你正在查看租户级模型输入。操作理由与访问范围将被记录。</p>
          </div>
          <label>
            操作理由
            <textarea value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <Button
            variant="secondary"
            onClick={() =>
              void ctx
                .api(`/operator/model-runs/${run.id}`, {
                  organizationId: null,
                  headers: { "X-Operator-Reason": reason },
                })
                .then(() => setMessage("访问理由已记录"))
            }
          >
            记录理由
          </Button>
          <div className="timeline">
            <div>
              <i />
              <span>
                <strong>模型运行已创建</strong>
                <small>{new Date(run.created_at).toLocaleString("zh-CN")}</small>
              </span>
            </div>
            <div>
              <i />
              <span>
                <strong>
                  {run.schema_valid === false
                    ? "Schema 校验失败"
                    : run.schema_valid === true
                      ? "Schema 校验通过"
                      : "未记录 Schema 校验结果"}
                </strong>
                <small>{run.job_id ? `关联任务 ${run.job_id.slice(0, 8)}` : "无关联任务"}</small>
              </span>
            </div>
          </div>
        </aside>
      </div>
    </>
  );
}

export function CostsPage() {
  const ctx = useShowra();
  const data = (ctx.costs || {}) as {
    summary?: {
      estimated_cost?: number;
      actual_cost?: number;
      avg_latency_ms?: number;
      total_runs?: number;
      successful_runs?: number;
    };
    organizations?: Array<{
      organization_id: string;
      organization__name: string;
      runs: number;
      estimated_cost: number;
      input_tokens: number;
      output_tokens: number;
    }>;
  };
  const summary = data.summary || {};
  const organizations = data.organizations || [];
  const successRate = summary.total_runs
    ? ((Number(summary.successful_runs || 0) / summary.total_runs) * 100).toFixed(1)
    : "0.0";
  return (
    <>
      <PageHeader
        eyebrow="PLATFORM OPERATIONS"
        title="成本与模型配置"
        description="监控组织级用量、模型路由状态和功能开关。"
        actions={
          <Button
            variant="secondary"
            onClick={() => {
              const blob = new Blob([JSON.stringify(data, null, 2)], {
                type: "application/json",
              });
              const url = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = url;
              a.download = "showra-model-costs.json";
              a.click();
              URL.revokeObjectURL(url);
            }}
          >
            <Download /> 导出成本报表
          </Button>
        }
      />
      <div className="metric-grid four">
        <Metric label="累计模型成本" value={`$${Number(summary.estimated_cost || 0).toFixed(3)}`} />
        <Metric
          label="平均运行成本"
          value={`$${summary.total_runs ? Number(summary.estimated_cost || 0) / summary.total_runs : 0}`.slice(
            0,
            8,
          )}
        />
        <Metric label="模型成功率" value={`${successRate}%`} />
        <Metric
          label="平均耗时"
          value={`${Math.round(Number(summary.avg_latency_ms || 0))} ms`}
          change={`跨 ${organizations.length} 个组织`}
        />
      </div>
      <div className="cost-layout">
        <section className="panel wide">
          <PanelHead title="组织预估成本对比" />
          <div className="bar-chart">
            {organizations.slice(0, 12).map((org, i) => {
              const max = Math.max(
                ...organizations.map((item) => Number(item.estimated_cost || 0)),
                1,
              );
              const value = Number(org.estimated_cost || 0);
              return (
                <i
                  key={org.organization_id || i}
                  style={{ height: `${Math.max(8, (value / max) * 100)}%` }}
                >
                  <span>${value.toFixed(2)}</span>
                </i>
              );
            })}
          </div>
        </section>
        <section className="panel">
          <PanelHead title="预算状态" />
          <div className="budget-ring">
            <strong>{summary.total_runs || 0}</strong>
            <span>模型运行</span>
          </div>
          <p className="center muted">实际成本 ${Number(summary.actual_cost || 0).toFixed(3)}</p>
        </section>
        <section className="panel wide">
          <PanelHead title="组织用量" action={<Badge>实时汇总</Badge>} />
          <Table>
            <thead>
              <tr>
                <th>组织</th>
                <th>运行数</th>
                <th>预估成本</th>
                <th>输入 Token</th>
                <th>输出 Token</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {organizations.map((org) => (
                <tr key={org.organization_id}>
                  <td>
                    <strong>{org.organization__name}</strong>
                  </td>
                  <td>{org.runs}</td>
                  <td>${Number(org.estimated_cost || 0).toFixed(3)}</td>
                  <td>{org.input_tokens || 0}</td>
                  <td>{org.output_tokens || 0}</td>
                  <td>
                    <Badge>正常</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        </section>
        <section className="panel">
          <PanelHead title="模型配置" />
          <EmptyState
            title="暂未开放在线配置"
            description="当前模型路由由服务端环境配置管理，此页面仅展示真实运行与成本数据。"
          />
        </section>
      </div>
    </>
  );
}

export function NotFound() {
  return (
    <EmptyState
      title="页面不存在"
      description="这个地址可能已变更，或你没有访问权限。"
      action={<Button onClick={() => navigate("/")}>返回概览</Button>}
    />
  );
}

function PanelHead({ title, action }: { title: string; action?: ReactNode }) {
  return (
    <header className="panel-head">
      <h2>{title}</h2>
      {action}
    </header>
  );
}
function Table({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={`table-wrap ${className}`}>
      <table>{children}</table>
    </div>
  );
}
function AssetPreview({
  asset,
  compact = false,
}: {
  asset?: RawProduct["assets"][number];
  compact?: boolean;
}) {
  const [url, setUrl] = useState("");
  const [loadFailed, setLoadFailed] = useState(false);
  const isModel = asset?.mime_type === "model/gltf-binary";
  useEffect(() => {
    let active = true;
    let objectUrl = "";
    setUrl("");
    setLoadFailed(false);
    if (
      !asset ||
      (!asset.mime_type.startsWith("image/") && asset.mime_type !== "model/gltf-binary")
    )
      return;
    if (asset.mime_type === "model/gltf-binary") void import("@google/model-viewer");
    void assetBlob(asset.id)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => setLoadFailed(true));
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [asset?.id]);
  if (!url || (isModel && loadFailed))
    return (
      <span className={compact ? "asset-empty compact" : "asset-empty"}>
        {isModel ? <RotateCcw /> : <FileImage />}
        {!compact && (
          <small>
            {loadFailed ? "素材加载失败，可下载后查看" : asset ? "正在准备预览" : "暂无产品图片"}
          </small>
        )}
      </span>
    );
  if (isModel)
    return createElement("model-viewer", {
      src: url,
      "camera-controls": true,
      "interaction-prompt": "none",
      alt: "可旋转产品 3D 模型",
      class: compact ? "authenticated-model compact" : "authenticated-model",
      onError: () => setLoadFailed(true),
    });
  return (
    <img
      className={compact ? "asset-image compact" : "asset-image"}
      src={url}
      alt={asset?.storage_key.split("/").pop() || "产品素材"}
    />
  );
}
function ProductThumb({ tone, asset }: { tone: string; asset?: RawProduct["assets"][number] }) {
  if (asset)
    return (
      <span className="product-thumb actual">
        <AssetPreview asset={asset} compact />
      </span>
    );
  return (
    <span className={`product-thumb ${tone} empty`}>
      <FileImage />
    </span>
  );
}
function ProductIllustration() {
  return (
    <div className="lamp">
      <i className="panel-top" />
      <i className="arm" />
      <i className="light-head" />
      <i className="pole" />
      <i className="base" />
    </div>
  );
}
function Metric({ label, value, change }: { label: string; value: string; change?: string }) {
  return (
    <article className="metric-static">
      <span>{label}</span>
      <strong>{value}</strong>
      {change && <small>{change}</small>}
    </article>
  );
}
function EditableField({
  reviewId,
  reviewReason,
  label,
  value,
  status,
  busy,
  allowUnknown,
  wide,
  readOnly,
  onChange,
  onStatus,
}: {
  reviewId?: string;
  reviewReason?: string;
  label: string;
  value: string;
  status: string;
  busy?: boolean;
  allowUnknown?: boolean;
  wide?: boolean;
  readOnly?: boolean;
  onChange?: (value: string) => void;
  onStatus?: (status: "confirmed" | "unknown") => void;
}) {
  return (
    <label className={`field ${wide ? "wide" : ""}`} id={reviewId}>
      <span>{label}</span>
      <div>
        <input
          value={value}
          readOnly={readOnly}
          onChange={(event) => onChange?.(event.target.value)}
        />
        {onStatus &&
          (status === "confirmed" ? (
            <CheckCircle2 className="confirmed" />
          ) : (
            <AlertTriangle className="needs-review" />
          ))}
      </div>
      {onStatus && (
        <div className="field-review-actions">
          {status === "confirmed" ? (
            <span className="field-confirmed-state">
              <CheckCircle2 /> 已确认
            </span>
          ) : status === "unknown" ? (
            <span className="field-unknown-state">
              <Check /> 已标为未知
            </span>
          ) : (
            <>
              <button
                type="button"
                disabled={!value.trim() || busy}
                onClick={() => onStatus("confirmed")}
              >
                <Check /> {busy ? "处理中…" : "确认此项"}
              </button>
              {allowUnknown && (
                <button type="button" disabled={busy} onClick={() => onStatus("unknown")}>
                  标为未知
                </button>
              )}
            </>
          )}
        </div>
      )}
      {reviewReason && (
        <small className="review-reason" role="status">
          <AlertTriangle /> {reviewReason}
        </small>
      )}
    </label>
  );
}
function InfoBlock({ title, value, note }: { title: string; value: string; note: string }) {
  return (
    <article>
      <span>{title}</span>
      <strong>{value}</strong>
      <small>{note}</small>
    </article>
  );
}
function ScoreBar({ label, value }: { label: string; value: number }) {
  return (
    <div className="score-bar">
      <span>
        {label}
        <b>{value}</b>
      </span>
      <i>
        <b style={{ width: `${value}%` }} />
      </i>
    </div>
  );
}
