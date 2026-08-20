export interface GrowthAuthTokens {
  access: string;
  refresh: string;
}

export interface GrowthOrganization {
  id: string;
  name: string;
  slug: string;
  type: "SUPPLIER" | "CUSTOMER" | "PLATFORM";
  status: "ACTIVE" | "SUSPENDED";
  created_at: string;
  updated_at: string;
}

export interface GrowthMembership {
  id: string;
  organization_id: string;
  user_id: number | string;
  email: string;
  role: string;
  is_active: boolean;
}

export interface GrowthOrganizationContext {
  organization: GrowthOrganization;
  membership: GrowthMembership;
}

interface GrowthErrorEnvelope {
  code?: unknown;
  message?: unknown;
  details?: unknown;
  request_id?: unknown;
}

export class GrowthApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;
  readonly requestId: string | null;

  constructor(
    message: string,
    {
      status,
      code,
      details = null,
      requestId = null,
    }: { status: number; code: string; details?: unknown; requestId?: string | null },
  ) {
    super(message);
    this.name = "GrowthApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

export type GrowthHttpMethod = "GET" | "POST" | "PATCH";

export interface GrowthRequestOptions {
  method?: GrowthHttpMethod;
  body?: unknown;
  signal?: AbortSignal;
  authentication?: "include" | "omit";
  organization?: "required" | "omit";
  idempotencyKey?: string;
  ifMatch?: number;
  retryUnauthorized?: boolean;
}

const apiBaseUrl = import.meta.env.VITE_GROWTH_API_BASE_URL ?? "/api/v1/growth";
const configuredOrganizationId = (
  import.meta.env.VITE_GROWTH_ORGANIZATION_ID as string | undefined
)?.trim();
const authStorageKey = "showra.growth.auth.v1";
const organizationStorageKey = "showra.growth.organization.v1";

let refreshPromise: Promise<GrowthAuthTokens | null> | null = null;
const authenticationExpiredListeners = new Set<() => void>();

function sessionStorageOrNull(): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function readStoredTokens(): GrowthAuthTokens | null {
  const storage = sessionStorageOrNull();
  if (!storage) return null;
  const raw = storage.getItem(authStorageKey);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<GrowthAuthTokens>;
    if (typeof parsed.access !== "string" || typeof parsed.refresh !== "string") return null;
    if (!parsed.access || !parsed.refresh) return null;
    return { access: parsed.access, refresh: parsed.refresh };
  } catch {
    storage.removeItem(authStorageKey);
    return null;
  }
}

function storedOrganizationId(): string | null {
  const stored = sessionStorageOrNull()?.getItem(organizationStorageKey)?.trim();
  return stored || configuredOrganizationId || null;
}

function writeStoredTokens(tokens: GrowthAuthTokens): void {
  sessionStorageOrNull()?.setItem(authStorageKey, JSON.stringify(tokens));
}

function notifyAuthenticationExpired(): void {
  authenticationExpiredListeners.forEach((listener) => listener());
}

export function getGrowthSessionSnapshot(): {
  authenticated: boolean;
  organizationId: string | null;
} {
  return {
    authenticated: readStoredTokens() !== null,
    organizationId: storedOrganizationId(),
  };
}

export function setGrowthOrganization(organizationId: string): void {
  const normalized = organizationId.trim();
  if (!normalized) {
    throw new GrowthApiError("必须选择一个供应商组织。", {
      status: 0,
      code: "organization_context_required",
    });
  }
  sessionStorageOrNull()?.setItem(organizationStorageKey, normalized);
}

export function clearGrowthSession(): void {
  const storage = sessionStorageOrNull();
  storage?.removeItem(authStorageKey);
  storage?.removeItem(organizationStorageKey);
}

export function onGrowthAuthenticationExpired(listener: () => void): () => void {
  authenticationExpiredListeners.add(listener);
  return () => authenticationExpiredListeners.delete(listener);
}

function responseHint(status: number): string {
  if (status === 401) return "登录已失效，请重新登录。";
  if (status === 403) return "当前账号或组织角色无权访问此资源。";
  if (status === 404) return "资源不存在、已被组织隔离，或该接口尚未部署。";
  if (status === 409) return "资源状态已经变化，请刷新后重试。";
  if (status === 412) return "草案版本已经变化，请重新读取后再提交。";
  return "请稍后重试。";
}

async function responsePayload(response: Response): Promise<unknown> {
  if (response.status === 204) return null;
  const contentType = response.headers.get("Content-Type") ?? "";
  try {
    return contentType.includes("json") ? await response.json() : await response.text();
  } catch {
    return null;
  }
}

async function errorFromResponse(response: Response): Promise<GrowthApiError> {
  const payload = (await responsePayload(response)) as GrowthErrorEnvelope | string | null;
  const envelope = payload && typeof payload === "object" ? payload : null;
  const serverMessage = envelope && typeof envelope.message === "string" ? envelope.message : null;
  const code =
    envelope && typeof envelope.code === "string" ? envelope.code : `http_${response.status}`;
  const requestId =
    envelope && typeof envelope.request_id === "string"
      ? envelope.request_id
      : response.headers.get("X-Request-ID");
  const message = serverMessage
    ? `${serverMessage} ${responseHint(response.status)}`
    : `Growth API 请求失败（HTTP ${response.status}）。${responseHint(response.status)}`;
  return new GrowthApiError(message, {
    status: response.status,
    code,
    details: envelope?.details ?? payload,
    requestId,
  });
}

async function requestRefreshedTokens(): Promise<GrowthAuthTokens | null> {
  const current = readStoredTokens();
  if (!current?.refresh) return null;
  try {
    const response = await fetch(`${apiBaseUrl}/auth/refresh`, {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ refresh: current.refresh }),
    });
    if (!response.ok) {
      clearGrowthSession();
      notifyAuthenticationExpired();
      return null;
    }
    const payload = (await response.json()) as Partial<GrowthAuthTokens>;
    if (typeof payload.access !== "string" || !payload.access) {
      clearGrowthSession();
      notifyAuthenticationExpired();
      return null;
    }
    const next = {
      access: payload.access,
      refresh:
        typeof payload.refresh === "string" && payload.refresh ? payload.refresh : current.refresh,
    };
    writeStoredTokens(next);
    return next;
  } catch {
    clearGrowthSession();
    notifyAuthenticationExpired();
    return null;
  }
}

async function refreshStoredTokensOnce(): Promise<GrowthAuthTokens | null> {
  if (!refreshPromise) {
    refreshPromise = requestRefreshedTokens().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

export async function growthApiRequest<T>(
  path: string,
  options: GrowthRequestOptions = {},
): Promise<T> {
  const method = options.method ?? "GET";
  const authentication = options.authentication ?? "include";
  const organization = options.organization ?? "required";
  const headers = new Headers({ Accept: "application/json" });
  const tokens = readStoredTokens();
  if (authentication === "include" && tokens?.access) {
    headers.set("Authorization", `Bearer ${tokens.access}`);
  }
  if (organization === "required") {
    const organizationId = storedOrganizationId();
    if (!organizationId) {
      throw new GrowthApiError("尚未选择供应商组织，未发送请求。", {
        status: 0,
        code: "organization_context_required",
      });
    }
    headers.set("X-Organization-ID", organizationId);
  }
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  if (options.idempotencyKey) headers.set("Idempotency-Key", options.idempotencyKey);
  if (options.ifMatch !== undefined) headers.set("If-Match", `"${options.ifMatch}"`);

  const response = await fetch(`${apiBaseUrl}${path}`, {
    method,
    credentials: "same-origin",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    signal: options.signal,
  });
  if (response.ok) return (await responsePayload(response)) as T;

  const canRefresh =
    response.status === 401 &&
    authentication === "include" &&
    options.retryUnauthorized !== false &&
    Boolean(tokens?.refresh);
  if (canRefresh) {
    const refreshed = await refreshStoredTokensOnce();
    if (refreshed) {
      return growthApiRequest<T>(path, { ...options, retryUnauthorized: false });
    }
    throw new GrowthApiError("登录已失效，请重新登录后继续。", {
      status: 401,
      code: "authentication_expired",
    });
  }
  throw await errorFromResponse(response);
}

export async function growthApiStream(
  path: string,
  signal?: AbortSignal,
): Promise<Response> {
  const headers = new Headers({ Accept: "text/event-stream" });
  const tokens = readStoredTokens();
  if (tokens?.access) headers.set("Authorization", `Bearer ${tokens.access}`);
  const organizationId = storedOrganizationId();
  if (!organizationId) {
    throw new GrowthApiError("尚未选择供应商组织，未发送请求。", {
      status: 0,
      code: "organization_context_required",
    });
  }
  headers.set("X-Organization-ID", organizationId);
  const response = await fetch(`${apiBaseUrl}${path}`, {
    method: "GET",
    credentials: "same-origin",
    headers,
    signal,
  });
  if (!response.ok) throw await errorFromResponse(response);
  return response;
}

export async function loginGrowth(
  username: string,
  password: string,
  signal?: AbortSignal,
): Promise<GrowthAuthTokens> {
  clearGrowthSession();
  const tokens = await growthApiRequest<GrowthAuthTokens>("/auth/token", {
    method: "POST",
    body: { username, password },
    signal,
    authentication: "omit",
    organization: "omit",
    retryUnauthorized: false,
  });
  if (!tokens.access || !tokens.refresh) {
    throw new GrowthApiError("登录响应缺少访问凭据。", {
      status: 502,
      code: "authentication_response_invalid",
    });
  }
  writeStoredTokens(tokens);
  return tokens;
}

export async function getGrowthOrganizations(signal?: AbortSignal): Promise<GrowthOrganization[]> {
  return growthApiRequest<GrowthOrganization[]>("/organizations", {
    signal,
    organization: "omit",
  });
}

export async function getGrowthOrganizationContext(
  signal?: AbortSignal,
): Promise<GrowthOrganizationContext> {
  return growthApiRequest<GrowthOrganizationContext>("/context", { signal });
}

export async function postGrowthCommand<T>(
  path: string,
  {
    body = {},
    idempotencyKey,
    signal,
  }: { body?: unknown; idempotencyKey: string; signal?: AbortSignal },
): Promise<T> {
  const normalizedIdempotencyKey = idempotencyKey.trim();
  if (!normalizedIdempotencyKey) {
    throw new GrowthApiError("命令缺少 Idempotency-Key，未发送请求。", {
      status: 0,
      code: "idempotency_key_required",
    });
  }
  return growthApiRequest<T>(path, {
    method: "POST",
    body,
    idempotencyKey: normalizedIdempotencyKey,
    signal,
  });
}

export async function patchGrowthDraft<T>(
  path: string,
  { body, version, signal }: { body: unknown; version: number; signal?: AbortSignal },
): Promise<T> {
  if (!Number.isInteger(version) || version < 1) {
    throw new GrowthApiError("草案版本无效，未发送请求。", {
      status: 0,
      code: "if_match_invalid",
    });
  }
  return growthApiRequest<T>(path, {
    method: "PATCH",
    body,
    ifMatch: version,
    signal,
  });
}
