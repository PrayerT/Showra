import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "/api/v1";
const ACCESS_KEY = "showra_access_token";
const REFRESH_KEY = "showra_refresh_token";
const ORG_KEY = "showra_organization_id";

export type Organization = {
  id: string;
  name: string;
  slug: string;
  brand_name?: string;
  role?: string;
  description?: string;
  default_language?: string;
  default_currency?: string;
  brand_settings?: Record<string, unknown>;
  contact_settings?: Record<string, unknown>;
  business_defaults?: Record<string, unknown>;
  notification_preferences?: Record<string, unknown>;
  privacy_settings?: Record<string, unknown>;
};
export type Me = {
  id: string;
  username: string;
  email: string;
  organizations: Organization[];
};
export type RawProduct = {
  id: string;
  capture_profile: "FAST" | "QUALITY";
  status: string;
  category_id: string | null;
  category: RawCategory | null;
  category_confidence: number | null;
  category_source: string;
  name: FactField<string>;
  model_number: FactField<string>;
  description: FactField<string>;
  completeness: Record<string, unknown>;
  commercial_terms: Record<string, unknown>;
  certifications: string[];
  selling_points: string[];
  published_at?: string;
  attributes: Array<{
    id: string;
    key: string;
    display_name: string;
    value: unknown;
    unit: string;
    confirmation_status: string;
    confidence: number;
    source_type: string;
    evidence_ids: string[];
    visibility: string;
    value_status: "PROCESSING" | "PRESENT" | "MISSING" | "NOT_APPLICABLE" | "FAILED";
    attribute_definition: string | null;
  }>;
  variants: Array<
    Record<string, unknown> & {
      id: string;
      sku: string;
      attribute_values: Array<{
        id: string;
        value: unknown;
        unit: string;
        value_status: string;
        attribute_definition: AttributeDefinition;
      }>;
    }
  >;
  evidences: Array<
    Record<string, unknown> & {
      id: string;
      raw_text: string;
      type: string;
      source_asset_id?: string | null;
      created_by?: string;
      created_at?: string;
    }
  >;
  assets: Array<
    Record<string, unknown> & {
      id: string;
      type: string;
      qa_status: string;
      generated: boolean;
      mime_type: string;
      storage_key: string;
      created_at: string;
      quality_level?: string;
      public_visibility?: string;
    }
  >;
  localizations: Array<{
    id: string;
    language: "zh-CN" | "en";
    name: string;
    description: string;
    selling_points: string[];
    status: "DRAFT" | "APPROVED" | "PUBLISHED";
    reviewed_by_email?: string | null;
    reviewed_at?: string | null;
    published_by_email?: string | null;
    published_at?: string | null;
    generation_status?: "NONE" | "NEEDS_REVIEW" | "FAILED" | "SUCCEEDED";
    generation_error_code?: string;
    generation_failed_at?: string | null;
    terminology_sources?: {
      provider?: string;
      model?: string;
      glossary?: Record<string, string>;
      protected_terms?: string[];
      [key: string]: unknown;
    };
    created_at: string;
    updated_at: string;
  }>;
  updated_at: string;
  created_at: string;
  schema_state: ProductSchemaState | null;
  customer_ready?: boolean;
  customer_ready_reasons?: string[];
};
export type RawCategory = {
  id: string;
  parent_id: string | null;
  key: string;
  display_name: string;
  schema_version: number;
  status: string;
  created_at: string;
  updated_at: string;
};
export type AttributeDefinition = {
  id: string;
  key: string;
  display_name: string;
  scope: "PRODUCT" | "VARIANT";
  data_type: "TEXT" | "NUMBER" | "BOOLEAN" | "ENUM" | "MULTI_ENUM" | "DATE";
  canonical_unit: string;
  aliases: string[];
  enum_options: unknown[];
  status: string;
};
export type ProductSchemaState = {
  id: string;
  category_id: string | null;
  applied_schema_version: number;
  target_schema_version: number;
  status: "CURRENT" | "QUEUED" | "PROCESSING" | "PARTIAL" | "FAILED";
  last_enriched_at: string | null;
  last_error_code: string;
  created_at: string;
  updated_at: string;
};
export type DynamicColumn = {
  attribute_definition_id: string;
  key: string;
  display_name: string;
  scope: "PRODUCT" | "VARIANT";
  data_type: string;
  unit: string;
  required: boolean;
  filterable: boolean;
  visible: boolean;
  position: number;
  width: number;
  frozen: boolean;
};
export type ProductTableSchema = {
  category_id: string | null;
  schema_version: number;
  fixed_columns: Array<{ key: string; display_name: string; frozen: boolean }>;
  dynamic_columns: DynamicColumn[];
};
export type FactField<T> = {
  value: T | null;
  source_type: string;
  evidence_ids: string[];
  confidence: number;
  confirmation_status: string;
};
export type RawPage = {
  id: string;
  name: string;
  type: string;
  status: string;
  public_slug?: string;
  language: string;
  currency: string;
  configuration: Record<string, unknown>;
  response_hours?: number;
  product_count: number;
  page_products: Array<{ id: string; product: RawProduct; position: number }>;
  share_links: Array<{
    id: string;
    token: string;
    label: string;
    recipient_name: string;
    access_url: string;
    campaign?: string;
    source?: string;
    owner_id?: number | null;
    owner_email?: string | null;
    is_active?: boolean;
    expires_at?: string | null;
  }>;
  created_at?: string;
  published_at?: string | null;
  expires_at?: string | null;
  updated_at: string;
};
export type RawInquiry = {
  id: string;
  page?: string | null;
  share_link?: string | null;
  number: string;
  status: string;
  intent_score: number;
  signal_summary: Record<string, unknown>;
  accepted_quote?: {
    quote_id: string;
    number: string;
    version: number;
    total_amount: string;
    currency: string;
    accepted_at: string;
    snapshot_hash: string;
  } | null;
  contact: {
    id: string;
    name: string;
    company: string;
    country: string;
    email: string;
    phone: string;
  };
  items: Array<{
    id: string;
    product: RawProduct;
    quantity: number;
    variant_selection: Record<string, unknown>;
    sample_requested: boolean;
  }>;
  notes: Array<{
    id: string;
    body: string;
    author_email: string;
    created_at: string;
  }>;
  destination: string;
  requirements: string;
  trade_terms: string;
  target_delivery?: string;
  assigned_to_email?: string;
  first_response_due_at: string | null;
  acknowledged_at: string | null;
  last_contacted_at: string | null;
  next_follow_up_at: string | null;
  closed_at: string | null;
  lost_reason: string;
  activities: Array<{
    id: string;
    channel: "EMAIL" | "PHONE" | "WHATSAPP" | "OTHER";
    result: string;
    note: string;
    contacted_at: string;
    next_follow_up_at: string | null;
    actor_email?: string;
    created_at?: string;
  }>;
  created_at: string;
  updated_at: string;
};
export type RawJob = {
  id: string;
  logical_task: string;
  status: string;
  attempt: number;
  max_attempts: number;
  output_payload?: Record<string, unknown>;
  last_error_code: string;
  progress?: number;
  progress_message?: string;
  provider_task_id?: string;
  failure_type?: string;
  retryable?: boolean;
  created_at: string;
  updated_at: string;
};
export type RawRun = {
  id: string;
  organization_id: string;
  organization_name?: string;
  job_id?: string;
  job_attempt?: number;
  job_max_attempts?: number;
  job_status?: string;
  logical_task: string;
  provider: string;
  model_id: string;
  region: string;
  prompt_version: string;
  schema_valid: boolean | null;
  latency_ms: number;
  estimated_cost: number;
  created_at: string;
  request_metadata: Record<string, unknown>;
  raw_response: unknown;
  parsed_response: unknown;
  usage: Record<string, number>;
};

type RequestOptions = RequestInit & {
  organizationId?: string | null;
  idempotencyKey?: string;
};

export type PersonalAgentRegistration = {
  email: string;
  password: string;
  companyName: string;
  firstName?: string;
  lastName?: string;
};

export class ApiError extends Error {
  status: number;
  payload: Record<string, unknown>;

  constructor(message: string, status: number, payload: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !(options.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  const token = localStorage.getItem(ACCESS_KEY);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const org =
    options.organizationId === undefined ? localStorage.getItem(ORG_KEY) : options.organizationId;
  if (org) headers.set("X-Organization-ID", org);
  if (options.idempotencyKey) headers.set("Idempotency-Key", options.idempotencyKey);
  let response = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (response.status === 401 && localStorage.getItem(REFRESH_KEY) && !path.startsWith("/auth/")) {
    const refresh = await fetch(`${API_BASE}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh: localStorage.getItem(REFRESH_KEY) }),
    });
    if (refresh.ok) {
      const data = await refresh.json();
      localStorage.setItem(ACCESS_KEY, data.access);
      headers.set("Authorization", `Bearer ${data.access}`);
      response = await fetch(`${API_BASE}${path}`, { ...options, headers });
    }
  }
  if (!response.ok) {
    const error = await response.json().catch(() => ({ message: `HTTP ${response.status}` }));
    const rowErrors = Array.isArray(error?.details?.rows)
      ? error.details.rows
          .slice(0, 3)
          .map(
            (item: { row?: number; message?: string }) =>
              `第 ${item.row || "?"} 行：${item.message || "数据无效"}`,
          )
          .join("；")
      : "";
    const blockingFields = Array.isArray(error?.details?.blocking_fields || error?.blocking_fields)
      ? (error?.details?.blocking_fields || error?.blocking_fields).map(String).join("；")
      : "";
    const fieldError =
      error?.details && typeof error.details === "object"
        ? Object.values(error.details)
            .flat()
            .find((item) => typeof item === "string")
        : "";
    throw new ApiError(
      blockingFields ||
        rowErrors ||
        String(fieldError || error.message || error.detail || `HTTP ${response.status}`),
      response.status,
      error && typeof error === "object" ? error : {},
    );
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export async function registerPersonalAgent(input: PersonalAgentRegistration) {
  return request<{
    provider: "personal_agent";
    subject: string;
    email: string;
    organization: { id: string; name: string; slug: string; role: string };
    sender_status: "RESERVED";
    authorization_status: "PENDING";
  }>("/auth/register", {
    method: "POST",
    organizationId: null,
    body: JSON.stringify({
      email: input.email,
      password: input.password,
      company_name: input.companyName,
      first_name: input.firstName || "",
      last_name: input.lastName || "",
    }),
  });
}

type ContextValue = {
  booting: boolean;
  authenticated: boolean;
  error: string;
  me: Me | null;
  organizations: Organization[];
  organization: Organization | null;
  products: RawProduct[];
  categories: RawCategory[];
  pages: RawPage[];
  inquiries: RawInquiry[];
  inquiriesError: string;
  jobs: RawJob[];
  members: Array<Record<string, unknown>>;
  notifications: Array<Record<string, unknown>>;
  modelRuns: RawRun[];
  costs: Record<string, unknown> | null;
  login: (email: string, password: string) => Promise<Me>;
  selectOrganization: (id: string) => Promise<void>;
  logout: () => void;
  refresh: () => Promise<void>;
  api: <T>(path: string, options?: RequestOptions) => Promise<T>;
};
const ShowraContext = createContext<ContextValue | null>(null);

export function ShowraProvider({ children }: { children: ReactNode }) {
  const [booting, setBooting] = useState(true);
  const [error, setError] = useState("");
  const [me, setMe] = useState<Me | null>(null);
  const [organization, setOrganization] = useState<Organization | null>(null);
  const [products, setProducts] = useState<RawProduct[]>([]);
  const [categories, setCategories] = useState<RawCategory[]>([]);
  const [pages, setPages] = useState<RawPage[]>([]);
  const [inquiries, setInquiries] = useState<RawInquiry[]>([]);
  const [inquiriesError, setInquiriesError] = useState("");
  const activeOrganizationId = useRef<string | null>(null);
  const [jobs, setJobs] = useState<RawJob[]>([]);
  const [members, setMembers] = useState<Array<Record<string, unknown>>>([]);
  const [notifications, setNotifications] = useState<Array<Record<string, unknown>>>([]);
  const [modelRuns, setModelRuns] = useState<RawRun[]>([]);
  const [costs, setCosts] = useState<Record<string, unknown> | null>(null);
  const loadOrganization = useCallback(
    async (orgId: string, currentMe?: Me) => {
      const sameOrganization = activeOrganizationId.current === orgId;
      if (!sameOrganization) {
        activeOrganizationId.current = orgId;
        setInquiries([]);
        setInquiriesError("");
      }
      localStorage.setItem(ORG_KEY, orgId);
      const profile = (currentMe || me)?.organizations.find((o) => o.id === orgId) || null;
      const canLoadInquiries = ["OWNER", "ADMIN", "SALES"].includes(profile?.role || "");
      setOrganization(profile);
      const results = await Promise.allSettled([
        request<Organization>(`/organizations/${orgId}`, {
          organizationId: orgId,
        }),
        request<RawProduct[]>("/products", { organizationId: orgId }),
        request<RawCategory[]>("/categories", { organizationId: orgId }),
        request<RawPage[]>("/pages", { organizationId: orgId }),
        canLoadInquiries
          ? request<RawInquiry[]>("/inquiries", { organizationId: orgId })
          : Promise.resolve([] as RawInquiry[]),
        request<RawJob[]>("/jobs", { organizationId: orgId }),
        request<Array<Record<string, unknown>>>(`/organizations/${orgId}/members`, {
          organizationId: orgId,
        }),
        request<Array<Record<string, unknown>>>("/notifications", {
          organizationId: orgId,
        }),
      ]);
      const values = results.map((r) => (r.status === "fulfilled" ? r.value : []));
      if (results[0].status === "fulfilled")
        setOrganization({ ...results[0].value, role: profile?.role });
      setProducts(values[1] as RawProduct[]);
      setCategories(values[2] as RawCategory[]);
      setPages(values[3] as RawPage[]);
      if (activeOrganizationId.current === orgId) {
        if (results[4].status === "fulfilled") {
          setInquiries(results[4].value);
          setInquiriesError("");
        } else {
          if (!sameOrganization) setInquiries([]);
          setInquiriesError(
            results[4].reason instanceof Error
              ? results[4].reason.message
              : "询价加载失败，请重新尝试。",
          );
        }
      }
      setJobs(values[5] as RawJob[]);
      setMembers(values[6] as Array<Record<string, unknown>>);
      setNotifications(values[7] as Array<Record<string, unknown>>);
      if (profile?.role === "PLATFORM_OPERATOR") {
        const ops = await Promise.allSettled([
          request<RawRun[]>("/operator/model-runs", { organizationId: null }),
          request<Record<string, unknown>>("/operator/costs", {
            organizationId: null,
          }),
        ]);
        if (ops[0].status === "fulfilled") setModelRuns(ops[0].value);
        if (ops[1].status === "fulfilled") setCosts(ops[1].value);
      }
    },
    [me],
  );
  const refresh = useCallback(async () => {
    const orgId = localStorage.getItem(ORG_KEY);
    if (orgId) await loadOrganization(orgId);
  }, [loadOrganization]);
  useEffect(() => {
    void (async () => {
      try {
        if (!localStorage.getItem(ACCESS_KEY)) {
          setBooting(false);
          return;
        }
        const current = await request<Me>("/me", { organizationId: null });
        setMe(current);
        const stored = localStorage.getItem(ORG_KEY);
        const org = current.organizations.find((o) => o.id === stored) || current.organizations[0];
        if (org) await loadOrganization(org.id, current);
      } catch (e) {
        localStorage.removeItem(ACCESS_KEY);
        localStorage.removeItem(REFRESH_KEY);
        setError(e instanceof Error ? e.message : "登录状态失效");
      } finally {
        setBooting(false);
      }
    })();
  }, []);
  const login = async (email: string, password: string) => {
    setError("");
    const tokens = await request<{ access: string; refresh: string }>("/auth/login", {
      method: "POST",
      organizationId: null,
      body: JSON.stringify({ email, password }),
    });
    localStorage.setItem(ACCESS_KEY, tokens.access);
    localStorage.setItem(REFRESH_KEY, tokens.refresh);
    const current = await request<Me>("/me", { organizationId: null });
    setMe(current);
    return current;
  };
  const selectOrganization = async (id: string) => {
    setBooting(true);
    try {
      await loadOrganization(id);
    } finally {
      setBooting(false);
    }
  };
  const logout = () => {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
    localStorage.removeItem(ORG_KEY);
    setMe(null);
    setOrganization(null);
    setProducts([]);
    setCategories([]);
    setPages([]);
    setInquiries([]);
    setInquiriesError("");
    activeOrganizationId.current = null;
    setJobs([]);
  };
  const api = async <T,>(path: string, options?: RequestOptions) => {
    const value = await request<T>(path, options);
    return value;
  };
  const value = useMemo(
    () => ({
      booting,
      authenticated: !!me,
      error,
      me,
      organizations: me?.organizations || [],
      organization,
      products,
      categories,
      pages,
      inquiries,
      inquiriesError,
      jobs,
      members,
      notifications,
      modelRuns,
      costs,
      login,
      selectOrganization,
      logout,
      refresh,
      api,
    }),
    [
      booting,
      error,
      me,
      organization,
      products,
      categories,
      pages,
      inquiries,
      inquiriesError,
      jobs,
      members,
      notifications,
      modelRuns,
      costs,
      refresh,
    ],
  );
  return <ShowraContext.Provider value={value}>{children}</ShowraContext.Provider>;
}

export function useShowra() {
  const value = useContext(ShowraContext);
  if (!value) throw new Error("ShowraProvider missing");
  return value;
}
export function idempotencyKey(prefix: string) {
  return `${prefix}-${browserUuid()}`;
}

function browserUuid() {
  const browserCrypto = globalThis.crypto;
  if (typeof browserCrypto?.randomUUID === "function") return browserCrypto.randomUUID();
  if (typeof browserCrypto?.getRandomValues === "function") {
    const bytes = browserCrypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0"));
    return `${hex.slice(0, 4).join("")}-${hex.slice(4, 6).join("")}-${hex.slice(6, 8).join("")}-${hex.slice(8, 10).join("")}-${hex.slice(10).join("")}`;
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export async function assetBlob(assetId: string) {
  const headers = new Headers();
  const token = localStorage.getItem(ACCESS_KEY);
  const organization = localStorage.getItem(ORG_KEY);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (organization) headers.set("X-Organization-ID", organization);
  const response = await fetch(`${API_BASE}/assets/${assetId}/content`, {
    headers,
  });
  if (!response.ok) throw new Error(`素材读取失败（HTTP ${response.status}）`);
  return response.blob();
}

export async function downloadApiFile(path: string, filename: string, options: RequestInit = {}) {
  const headers = new Headers();
  const token = localStorage.getItem(ACCESS_KEY);
  const organization = localStorage.getItem(ORG_KEY);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (organization) headers.set("X-Organization-ID", organization);
  new Headers(options.headers).forEach((value, key) => headers.set(key, value));
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (!response.ok && !response.headers.get("content-type")?.includes("text/csv"))
    throw new Error(`导出失败（HTTP ${response.status}）`);
  const blob = await response.blob();
  const href = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(href);
}
