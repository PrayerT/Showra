"use client";

import { usePathname, useRouter } from "next/navigation";
import { createElement, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { CLIENT_API_BASE, type PublicPage, type PublicProduct } from "./public-api";
import { clearPageGrant, loadPageGrant, savePageGrant } from "./page-access";
import {
  GrowthLanding,
  allowsPublicInteractionTracking,
  resolveGrowthLanding,
} from "./growth-landing";
import {
  ArrowLeft,
  ArrowRight,
  AlertTriangle,
  BadgeCheck,
  Box,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  CircleHelp,
  Clock3,
  Download,
  FileBadge,
  Filter,
  Globe2,
  Heart,
  Info,
  Layers3,
  LoaderCircle,
  LockKeyhole,
  Mail,
  MapPin,
  Menu,
  Minus,
  PackageCheck,
  Plus,
  Rotate3D,
  Search,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Truck,
  X,
} from "lucide-react";

type Product = {
  id: string;
  name: string;
  model: string;
  category: string;
  price: string | null;
  moq: string | null;
  lead: string | null;
  tone: string;
  power: string;
  protection: string;
  material: string;
  description: string;
  source: PublicProduct;
  demo: boolean;
};

function isCustomerDisplayImage(asset: PublicProduct["assets"][number]) {
  return (
    asset.type !== "ORIGINAL_IMAGE" &&
    asset.public_visibility === "PUBLIC" &&
    asset.mime_type.startsWith("image/") &&
    asset.qa_status === "PASSED"
  );
}

export function resolveShowroomRoutePath(pathname: string, basePath: string) {
  const normalizedPathname = pathname || "/";
  const normalizedBasePath = basePath === "/" ? "" : basePath.replace(/\/+$/, "");
  if (!normalizedBasePath) return normalizedPathname;
  if (normalizedPathname === normalizedBasePath) return "/";
  if (normalizedPathname.startsWith(`${normalizedBasePath}/`)) {
    return normalizedPathname.slice(normalizedBasePath.length) || "/";
  }
  return normalizedPathname;
}

export function scopeShowroomNavigationTarget(target: string, basePath: string, targeted: boolean) {
  if (!targeted || !target.startsWith("/") || target.startsWith("//")) return target;
  const normalizedBasePath = basePath === "/" ? "" : basePath.replace(/\/+$/, "");
  if (
    !normalizedBasePath ||
    target === normalizedBasePath ||
    target.startsWith(`${normalizedBasePath}/`) ||
    target.startsWith(`${normalizedBasePath}?`) ||
    target.startsWith(`${normalizedBasePath}#`)
  ) {
    return target;
  }
  return `${normalizedBasePath}${target}`;
}

export function shouldShowGeneratedAssetLabel(
  asset: PublicProduct["assets"][number] | undefined,
  page: PublicPage | undefined,
) {
  return Boolean(asset?.generated && page?.access.ai_labels_visible !== false);
}

export function isCuratedCatalogPage(page: PublicPage | undefined) {
  return Boolean(
    page?.type === "TARGETED" && page.products.length > 1 && page.products.length <= 6,
  );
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

function tx(language: string, zh: string, en: string) {
  return language === "en" ? en : zh;
}
const localeFor = (language: string) => (language === "en" ? "en-US" : "zh-CN");
const formatNumber = (value: number, language: string) =>
  new Intl.NumberFormat(localeFor(language)).format(value);
const formatDate = (value: string, language: string, withTime = false) => {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return tx(language, "待确认", "To be confirmed");
  return withTime
    ? date.toLocaleString(localeFor(language))
    : date.toLocaleDateString(localeFor(language));
};
type CartChoice = {
  variant_id?: string;
  variant_selection: Record<string, unknown>;
  sample_requested: boolean;
};
let products: Product[] = [];
let showroomBasePath = "/p/jiaguang";
let currentPublicPage: PublicPage | undefined;
let currentPageAccessToken = "";
let invalidateCurrentPageAccess = () => {};
const sharedPublicAssetUrls = new Map<string, Promise<string>>();
const publicAssetRequestUrl = (assetId: string) => {
  return `${CLIENT_API_BASE}/public/assets/${assetId}/content`;
};
async function publicAssetBlob(assetId: string) {
  const response = await fetch(publicAssetRequestUrl(assetId), {
    headers: currentPageAccessToken ? { "X-Page-Access-Token": currentPageAccessToken } : {},
  });
  if ([401, 410].includes(response.status)) {
    invalidateCurrentPageAccess();
    throw new Error("页面访问授权已失效");
  }
  if (!response.ok) throw new Error("素材暂时无法读取");
  return response.blob();
}
function cachedPublicAssetUrl(assetId: string) {
  const key = `${currentPublicPage?.id || "public"}:${assetId}`;
  const cached = sharedPublicAssetUrls.get(key);
  if (cached) return cached;
  const request = publicAssetBlob(assetId)
    .then((blob) => URL.createObjectURL(blob))
    .catch((error) => {
      sharedPublicAssetUrls.delete(key);
      throw error;
    });
  sharedPublicAssetUrls.set(key, request);
  return request;
}
function usePublicAssetUrl(assetId?: string) {
  const directUrl =
    assetId && !currentPublicPage?.share_token ? publicAssetRequestUrl(assetId) : "";
  const [url, setUrl] = useState(directUrl);
  useEffect(() => {
    setUrl(directUrl);
    if (!assetId || directUrl || !currentPageAccessToken) return;
    let active = true;
    void cachedPublicAssetUrl(assetId)
      .then((objectUrl) => {
        if (active) setUrl(objectUrl);
      })
      .catch(() => setUrl(""));
    return () => {
      active = false;
    };
  }, [assetId, currentPageAccessToken, directUrl]);
  return url;
}
function PublicModelViewer({
  assetId,
  fallback,
  language,
}: {
  assetId: string;
  fallback: ReactNode;
  language: string;
}) {
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [orbit, setOrbit] = useState(0);
  useEffect(() => {
    if (typeof WebGLRenderingContext === "undefined") {
      setError(tx(language, "当前设备不支持 3D 查看", "This device does not support 3D viewing"));
      return;
    }
    let active = true;
    let objectUrl = "";
    void Promise.all([import("@google/model-viewer"), publicAssetBlob(assetId)])
      .then(([, blob]) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => {
        if (active) setError(tx(language, "3D 模型加载失败", "The 3D model could not be loaded"));
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [assetId, language]);
  if (error)
    return (
      <div className="model-fallback automatic" role="alert">
        <div className="model-fallback-image">{fallback}</div>
        <span>
          <Rotate3D /> {error}
          {tx(language, "，已自动显示静态图片。", ". A static image is now shown automatically.")}
        </span>
      </div>
    );
  if (!url)
    return (
      <div className="model-loading" role="status">
        <LoaderCircle className="spin" />{" "}
        {tx(language, "正在安全加载 3D 模型…", "Loading the 3D model securely…")}
      </div>
    );
  return (
    <div className="public-model-stage">
      {createElement("model-viewer", {
        src: url,
        "camera-controls": true,
        "interaction-prompt": "none",
        "camera-orbit": `${orbit}deg 75deg auto`,
        alt: tx(language, "可拖动旋转的产品 3D 模型", "Interactive rotatable 3D product model"),
        class: "public-model-viewer",
        tabIndex: 0,
        role: "img",
        "aria-label": tx(
          language,
          "产品 3D 模型。拖动或使用左右方向键旋转",
          "Product 3D model. Drag or use left and right arrow keys to rotate",
        ),
        "aria-keyshortcuts": "ArrowLeft ArrowRight Home",
        onKeyDown: (event: KeyboardEvent) => {
          if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            setOrbit((value) => value + (event.key === "ArrowLeft" ? -15 : 15));
          }
          if (event.key === "Home") {
            event.preventDefault();
            setOrbit(0);
          }
        },
        onError: () =>
          setError(tx(language, "3D 模型解析失败", "The 3D model could not be parsed")),
      })}
      <small className="model-help">
        {tx(
          language,
          "单指拖动旋转；双指缩放；键盘左右键旋转，Home 复位。",
          "Drag to rotate, pinch to zoom, or use arrow keys; Home resets the view.",
        )}
      </small>
    </div>
  );
}
const supplierName = (language?: string) =>
  currentPublicPage?.organization.brand_name ||
  currentPublicPage?.organization.name ||
  tx(language || currentPublicPage?.language || "zh-CN", "供应商", "Supplier");
const supplierEmail = () =>
  String(
    currentPublicPage?.organization.contact_settings.sales_email ||
      currentPublicPage?.organization.contact_settings.email ||
      "",
  );
const trustItems = () => {
  const value = currentPublicPage?.configuration.trust_items;
  return Array.isArray(value) ? value.map(String).slice(0, 3) : [];
};
const scopedStorageKey = (name: string, scope: string) => `${name}:${scope}`;
const positiveNumber = (value: unknown) => {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : undefined;
};
const responseTimePromise = (language = "zh-CN") => {
  const hours = positiveNumber(
    currentPublicPage?.response_hours ?? currentPublicPage?.configuration.response_hours,
  );
  if (hours)
    return hours < 24
      ? tx(language, `预计 ${hours} 小时内回复`, `Expected reply within ${hours} hours`)
      : tx(
          language,
          `预计约 ${Math.ceil(hours / 24)} 天内回复`,
          `Expected reply in about ${Math.ceil(hours / 24)} days`,
        );
  return String(
    currentPublicPage?.configuration.response_promise ||
      tx(language, "供应商会尽快处理并回复", "The supplier will reply as soon as possible"),
  );
};
const minimumOrder = (product: Product, choice?: CartChoice) => {
  const variant = product.source.variants.find((item) => item.id === choice?.variant_id);
  return positiveNumber(variant?.moq) || positiveNumber(product.source.commercial_terms.moq) || 1;
};
const quantityError = (
  product: Product,
  quantity: number,
  choice?: CartChoice,
  language = "zh-CN",
) => {
  const moq = minimumOrder(product, choice);
  if (!Number.isFinite(quantity) || quantity < 1)
    return tx(language, "请输入有效的预计数量", "Enter a valid estimated quantity");
  if (quantity < moq)
    return tx(
      language,
      `预计数量不能少于 MOQ（${moq} 件）`,
      `Estimated quantity cannot be below the MOQ (${formatNumber(moq, language)} units)`,
    );
  return "";
};
const csvCell = (value: unknown) => `"${String(value ?? "").replaceAll('"', '""')}"`;
const attribute = (product: PublicProduct, key: string, fallback: string) => {
  const value = product.attributes.find((item) => item.key === key)?.value;
  return value == null ? fallback : Array.isArray(value) ? value.join(" / ") : String(value);
};
function normalizeProduct(product: PublicProduct, index: number, language = "zh-CN"): Product {
  const terms = product.commercial_terms;
  const min = String(terms.price_min ?? "");
  const max = String(terms.price_max ?? "");
  return {
    id: product.id,
    name: product.name.value || tx(language, "未命名产品", "Unnamed product"),
    model: product.model_number.value || tx(language, "型号待确认", "Model to be confirmed"),
    category: attribute(product, "category", tx(language, "未分类", "Uncategorized")),
    price:
      min || max
        ? `${terms.currency || ""} ${min}${max && max !== min ? `–${max}` : ""}`.trim()
        : null,
    moq: terms.moq == null ? null : `${terms.moq} 件`,
    lead: terms.lead_time_days == null ? null : `${terms.lead_time_days} 天`,
    tone: ["emerald", "amber", "blue", "slate", "green", "indigo"][index % 6],
    power: attribute(product, "rated_power", tx(language, "待确认", "To be confirmed")),
    protection: attribute(product, "protection_rating", tx(language, "待确认", "To be confirmed")),
    material: attribute(product, "material", tx(language, "待确认", "To be confirmed")),
    description:
      product.description.value ||
      tx(language, "供应商已审核的工程产品。", "Supplier-reviewed engineering product."),
    source: product,
    demo: product.commercial_terms._demo_data === true,
  };
}

function curatedProductFamily(product: Product, language = "zh-CN") {
  const identity = `${product.name} ${product.model}`;
  if (/转子|gerotor/i.test(identity)) return tx(language, "泵类转子", "Pump rotors");
  if (/轴承|轴套|bushing|bearing/i.test(identity))
    return tx(language, "轴套与滑动件", "Bushings and bearings");
  if (/齿轮|gear/i.test(identity)) return tx(language, "传动齿轮", "Transmission gears");
  return tx(language, "协同制造样件", "Manufacturing samples");
}

function curatedCardAsset(product: Product, curated: boolean) {
  if (!curated) return undefined;
  const preferScene = /PM-BATCH-B-06/i.test(product.model);
  const preferredType = preferScene ? "SCENE_IMAGE" : "WHITE_BACKGROUND";
  return (
    product.source.assets.find(
      (asset) => asset.type === preferredType && isCustomerDisplayImage(asset),
    ) || product.source.assets.find(isCustomerDisplayImage)
  );
}

function productPrice(product: Product, language: string) {
  const terms = product.source.commercial_terms;
  const min = Number(terms.price_min);
  const max = Number(terms.price_max);
  const currency = String(terms.currency || currentPublicPage?.currency || "");
  if (!Number.isFinite(min) && !Number.isFinite(max)) return null;
  const format = (value: number) => {
    try {
      return new Intl.NumberFormat(localeFor(language), {
        style: "currency",
        currency,
        maximumFractionDigits: 2,
      }).format(value);
    } catch {
      return `${currency} ${formatNumber(value, language)}`.trim();
    }
  };
  const start = Number.isFinite(min) ? min : max;
  const end = Number.isFinite(max) ? max : min;
  return start === end ? format(start) : `${format(start)} – ${format(end)}`;
}
const productMoq = (product: Product, language: string) => {
  const value = positiveNumber(product.source.commercial_terms.moq);
  return value == null
    ? null
    : tx(language, `${formatNumber(value, language)} 件`, `${formatNumber(value, language)} units`);
};
const productLead = (product: Product, language: string) => {
  const value = positiveNumber(product.source.commercial_terms.lead_time_days);
  return value == null
    ? null
    : tx(language, `${formatNumber(value, language)} 天`, `${formatNumber(value, language)} days`);
};

function inventoryLabel(inventory: NonNullable<PublicProduct["inventory"]>, language = "zh-CN") {
  const english = language === "en";
  if (inventory.mode === "EXACT_AVAILABLE" && inventory.available_quantity != null) {
    const numeric = Number(inventory.available_quantity);
    const quantity = Number.isFinite(numeric)
      ? formatNumber(numeric, language)
      : inventory.available_quantity;
    return english ? `${quantity} available` : `可用 ${quantity}`;
  }
  return (
    (english
      ? { IN_STOCK: "In stock", LOW_STOCK: "Low stock", OUT_OF_STOCK: "Out of stock" }
      : { IN_STOCK: "有货", LOW_STOCK: "库存偏低", OUT_OF_STOCK: "暂时缺货" })[inventory.status] ||
    (english ? "Inventory pending" : "库存待确认")
  );
}

export function ShowroomApp({
  initialPage,
  initialState,
  initialLanguage,
  basePath,
  previewMode = false,
}: {
  initialPage?: PublicPage;
  initialState?: string;
  initialLanguage?: "zh-CN" | "en";
  basePath: string;
  previewMode?: boolean;
}) {
  const [resolvedPage, setResolvedPage] = useState<PublicPage | null>();
  const [pageState, setPageState] = useState(initialState || "unavailable");
  const [pageAccessToken, setPageAccessToken] = useState("");
  const activePage = resolvedPage === undefined ? initialPage : resolvedPage || undefined;
  const shareToken = basePath.startsWith("/s/") ? basePath.split("/").filter(Boolean)[1] : "";
  currentPublicPage = activePage;
  currentPageAccessToken = pageAccessToken;
  const growthLandingResolution = activePage
    ? resolveGrowthLanding(activePage)
    : ({ kind: "not-growth" } as const);
  const usesGrowthChrome = growthLandingResolution.kind !== "not-growth";
  const usesCuratedCatalog =
    isCuratedCatalogPage(activePage) && growthLandingResolution.kind === "not-growth";
  const interactionTrackingAllowed = allowsPublicInteractionTracking(activePage, previewMode);
  const activeLanguage =
    activePage?.products[0]?.localization_status?.requested_language ||
    activePage?.language ||
    "zh-CN";
  products = activePage
    ? activePage.products.map((product, index) => normalizeProduct(product, index, activeLanguage))
    : [];
  showroomBasePath = basePath;
  const path = usePathname();
  const routePath = resolveShowroomRoutePath(path, basePath);
  const router = useRouter();
  const [requestedLanguage, setRequestedLanguage] = useState(
    initialLanguage ||
      activePage?.products[0]?.localization_status?.requested_language ||
      activePage?.language ||
      "zh-CN",
  );
  useEffect(() => {
    const language =
      initialLanguage || initialPage?.products[0]?.localization_status?.requested_language;
    if (language) setRequestedLanguage(language);
  }, [initialPage, initialLanguage]);
  useEffect(() => {
    document.documentElement.lang = requestedLanguage === "en" ? "en" : "zh-CN";
  }, [requestedLanguage]);
  const switchLanguage = (language: string) => {
    setRequestedLanguage(language);
    const query = new URLSearchParams(window.location.search);
    query.set("lang", language);
    router.replace(`${path}?${query}`);
  };
  const [cart, setCart] = useState<Record<string, number>>({});
  const [cartChoices, setCartChoices] = useState<Record<string, CartChoice>>({});
  const [compare, setCompare] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [mobile, setMobile] = useState(false);
  const [buyerSessionId, setBuyerSessionId] = useState("");
  const acceptTargetedPage = (
    payload: PublicPage & { access_token?: string; access_token_expires_in?: number },
  ) => {
    const { access_token: accessToken, access_token_expires_in: expiresIn, ...page } = payload;
    if (shareToken && accessToken) {
      savePageGrant(shareToken, accessToken, Number(expiresIn || 1));
      setPageAccessToken(accessToken);
    }
    setResolvedPage(page);
    setPageState("");
  };
  const invalidatePageAccess = () => {
    if (shareToken) clearPageGrant(shareToken);
    setPageAccessToken("");
    setResolvedPage(null);
    setPageState("password");
  };
  invalidateCurrentPageAccess = invalidatePageAccess;
  const handlePageAccessResponse = (response: Response) => {
    if (!shareToken || ![401, 410].includes(response.status)) return false;
    invalidatePageAccess();
    return true;
  };
  useEffect(() => {
    if (!shareToken || previewMode) return;
    let cancelled = false;
    const requestPage = async (accessToken = "") =>
      fetch(
        `${CLIENT_API_BASE}/public/share/${encodeURIComponent(shareToken)}?lang=${encodeURIComponent(requestedLanguage)}`,
        {
          cache: "no-store",
          headers: accessToken ? { "X-Page-Access-Token": accessToken } : {},
        },
      );
    const load = async () => {
      const stored = loadPageGrant(shareToken);
      let response = await requestPage(stored?.access_token || "");
      if (stored && [401, 410].includes(response.status)) {
        clearPageGrant(shareToken);
        response = await requestPage();
      }
      if (cancelled) return;
      const body = await response.json().catch(() => ({}));
      if (response.ok) {
        acceptTargetedPage(body);
        return;
      }
      clearPageGrant(shareToken);
      setPageAccessToken("");
      setResolvedPage(null);
      const upstreamState = String(body.state || "");
      setPageState(
        String(
          (["password_required", "invalid_access", "access_expired"].includes(upstreamState)
            ? "password"
            : upstreamState) ||
            (response.status === 401
              ? "password"
              : response.status === 410
                ? "expired"
                : response.status === 423
                  ? "paused"
                  : "unavailable"),
        ),
      );
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [shareToken, previewMode, requestedLanguage]);
  const storageScope = activePage
    ? `${activePage.organization.id}:${activePage.id}`
    : "unavailable";
  const [hydratedScope, setHydratedScope] = useState("");
  useEffect(() => {
    try {
      setCart(
        JSON.parse(localStorage.getItem(scopedStorageKey("showra_cart", storageScope)) || "{}"),
      );
      setCartChoices(
        JSON.parse(
          localStorage.getItem(scopedStorageKey("showra_cart_choices", storageScope)) || "{}",
        ),
      );
      setCompare(
        JSON.parse(localStorage.getItem(scopedStorageKey("showra_compare", storageScope)) || "[]"),
      );
    } catch {}
    setHydratedScope(storageScope);
  }, [storageScope]);
  useEffect(() => {
    if (hydratedScope !== storageScope) return;
    localStorage.setItem(scopedStorageKey("showra_cart", storageScope), JSON.stringify(cart));
  }, [cart, hydratedScope, storageScope]);
  useEffect(() => {
    if (hydratedScope !== storageScope) return;
    localStorage.setItem(
      scopedStorageKey("showra_cart_choices", storageScope),
      JSON.stringify(cartChoices),
    );
  }, [cartChoices, hydratedScope, storageScope]);
  useEffect(() => {
    if (hydratedScope !== storageScope) return;
    localStorage.setItem(scopedStorageKey("showra_compare", storageScope), JSON.stringify(compare));
  }, [compare, hydratedScope, storageScope]);
  const go = (to: string) => {
    if (previewMode) return;
    const scopedTarget = scopeShowroomNavigationTarget(to, basePath, Boolean(shareToken));
    const target = new URL(scopedTarget, window.location.origin);
    target.searchParams.set("lang", requestedLanguage);
    router.push(`${target.pathname}${target.search}${target.hash}`);
    setMobile(false);
    window.scrollTo({
      top: 0,
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    });
  };
  const track = async (
    event_type: string,
    product_id?: string,
    payload: Record<string, unknown> = {},
  ) => {
    if (!interactionTrackingAllowed || !currentPublicPage) return;
    if (shareToken && !pageAccessToken) return;
    let anonymous_id = localStorage.getItem("showra_anonymous_id");
    if (!anonymous_id) {
      anonymous_id = browserUuid();
      localStorage.setItem("showra_anonymous_id", anonymous_id);
    }
    try {
      const response = await fetch(`${CLIENT_API_BASE}/public/events/batch`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(pageAccessToken ? { "X-Page-Access-Token": pageAccessToken } : {}),
        },
        body: JSON.stringify({
          anonymous_id,
          share_token: currentPublicPage.share_token || "",
          events: [
            {
              event_id: browserUuid(),
              event_type,
              page_id: currentPublicPage.id,
              product_id,
              occurred_at: new Date().toISOString(),
              payload,
            },
          ],
        }),
      });
      if (handlePageAccessResponse(response)) return;
      if (!response.ok) throw new Error(`tracking HTTP ${response.status}`);
      const data = await response.json();
      if (data.buyer_session_id) setBuyerSessionId(data.buyer_session_id);
    } catch {
      const queue = JSON.parse(localStorage.getItem("showra_event_queue") || "[]");
      queue.push({ event_type, product_id, payload });
      localStorage.setItem("showra_event_queue", JSON.stringify(queue.slice(-50)));
    }
  };
  useEffect(() => {
    if (!interactionTrackingAllowed) return;
    const flush = async () => {
      let queue: Array<{
        event_type: string;
        product_id?: string;
        payload?: Record<string, unknown>;
      }> = [];
      try {
        queue = JSON.parse(localStorage.getItem("showra_event_queue") || "[]");
      } catch {}
      if (!queue.length) return;
      localStorage.removeItem("showra_event_queue");
      for (const item of queue) await track(item.event_type, item.product_id, item.payload || {});
    };
    window.addEventListener("online", flush);
    void flush();
    return () => window.removeEventListener("online", flush);
  }, [activePage?.id, interactionTrackingAllowed, pageAccessToken]);
  useEffect(() => {
    if (activePage && interactionTrackingAllowed) void track("page_view", undefined, { path });
  }, [activePage?.id, interactionTrackingAllowed, pageAccessToken]);
  useEffect(() => {
    if (!interactionTrackingAllowed) setBuyerSessionId("");
  }, [interactionTrackingAllowed]);
  const add = (id: string, qty?: number) => {
    const product = products.find((item) => item.id === id);
    const amount = qty ?? (product ? minimumOrder(product, cartChoices[id]) : 1);
    setCart((c) => ({ ...c, [id]: Math.max(0, (c[id] || 0) + amount) }));
    void track("inquiry_cart_add", id, { quantity: amount });
  };
  const common = {
    go,
    cart,
    setCart,
    cartChoices,
    setCartChoices,
    compare,
    setCompare,
    add,
    query,
    setQuery,
    track,
    buyerSessionId,
    storageScope,
    handlePageAccessResponse,
    language: requestedLanguage,
  };
  const unlock = async (password: string) => {
    const token = shareToken;
    const response = await fetch("/api/share-unlock", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token, password }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 410) {
        setResolvedPage(null);
        setPageState("expired");
      }
      return false;
    }
    acceptTargetedPage(body);
    return true;
  };
  let content: ReactNode;
  if (!activePage)
    content = (
      <SystemState
        state={pageState || "unavailable"}
        go={go}
        onUnlock={unlock}
        language={requestedLanguage}
      />
    );
  else if (
    growthLandingResolution.kind === "unsupported" &&
    (previewMode || (Boolean(shareToken) && routePath === "/"))
  )
    content = <SystemState state="paused" go={go} language={requestedLanguage} />;
  else if (
    growthLandingResolution.kind === "growth" &&
    (previewMode || (Boolean(shareToken) && routePath === "/"))
  ) {
    const product = activePage.products[0];
    const displayProduct = products[0];
    content = (
      <GrowthLanding
        page={activePage}
        product={product}
        configuration={growthLandingResolution.configuration}
        language={requestedLanguage}
        productVisual={
          <ProductVisual
            tone={displayProduct?.tone || "slate"}
            product={displayProduct}
            large
            language={requestedLanguage}
          />
        }
        onPrimaryAction={() => {
          if (!product || !displayProduct) return;
          const sampleRequest = /样品|sample/i.test(growthLandingResolution.configuration.ctaLabel);
          if (sampleRequest) {
            setCartChoices((current) => ({
              ...current,
              [product.id]: {
                variant_selection: current[product.id]?.variant_selection || {},
                variant_id: current[product.id]?.variant_id,
                sample_requested: true,
              },
            }));
          }
          if (!cart[product.id]) add(product.id);
          go("/inquiry");
        }}
      />
    );
  } else if (previewMode || routePath === "/")
    content = <Catalog {...common} dedicated={usesCuratedCatalog || path.startsWith("/s/")} />;
  else if (/^\/products\/[\w-]+$/.test(routePath)) {
    const id = routePath.split("/").pop() || "sl-120";
    content = (
      <ProductDetail {...common} product={products.find((p) => p.id === id) || products[0]} />
    );
  } else if (routePath === "/compare") content = <Compare {...common} />;
  else if (routePath === "/procurement-list") content = <Procurement {...common} />;
  else if (routePath === "/inquiry") content = <Inquiry {...common} />;
  else if (routePath === "/inquiry/success")
    content = (
      <Success go={go} cart={cart} storageScope={storageScope} language={requestedLanguage} />
    );
  else if (routePath.startsWith("/status/"))
    content = (
      <SystemState
        state={routePath.split("/").pop() || "expired"}
        go={go}
        language={requestedLanguage}
      />
    );
  else content = <SystemState state="not-found" go={go} language={requestedLanguage} />;
  return (
    <div
      className={`buyer-app ${previewMode ? "preview-mode" : ""} ${usesCuratedCatalog ? "curated-showroom" : ""}`}
    >
      <a className="skip-link" href="#main-content">
        {tx(requestedLanguage, "跳到主要内容", "Skip to main content")}
      </a>
      <TopNav
        go={go}
        count={Object.keys(cart).length}
        mobile={mobile}
        setMobile={setMobile}
        language={requestedLanguage}
        onLanguage={switchLanguage}
        dedicatedGrowth={usesGrowthChrome}
      />
      <div
        id="main-content"
        className="showroom-route-stage"
        key={`${routePath}:${activePage?.id || initialState || "state"}`}
      >
        {content}
      </div>
      <BuyerFooter go={go} language={requestedLanguage} dedicatedGrowth={usesGrowthChrome} />
    </div>
  );
}

type Common = {
  go: (x: string) => void;
  cart: Record<string, number>;
  setCart: React.Dispatch<React.SetStateAction<Record<string, number>>>;
  cartChoices: Record<string, CartChoice>;
  setCartChoices: React.Dispatch<React.SetStateAction<Record<string, CartChoice>>>;
  compare: string[];
  setCompare: React.Dispatch<React.SetStateAction<string[]>>;
  add: (id: string, qty?: number) => void;
  query: string;
  setQuery: React.Dispatch<React.SetStateAction<string>>;
  track: (event: string, productId?: string, payload?: Record<string, unknown>) => Promise<void>;
  buyerSessionId: string;
  storageScope: string;
  handlePageAccessResponse: (response: Response) => boolean;
  language: string;
};

function TopNav({
  go,
  count,
  mobile,
  setMobile,
  language,
  onLanguage,
  dedicatedGrowth,
}: {
  go: (x: string) => void;
  count: number;
  mobile: boolean;
  setMobile: (x: boolean) => void;
  language: string;
  onLanguage: (language: string) => void;
  dedicatedGrowth: boolean;
}) {
  const brandContent = (
    <>
      <span className="brand-mark">
        {(currentPublicPage?.organization.brand_name || currentPublicPage?.organization.name || "S")
          .slice(0, 1)
          .toUpperCase()}
      </span>
      <span>
        {currentPublicPage?.organization.brand_name ||
          currentPublicPage?.organization.name ||
          "SHOWRA"}
        <small>VERIFIED SHOWROOM</small>
      </span>
    </>
  );
  return (
    <>
      <header className={`buyer-nav ${dedicatedGrowth ? "growth-nav" : ""}`}>
        {dedicatedGrowth ? (
          <div className="brand buyer-brand" aria-label={supplierName(language)}>
            {brandContent}
          </div>
        ) : (
          <button className="brand buyer-brand" onClick={() => go(showroomBasePath)}>
            {brandContent}
          </button>
        )}
        {!dedicatedGrowth && (
          <nav>
            <button onClick={() => go(showroomBasePath)}>{tx(language, "产品", "Products")}</button>
          </nav>
        )}
        <div className="nav-actions">
          <label className="language-switcher">
            <Globe2 />
            <span className="sr-only">{tx(language, "页面语言", "Page language")}</span>
            <select
              aria-label={tx(language, "页面语言", "Page language")}
              value={language}
              onChange={(event) => onLanguage(event.target.value)}
            >
              <option value="zh-CN">中文</option>
              <option value="en">English</option>
            </select>
          </label>
          {!dedicatedGrowth && (
            <>
              <button className="list-button" onClick={() => go("/procurement-list")}>
                <PackageCheck /> {tx(language, "采购清单", "Inquiry list")}
                <b className="count-pop" key={count}>
                  {count}
                </b>
              </button>
              <button
                className="menu-button"
                onClick={() => setMobile(!mobile)}
                aria-label={
                  mobile
                    ? tx(language, "关闭菜单", "Close menu")
                    : tx(language, "打开菜单", "Open menu")
                }
                aria-expanded={mobile}
              >
                {mobile ? <X /> : <Menu />}
              </button>
            </>
          )}
        </div>
      </header>
      {!dedicatedGrowth && (
        <div className={`mobile-nav ${mobile ? "open" : ""}`} aria-hidden={!mobile}>
          <button onClick={() => go(showroomBasePath)}>{tx(language, "产品", "Products")}</button>
          <button onClick={() => go("/procurement-list")}>
            {tx(language, "采购清单", "Inquiry list")} ({count})
          </button>
        </div>
      )}
    </>
  );
}

function Catalog({
  go,
  cart,
  compare,
  setCompare,
  add,
  query,
  setQuery,
  track,
  dedicated,
  language,
}: Common & { dedicated: boolean }) {
  const curated = dedicated && isCuratedCatalogPage(currentPublicPage);
  const [category, setCategory] = useState("");
  const [sort, setSort] = useState("recommended");
  const filtered = useMemo(() => {
    const result = products.filter(
      (p) =>
        (!category || p.category === category) &&
        (p.name + p.model).toLowerCase().includes(query.toLowerCase()),
    );
    if (sort === "latest")
      return result.sort((a, b) =>
        String(b.source.published_at || b.source.updated_at || "").localeCompare(
          String(a.source.published_at || a.source.updated_at || ""),
        ),
      );
    if (sort === "price")
      return result.sort(
        (a, b) =>
          Number(a.source.commercial_terms.price_min || Infinity) -
          Number(b.source.commercial_terms.price_min || Infinity),
      );
    return result;
  }, [query, category, sort]);
  const heroProduct = products.find((product) =>
    product.source.assets.some(isCustomerDisplayImage),
  );
  const heroAsset = curated
    ? heroProduct?.source.assets.find(
        (asset) => asset.type === "WHITE_BACKGROUND" && isCustomerDisplayImage(asset),
      ) || heroProduct?.source.assets.find(isCustomerDisplayImage)
    : heroProduct?.source.assets.find(
        (asset) => asset.type === "SCENE_IMAGE" && isCustomerDisplayImage(asset),
      ) || heroProduct?.source.assets.find(isCustomerDisplayImage);
  const productCards = filtered.map((p) => (
    <ProductCard
      key={p.id}
      p={p}
      go={go}
      add={add}
      compared={compare.includes(p.id)}
      curated={curated}
      toggleCompare={() => {
        setCompare((current) =>
          current.includes(p.id)
            ? current.filter((id) => id !== p.id)
            : current.length < 4
              ? [...current, p.id]
              : current,
        );
        void track("compare_add", p.id);
      }}
      language={language}
    />
  ));
  return (
    <main className={curated ? "curated-catalog" : undefined}>
      <section className="catalog-hero">
        <div className="hero-copy">
          {dedicated && (
            <div className="client-note">
              <BadgeCheck />{" "}
              {tx(
                language,
                `为 ${currentPublicPage?.recipient?.name || "专属客户"} 准备`,
                `Prepared for ${currentPublicPage?.recipient?.name || "you"}`,
              )}
              {currentPublicPage?.recipient?.expires_at
                ? ` · ${tx(language, "有效期至", "Valid until")} ${new Date(
                    currentPublicPage.recipient.expires_at,
                  ).toLocaleDateString(language === "en" ? "en-US" : "zh-CN")}`
                : ""}
            </div>
          )}
          {currentPublicPage?.configuration._demo_data === true && (
            <div className="client-note">
              <Info />{" "}
              {tx(
                language,
                "当前目录为演示数据，用于体验页面与询价流程",
                "This catalog contains demo data for previewing the inquiry flow",
              )}
            </div>
          )}
          {!curated &&
            (currentPublicPage?.page_localization?.status === "FALLBACK_DEFAULT" ||
              currentPublicPage?.products.some((product) =>
                ["FALLBACK_DEFAULT", "FALLBACK_BASE", "PARTIAL"].includes(
                  product.localization_status?.resolved_status || "",
                ),
              )) && (
              <div className="client-note" role="status">
                <Globe2 />{" "}
                {tx(
                  language,
                  "部分字段暂无已发布译文，当前显示供应商确认的默认语言内容。",
                  "Some fields do not have a published translation; supplier-confirmed default-language content is shown.",
                )}
              </div>
            )}
          <p className="eyebrow light">
            {String(currentPublicPage?.configuration.eyebrow || "VERIFIED PRODUCT CATALOG")}
          </p>
          <h1>
            {String(
              currentPublicPage?.configuration.hero_title ||
                tx(language, "可靠产品，为真实项目而造。", "Reliable products for real projects."),
            )}
          </h1>
          <p>
            {currentPublicPage?.configuration._demo_data === true
              ? tx(
                  language,
                  "此目录包含预置演示产品，不代表真实供应商承诺。",
                  "Demo products do not represent a supplier commitment.",
                )
              : String(
                  currentPublicPage?.configuration.hero_description ||
                    currentPublicPage?.organization.description ||
                    tx(
                      language,
                      "从产品事实、认证文件到交付能力，每一项公开采购信息都经过供应商发布。",
                      "Published product facts, certifications, and delivery information are reviewed by the supplier.",
                    ),
                )}
          </p>
          <div className="hero-actions">
            <button
              className="primary"
              onClick={() => {
                document.getElementById("products")?.scrollIntoView({
                  behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
                    ? "auto"
                    : "smooth",
                  block: "start",
                });
              }}
            >
              {String(
                currentPublicPage?.configuration.cta_label ||
                  tx(language, "浏览产品", "Browse products"),
              )}{" "}
              <ArrowRight />
            </button>
            {currentPublicPage?.access.downloads_allowed && (
              <button
                className="secondary light"
                onClick={() => {
                  const rows = [
                    language === "en"
                      ? ["Product", "Model", "Category", "Reference price", "MOQ", "Lead time"]
                      : ["产品名称", "型号", "分类", "参考价", "MOQ", "交期"],
                    ...products.map((product) => [
                      product.name,
                      product.model,
                      product.category,
                      productPrice(product, language),
                      productMoq(product, language),
                      productLead(product, language),
                    ]),
                  ];
                  const blob = new Blob(
                    [`\uFEFF${rows.map((row) => row.map(csvCell).join(",")).join("\n")}`],
                    { type: "text/csv;charset=utf-8" },
                  );
                  const url = URL.createObjectURL(blob);
                  const a = document.createElement("a");
                  a.href = url;
                  a.download = `${currentPublicPage?.public_slug || "products"}-product-data.csv`;
                  a.click();
                  window.setTimeout(() => URL.revokeObjectURL(url), 0);
                  void track("document_download", undefined, {
                    document: "product_data_csv",
                  });
                }}
              >
                <Download /> {tx(language, "导出产品数据（CSV）", "Export product data (CSV)")}
              </button>
            )}
          </div>
          {!curated && <small className="hero-promise">{responseTimePromise(language)}</small>}
          {!curated && trustItems().length > 0 && (
            <div className="trust-row">
              {trustItems().map((item, index) => (
                <span key={item}>
                  {index === 0 ? <BadgeCheck /> : index === 1 ? <ShieldCheck /> : <Globe2 />} {item}
                </span>
              ))}
            </div>
          )}
        </div>
        <div className="hero-visual">
          <ProductVisual
            tone={heroProduct?.tone || "slate"}
            product={heroProduct}
            asset={heroAsset}
            large
          />
          {curated && shouldShowGeneratedAssetLabel(heroAsset, currentPublicPage) && (
            <span className="hero-media-note">
              <Sparkles /> {tx(language, "产品示意图 · AI 生成", "Product visual · AI-generated")}
            </span>
          )}
          {!curated && (
            <div className="verified-card">
              <BadgeCheck />
              <span>
                <strong>Verified supplier data</strong>
                <small>
                  {currentPublicPage?.configuration._demo_data === true
                    ? tx(language, "Showra 演示目录", "Showra demo catalog")
                    : tx(
                        language,
                        `产品事实由${supplierName(language)}发布`,
                        `Product facts published by ${supplierName(language)}`,
                      )}
                </small>
              </span>
            </div>
          )}
        </div>
      </section>
      <section className="catalog-section" id="products">
        <header className="section-title">
          <div>
            <p className="eyebrow">
              {curated ? tx(language, "精选产品", "Selected products") : "PRODUCT COLLECTION"}
            </p>
            <h2>
              {curated
                ? tx(
                    language,
                    `为${currentPublicPage?.recipient?.name || "你"}精选的产品`,
                    `Selected for ${currentPublicPage?.recipient?.name || "you"}`,
                  )
                : tx(language, "为你的项目选择产品", "Choose products for your project")}
            </h2>
            <p>
              {curated
                ? tx(
                    language,
                    "从泵类转子、传动件到轴套配套，点击产品查看图片与已确认信息。",
                    "Review selected pump rotors, transmission components, and bushing products.",
                  )
                : tx(
                    language,
                    "浏览已审核的规格、变体和商业信息，添加到采购清单后统一询价。",
                    "Browse verified specifications, variants, and commercial information, then send one inquiry.",
                  )}
            </p>
          </div>
          {!curated && (
            <div className="catalog-stats">
              <span>
                <strong>{products.length}</strong>
                {tx(language, "已审核产品", " verified products")}
              </span>
              <span>
                <strong>{new Set(products.map((item) => item.category)).size}</strong>
                {tx(language, "产品系列", " product families")}
              </span>
            </div>
          )}
        </header>
        {!curated && (
          <div className="toolbar">
            <div className="buyer-search">
              <Search />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={tx(
                  language,
                  "搜索产品名称、型号或应用场景",
                  "Search products, models, or applications",
                )}
              />
            </div>
            <select
              aria-label={tx(language, "产品排序", "Sort products")}
              value={sort}
              onChange={(event) => setSort(event.target.value)}
            >
              <option value="recommended">{tx(language, "推荐排序", "Recommended")}</option>
              <option value="latest">{tx(language, "最新发布", "Newest")}</option>
              <option value="price">{tx(language, "价格由低到高", "Price: low to high")}</option>
            </select>
          </div>
        )}
        {curated ? (
          <div className="product-grid filtered-grid curated-grid">{productCards}</div>
        ) : (
          <div className="catalog-layout">
            <aside className="categories">
              <strong>{tx(language, "产品分类", "Categories")}</strong>
              {["", ...new Set(products.map((item) => item.category))].map((x) => (
                <button
                  className={category === x ? "active" : ""}
                  onClick={() => setCategory(x)}
                  key={x}
                >
                  {x || tx(language, "全部产品", "All products")}
                  <span>
                    {!x ? products.length : products.filter((p) => p.category === x).length}
                  </span>
                </button>
              ))}
              <div className="support-box">
                <CircleHelp />
                <strong>{tx(language, "需要选型建议？", "Need selection advice?")}</strong>
                <p>
                  {tx(
                    language,
                    "告诉我们项目参数，供应商会通过询价中填写的联系方式回复。",
                    "Share your project requirements and the supplier will reply using your inquiry contact details.",
                  )}
                </p>
                <button onClick={() => go("/inquiry")}>
                  {tx(language, "联系工程师", "Contact an engineer")}
                </button>
              </div>
            </aside>
            <div>
              <div className="result-meta">
                <span>
                  {tx(language, "显示", "Showing")} <strong>{filtered.length}</strong>{" "}
                  {tx(language, "个产品", "products")}
                </span>
              </div>
              <div className="product-grid filtered-grid" key={`${category}:${sort}`}>
                {productCards}
              </div>
              {!filtered.length && (
                <div className="no-results">
                  <Search />
                  <h3>{tx(language, "没有匹配的产品", "No matching products")}</h3>
                  <p>
                    {tx(
                      language,
                      "请尝试其他关键词或选择全部产品。",
                      "Try another keyword or view all products.",
                    )}
                  </p>
                  <button
                    className="secondary"
                    onClick={() => {
                      setQuery("");
                      setCategory("");
                    }}
                  >
                    {tx(language, "清除筛选", "Clear filters")}
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </section>
      {!curated && (
        <div
          className={`compare-dock ${compare.length ? "open" : ""}`}
          role="status"
          aria-hidden={!compare.length}
        >
          <span>
            <Layers3 />
            <strong>
              {tx(
                language,
                `已选择 ${compare.length} 个产品进行比较`,
                `${compare.length} products selected for comparison`,
              )}
            </strong>
          </span>
          <div>
            {compare.map((id) => (
              <ProductMini key={id} p={products.find((p) => p.id === id)!} />
            ))}
          </div>
          <button
            className="primary"
            onClick={() => go("/compare")}
            tabIndex={compare.length ? 0 : -1}
          >
            {tx(language, "比较产品", "Compare products")} <ArrowRight />
          </button>
          <button
            className="icon"
            onClick={() => setCompare([])}
            aria-label={tx(language, "清空比较", "Clear comparison")}
            tabIndex={compare.length ? 0 : -1}
          >
            <X />
          </button>
        </div>
      )}
    </main>
  );
}

function ProductCard({
  p,
  go,
  add,
  compared,
  curated = false,
  toggleCompare,
  language,
}: {
  p: Product;
  go: (x: string) => void;
  add: (id: string) => void;
  compared: boolean;
  curated?: boolean;
  toggleCompare: () => void;
  language: string;
}) {
  const price = productPrice(p, language);
  const moq = productMoq(p, language);
  const lead = productLead(p, language);
  const primaryImage = curatedCardAsset(p, curated) || p.source.assets.find(isCustomerDisplayImage);
  const showGeneratedLabel = shouldShowGeneratedAssetLabel(primaryImage, currentPublicPage);
  return (
    <article className={`product-card ${curated ? "curated-product-card" : ""}`}>
      <div className="product-image">
        <button
          className="visual-link"
          onClick={() => go(`${showroomBasePath}/products/${p.id}`)}
          aria-label={tx(language, `查看${p.name}`, `View ${p.name}`)}
        >
          <ProductVisual tone={p.tone} product={p} asset={primaryImage} />
          <span className={`verified ${showGeneratedLabel ? "ai-generated" : ""}`}>
            {p.demo ? <Info /> : showGeneratedLabel ? <Sparkles /> : <BadgeCheck />}{" "}
            {p.demo
              ? tx(language, "演示数据", "Demo data")
              : showGeneratedLabel
                ? tx(language, "产品示意图 · AI 生成", "Product visual · AI-generated")
                : tx(language, "已审核", "Verified")}
          </span>
        </button>
      </div>
      <div className="product-info">
        <span className="product-category">
          {curated ? curatedProductFamily(p, language) : p.category}
        </span>
        <button className="product-name" onClick={() => go(`${showroomBasePath}/products/${p.id}`)}>
          <strong>{p.name}</strong>
          <small>{p.model}</small>
        </button>
        <p>{p.description}</p>
        {(price || moq || lead) && (
          <dl>
            {price && (
              <>
                <dt>{tx(language, "参考价", "Reference price")}</dt>
                <dd>{price}</dd>
              </>
            )}
            {moq && (
              <>
                <dt>MOQ</dt>
                <dd>{moq}</dd>
              </>
            )}
            {lead && (
              <>
                <dt>{tx(language, "交期", "Lead time")}</dt>
                <dd>{lead}</dd>
              </>
            )}
          </dl>
        )}
        <div className="card-actions">
          {curated ? (
            <button
              className="view-product"
              onClick={() => go(`${showroomBasePath}/products/${p.id}`)}
            >
              {tx(language, "查看详情", "View details")} <ArrowRight />
            </button>
          ) : (
            <button className="compare-check" onClick={toggleCompare}>
              <span className={compared ? "checked" : ""}>{compared && <Check />}</span>{" "}
              {tx(language, "比较", "Compare")}
            </button>
          )}
          <button className="add-list" onClick={() => add(p.id)}>
            <Plus />
            {curated
              ? tx(language, "加入需求清单", "Add to request list")
              : tx(language, "加入采购清单", "Add to inquiry list")}
          </button>
        </div>
      </div>
    </article>
  );
}

function ProductDetail({
  product: p,
  go,
  cart,
  cartChoices,
  setCartChoices,
  compare,
  setCompare,
  add,
  track,
  language,
}: Common & { product: Product }) {
  const [qty, setQty] = useState(cart[p.id] || minimumOrder(p, cartChoices[p.id]));
  const [variantId, setVariantId] = useState(
    cartChoices[p.id]?.variant_id || p.source.variants[0]?.id || "",
  );
  const [assetIndex, setAssetIndex] = useState(0);
  const [show3D, setShow3D] = useState(false);
  const [tab, setTab] = useState("规格参数");
  const imageAssets = p.source.assets.filter(isCustomerDisplayImage);
  const modelAsset = p.source.assets.find(
    (asset) =>
      ["THREE_D_HIGH_QUALITY", "THREE_D_PREVIEW"].includes(asset.type) &&
      asset.public_visibility === "PUBLIC" &&
      asset.qa_status !== "FAILED" &&
      asset.mime_type === "model/gltf-binary",
  );
  const selectedVariant = p.source.variants.find((item) => item.id === variantId);
  const currentChoice: CartChoice = {
    variant_id: selectedVariant?.id,
    variant_selection: selectedVariant?.option_values || {},
    sample_requested: cartChoices[p.id]?.sample_requested || false,
  };
  const moq = minimumOrder(p, currentChoice);
  const qtyError = quantityError(p, qty, currentChoice, language);
  const localizedPrice = productPrice(p, language);
  const localizedMoq = productMoq(p, language);
  const localizedLead = productLead(p, language);
  const displayedAsset = show3D && modelAsset ? modelAsset : imageAssets[assetIndex];
  const showGeneratedLabel = shouldShowGeneratedAssetLabel(displayedAsset, currentPublicPage);
  useEffect(() => {
    void track("product_view", p.id);
  }, [p.id]);
  return (
    <main className="detail-page">
      <div className="buyer-crumbs">
        <button onClick={() => go(showroomBasePath)}>
          <ArrowLeft /> {tx(language, "产品目录", "Product catalog")}
        </button>
        <ChevronRight />
        {p.category}
        <ChevronRight />
        <strong>{p.model}</strong>
      </div>
      <section className="product-detail">
        <div className="gallery">
          <div className="detail-main-visual">
            <div className="asset-stage" key={imageAssets[assetIndex]?.id || "fallback"}>
              {show3D && modelAsset ? (
                <PublicModelViewer
                  assetId={modelAsset.id}
                  fallback={
                    <ProductVisual
                      tone={p.tone}
                      product={p}
                      asset={imageAssets[assetIndex]}
                      large
                    />
                  }
                  language={language}
                />
              ) : (
                <ProductVisual tone={p.tone} product={p} asset={imageAssets[assetIndex]} large />
              )}
            </div>
            <span className={showGeneratedLabel ? "ai-generated" : ""}>
              {showGeneratedLabel ? <Sparkles /> : <BadgeCheck />}{" "}
              {showGeneratedLabel
                ? tx(language, "产品示意图 · AI 生成", "Product visual · AI-generated")
                : tx(language, "供应商审核的产品图", "Supplier-reviewed product image")}
            </span>
            {modelAsset && (
              <button
                className="view-3d"
                aria-pressed={show3D}
                onClick={() => {
                  setShow3D((value) => !value);
                  if (!show3D) void track("three_d_interaction", p.id);
                }}
              >
                <Rotate3D />{" "}
                {show3D
                  ? tx(language, "返回图片", "Back to image")
                  : tx(language, "3D 查看", "View in 3D")}
              </button>
            )}
          </div>
          <div className="gallery-thumbs">
            {(imageAssets.length ? imageAssets : [undefined]).map((asset, index) => (
              <button
                className={index === assetIndex ? "active" : ""}
                key={asset?.id || "fallback"}
                onClick={() => setAssetIndex(index)}
              >
                <ProductVisual tone={p.tone} product={p} asset={asset} />
                {asset && <span>{asset.type.replaceAll("_", " ")}</span>}
              </button>
            ))}
          </div>
        </div>
        <div className="detail-copy">
          <div className="detail-badges">
            <span>
              {p.demo ? <Info /> : <BadgeCheck />}{" "}
              {p.demo
                ? tx(language, "演示数据", "Demo data")
                : tx(language, "事实已审核", "Facts verified")}
            </span>
            {!p.demo && (p.source.name.evidence_ids?.length || 0) > 0 && (
              <span>
                <ShieldCheck /> {tx(language, "可追溯证据", "Traceable evidence")}
              </span>
            )}
          </div>
          <p className="product-category">{p.category}</p>
          <h1>{p.name}</h1>
          <h2>{p.model}</h2>
          <p className="detail-description">{p.description}</p>
          {(localizedPrice || localizedMoq || localizedLead || p.source.inventory) && (
            <div className="commerce-summary">
              {localizedPrice && (
                <div>
                  <small>{tx(language, "参考价格", "Reference price")}</small>
                  <strong>{localizedPrice}</strong>
                  <span>{tx(language, "公开页面参考信息", "Public reference only")}</span>
                </div>
              )}
              {localizedMoq && (
                <div>
                  <small>{tx(language, "最小起订量", "Minimum order")}</small>
                  <strong>{localizedMoq}</strong>
                  <span>
                    {tx(language, "以供应商确认为准", "Subject to supplier confirmation")}
                  </span>
                </div>
              )}
              {localizedLead && (
                <div>
                  <small>{tx(language, "预计交期", "Estimated lead time")}</small>
                  <strong>{localizedLead}</strong>
                  <span>{tx(language, "以最终确认为准", "Subject to final confirmation")}</span>
                </div>
              )}
              {p.source.inventory && (
                <div>
                  <small>{language === "en" ? "Inventory snapshot" : "库存快照"}</small>
                  <strong>{inventoryLabel(p.source.inventory, language)}</strong>
                  {p.source.inventory.stale && (
                    <span className="inventory-stale-warning" role="status">
                      <AlertTriangle />
                      {language === "en" ? "Inventory information is outdated" : "库存信息已过时"}
                    </span>
                  )}
                  <span>
                    {tx(language, "最后更新时间：", "Last updated: ")}
                    {formatDate(p.source.inventory.source_updated_at, language, true)}
                  </span>
                </div>
              )}
            </div>
          )}
          {p.source.variants.length > 0 && (
            <div className="variant-block">
              <label>
                {tx(language, "可选变体", "Variant")}{" "}
                <b>{selectedVariant?.sku || tx(language, "请选择", "Select")}</b>
              </label>
              <div>
                {p.source.variants.map((item) => (
                  <button
                    className={variantId === item.id ? "active" : ""}
                    onClick={() => setVariantId(item.id)}
                    key={item.id}
                  >
                    {item.sku}
                    {Object.values(item.option_values).length
                      ? ` · ${Object.values(item.option_values).join(" / ")}`
                      : ""}
                  </button>
                ))}
              </div>
            </div>
          )}
          <div className="quantity-row">
            <label>
              {tx(language, "预计数量", "Estimated quantity")}
              <div>
                <button
                  onClick={() => setQty(Math.max(moq, qty - moq))}
                  aria-label={tx(language, "减少数量", "Decrease quantity")}
                >
                  <Minus />
                </button>
                <input
                  type="number"
                  min={moq}
                  value={qty}
                  aria-invalid={Boolean(qtyError)}
                  aria-describedby={qtyError ? `quantity-error-${p.id}` : undefined}
                  onChange={(e) => setQty(Number(e.target.value))}
                />
                <button
                  onClick={() => setQty(qty + moq)}
                  aria-label={tx(language, "增加数量", "Increase quantity")}
                >
                  <Plus />
                </button>
              </div>
            </label>
            <span>{tx(language, "件", "units")}</span>
          </div>
          {qtyError && (
            <p className="quantity-error" id={`quantity-error-${p.id}`} role="alert">
              {qtyError}
            </p>
          )}
          <button
            className="primary full"
            disabled={Boolean(qtyError)}
            onClick={() => {
              if (selectedVariant) {
                setCartChoices((current) => ({
                  ...current,
                  [p.id]: {
                    variant_id: selectedVariant.id,
                    variant_selection: selectedVariant.option_values,
                    sample_requested: current[p.id]?.sample_requested || false,
                  },
                }));
              }
              add(p.id, qty - (cart[p.id] || 0));
              go("/procurement-list");
            }}
          >
            <PackageCheck /> {tx(language, "加入采购清单", "Add to inquiry list")}
          </button>
          <div className="secondary-actions">
            <button onClick={() => setCompare((x) => (x.includes(p.id) ? x : [...x, p.id]))}>
              <Layers3 /> {tx(language, "加入比较", "Add to compare")}
            </button>
            <button
              onClick={() => {
                setCartChoices((current) => ({
                  ...current,
                  [p.id]: {
                    variant_id: selectedVariant?.id,
                    variant_selection: selectedVariant?.option_values || {},
                    sample_requested: true,
                  },
                }));
                if (!cart[p.id]) add(p.id, moq);
                go("/inquiry");
              }}
            >
              <Send /> {tx(language, "申请样品", "Request sample")}
            </button>
          </div>
          <p className="commerce-note">
            <Info />{" "}
            {tx(
              language,
              "价格、库存、交期和交易条款将由供应商进一步确认。",
              "Price, inventory, lead time, and trade terms require supplier confirmation.",
            )}
          </p>
        </div>
      </section>
      <section className="detail-tabs">
        <div className="tabbar">
          {[
            ["规格参数", "Specifications"],
            ["产品说明", "Description"],
            ["认证与下载", "Certifications & downloads"],
            ["包装与交付", "Packing & delivery"],
            ["制造能力", "Manufacturing"],
          ].map(([x, english]) => (
            <button
              onClick={() => {
                setTab(x);
                void track("spec_expand", p.id, { tab: x });
              }}
              className={tab === x ? "active" : ""}
              key={x}
            >
              {language === "en" ? english : x}
            </button>
          ))}
        </div>
        <div className="tab-stage" key={tab}>
          {tab === "规格参数" ? (
            <Specifications p={p} language={language} />
          ) : tab === "认证与下载" ? (
            <Downloads p={p} track={track} language={language} />
          ) : (
            <RichInfo tab={tab} p={p} language={language} />
          )}
        </div>
      </section>
      <section className="related">
        <div className="section-title">
          <div>
            <p className="eyebrow">RELATED PRODUCTS</p>
            <h2>{tx(language, "你可能还需要", "You may also need")}</h2>
          </div>
        </div>
        <div className="product-grid compact">
          {products
            .filter((x) => x.id !== p.id)
            .slice(0, 3)
            .map((x) => (
              <ProductCard
                key={x.id}
                p={x}
                go={go}
                add={add}
                compared={compare.includes(x.id)}
                toggleCompare={() => setCompare((v) => [...v, x.id])}
                language={language}
              />
            ))}
        </div>
      </section>
    </main>
  );
}

function Specifications({ p, language }: { p: Product; language: string }) {
  const confirmedAt = p.source.published_at || p.source.updated_at;
  return (
    <div className="spec-layout">
      <div>
        <h3>{tx(language, "核心参数", "Key specifications")}</h3>
        <dl>
          {p.source.attributes.length ? (
            p.source.attributes.map((item) => (
              <div key={item.id}>
                <dt>{item.display_name || item.key}</dt>
                <dd>
                  {Array.isArray(item.value)
                    ? item.value.join(" / ")
                    : String(item.value ?? tx(language, "待确认", "To be confirmed"))}
                  {item.unit ? ` ${item.unit}` : ""}
                </dd>
              </div>
            ))
          ) : (
            <div>
              <dt>{tx(language, "规格信息", "Specifications")}</dt>
              <dd>
                {tx(
                  language,
                  "供应商暂未公开结构化规格",
                  "The supplier has not published structured specifications yet",
                )}
              </dd>
            </div>
          )}
        </dl>
      </div>
      <aside>
        <BadgeCheck />
        <h3>{tx(language, "产品事实已审核", "Product facts verified")}</h3>
        <p>
          {tx(
            language,
            "本页仅展示供应商已发布的产品事实",
            "This page only shows product facts published by the supplier",
          )}
          {confirmedAt
            ? tx(
                language,
                `，最近发布于 ${formatDate(confirmedAt, language)}`,
                `; last published ${formatDate(confirmedAt, language)}`,
              )
            : ""}
          {tx(language, "。", ".")}
        </p>
      </aside>
    </div>
  );
}
function Downloads({
  p,
  track,
  language,
}: {
  p: Product;
  track: Common["track"];
  language: string;
}) {
  const assets = p.source.assets.filter(
    (asset) =>
      asset.public_visibility === "PUBLIC" &&
      ["CERTIFICATE", "PDF_EXPORT", "MANUAL_UPLOAD"].includes(asset.type),
  );
  return (
    <div className="certification-area">
      {p.source.certifications.length > 0 && (
        <div
          className="certification-list"
          aria-label={tx(language, "公开认证", "Published certifications")}
        >
          {p.source.certifications.map((certification) => (
            <span key={certification}>
              <BadgeCheck /> {certification}
            </span>
          ))}
        </div>
      )}
      {!currentPublicPage?.access.downloads_allowed ? (
        <div className="buyer-empty compact">
          <p>
            {tx(
              language,
              "该页面未开放文件下载。",
              "File downloads are not enabled for this page.",
            )}
          </p>
        </div>
      ) : assets.length ? (
        <div className="download-list">
          {assets.map((asset) => (
            <a
              key={asset.id}
              href={currentPageAccessToken ? "#" : publicAssetRequestUrl(asset.id)}
              target="_blank"
              rel="noreferrer"
              onClick={(event) => {
                void track("document_download", p.id, { asset_id: asset.id });
                if (!currentPageAccessToken) return;
                event.preventDefault();
                void publicAssetBlob(asset.id).then((blob) => {
                  const url = URL.createObjectURL(blob);
                  window.open(url, "_blank", "noopener,noreferrer");
                  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
                });
              }}
            >
              <span>
                <FileBadge />
              </span>
              <span>
                <strong>{asset.storage_key?.split("/").pop() || asset.type}</strong>
                <small>
                  {asset.mime_type} ·{" "}
                  {asset.qa_status === "PASSED"
                    ? tx(language, "已审核", "Verified")
                    : asset.qa_status === "FAILED"
                      ? tx(language, "审核未通过", "Review failed")
                      : tx(language, "待审核", "Pending review")}
                </small>
              </span>
              <Download />
            </a>
          ))}
        </div>
      ) : (
        <div className="buyer-empty compact">
          <p>
            {tx(
              language,
              "供应商暂未公开可下载文件。",
              "The supplier has not published downloadable files yet.",
            )}
          </p>
        </div>
      )}
    </div>
  );
}
function RichInfo({ tab, p, language }: { tab: string; p: Product; language: string }) {
  const commercialLabels: Record<string, [string, string]> = {
    currency: ["币种", "Currency"],
    price: ["价格", "Price"],
    price_min: ["最低参考价", "Minimum reference price"],
    price_max: ["最高参考价", "Maximum reference price"],
    price_policy: ["价格说明", "Pricing policy"],
    moq: ["最小起订量", "Minimum order"],
    lead_time_days: ["预计交期（天）", "Lead time (days)"],
    trade_terms: ["贸易条款", "Trade terms"],
  };
  const entries =
    tab === "产品说明"
      ? p.source.selling_points.map((value, index) => [String(index + 1), value])
      : Object.entries(p.source.commercial_terms)
          .filter(([key]) => !key.startsWith("_"))
          .map(([key, value]) => [
            commercialLabels[key]
              ? tx(language, ...commercialLabels[key])
              : key.replaceAll("_", " "),
            Array.isArray(value) ? value.join(" / ") : String(value),
          ]);
  return (
    <div className="rich-info">
      <div>
        <p className="eyebrow">
          {language === "en"
            ? {
                产品说明: "Description",
                包装与交付: "Packing & delivery",
                制造能力: "Manufacturing",
              }[tab] || tab
            : tab}
        </p>
        <h3>{p.name}</h3>
        <p>{p.description}</p>
      </div>
      <div className="process-cards">
        {entries.length ? (
          entries.slice(0, 6).map(([key, value]) => (
            <span key={key}>
              <Box />
              <strong>{key}</strong>
              <small>{value}</small>
            </span>
          ))
        ) : (
          <span>
            <Info />
            <strong>{tx(language, "暂无公开信息", "No published information")}</strong>
            <small>
              {tx(
                language,
                "请通过询价向供应商确认。",
                "Confirm details with the supplier through an inquiry.",
              )}
            </small>
          </span>
        )}
      </div>
    </div>
  );
}

function Compare({ go, compare, setCompare, add, language }: Common) {
  const selected = compare
    .map((id) => products.find((p) => p.id === id))
    .filter(Boolean) as Product[];
  return (
    <main className="simple-page">
      <div className="buyer-crumbs">
        <button onClick={() => go(showroomBasePath)}>
          <ArrowLeft /> {tx(language, "返回产品目录", "Back to product catalog")}
        </button>
      </div>
      <header className="simple-header">
        <p className="eyebrow">PRODUCT COMPARISON</p>
        <h1>{tx(language, "比较产品", "Compare products")}</h1>
        <p>
          {tx(
            language,
            "横向查看关键规格与商业条件，最多可比较 4 个产品。",
            "Compare key specifications and commercial terms for up to four products.",
          )}
        </p>
      </header>
      {selected.length ? (
        <div className="compare-table">
          <div className="compare-row compare-products">
            <strong>{tx(language, "产品", "Product")}</strong>
            {selected.map((p) => (
              <div key={p.id}>
                <button
                  className="remove"
                  onClick={() => setCompare((x) => x.filter((id) => id !== p.id))}
                >
                  <X />
                </button>
                <ProductVisual tone={p.tone} product={p} />
                <b>{p.name}</b>
                <small>{p.model}</small>
                <button className="primary" onClick={() => add(p.id)}>
                  <Plus /> {tx(language, "加入清单", "Add to list")}
                </button>
              </div>
            ))}
          </div>
          {[
            [tx(language, "额定功率", "Rated power"), "power"],
            [tx(language, "防护等级", "Protection rating"), "protection"],
            [tx(language, "灯体材质", "Material"), "material"],
            [tx(language, "参考价格", "Reference price"), "price"],
            [tx(language, "最小起订量", "Minimum order"), "moq"],
            [tx(language, "预计交期", "Lead time"), "lead"],
          ].map(([label, key]) => (
            <div className="compare-row" key={key}>
              <strong>{label}</strong>
              {selected.map((p) => (
                <span key={p.id}>
                  {key === "price"
                    ? productPrice(p, language) || tx(language, "询价确认", "Confirm by inquiry")
                    : key === "moq"
                      ? productMoq(p, language) || tx(language, "待确认", "To be confirmed")
                      : key === "lead"
                        ? productLead(p, language) || tx(language, "待确认", "To be confirmed")
                        : String(p[key as keyof Product])}
                </span>
              ))}
            </div>
          ))}
        </div>
      ) : (
        <Empty
          go={go}
          icon={<Layers3 />}
          title={tx(language, "还没有待比较的产品", "No products selected for comparison")}
          text={tx(
            language,
            "返回目录，选择最多 4 个产品进行规格比较。",
            "Return to the catalog and choose up to four products.",
          )}
          language={language}
        />
      )}
    </main>
  );
}

function Procurement({ go, cart, setCart, cartChoices, setCartChoices, language }: Common) {
  const entries = Object.entries(cart).filter(([id]) =>
    products.some((product) => product.id === id),
  );
  const update = (id: string, value: number) =>
    setCart((current) => ({
      ...current,
      [id]: Number.isFinite(value) ? Math.max(0, value) : 0,
    }));
  const invalidEntries = entries.filter(([id, quantity]) => {
    const product = products.find((item) => item.id === id)!;
    return Boolean(quantityError(product, quantity, cartChoices[id], language));
  });
  const remove = (id: string) => {
    setCart((x) => {
      const n = { ...x };
      delete n[id];
      return n;
    });
    setCartChoices((current) => {
      const next = { ...current };
      delete next[id];
      return next;
    });
  };
  return (
    <main className="simple-page">
      <div className="buyer-crumbs">
        <button onClick={() => go(showroomBasePath)}>
          <ArrowLeft /> {tx(language, "继续浏览产品", "Continue browsing")}
        </button>
      </div>
      <header className="simple-header split">
        <div>
          <p className="eyebrow">PROCUREMENT LIST</p>
          <h1>{tx(language, "采购清单", "Inquiry list")}</h1>
          <p>
            {tx(
              language,
              "确认产品、变体和预计数量，再向供应商提交统一询价。",
              "Confirm products, variants, and quantities, then send one inquiry to the supplier.",
            )}
          </p>
        </div>
        <span>
          <strong>{formatNumber(entries.length, language)}</strong>{" "}
          {tx(language, "个产品", "products")}
        </span>
      </header>
      {entries.length ? (
        <div className="procurement-layout">
          <section className="procurement-list">
            {entries.map(([id, qty]) => {
              const p = products.find((x) => x.id === id)!;
              const choice = cartChoices[id];
              const selectedVariant = p.source.variants.find(
                (item) => item.id === choice?.variant_id,
              );
              const moq = minimumOrder(p, choice);
              const itemError = quantityError(p, qty, choice, language);
              return (
                <article key={id}>
                  <ProductVisual tone={p.tone} product={p} />
                  <div className="procurement-info">
                    <span className="product-category">{p.category}</span>
                    <h3>{p.name}</h3>
                    <p>
                      {p.model}
                      {selectedVariant
                        ? ` · ${selectedVariant.sku} · ${Object.values(selectedVariant.option_values).join(" / ")}`
                        : tx(language, " · 未选择变体", " · No variant selected")}
                    </p>
                    {p.source.variants.length > 0 && (
                      <select
                        aria-label={tx(language, `${p.name}变体`, `${p.name} variant`)}
                        value={choice?.variant_id || ""}
                        onChange={(event) => {
                          const variant = p.source.variants.find(
                            (item) => item.id === event.target.value,
                          );
                          setCartChoices((current) => ({
                            ...current,
                            [id]: {
                              variant_id: variant?.id,
                              variant_selection: variant?.option_values || {},
                              sample_requested: current[id]?.sample_requested || false,
                            },
                          }));
                        }}
                      >
                        <option value="">{tx(language, "请选择变体", "Select a variant")}</option>
                        {p.source.variants.map((variant) => (
                          <option value={variant.id} key={variant.id}>
                            {variant.sku} · {Object.values(variant.option_values).join(" / ")}
                          </option>
                        ))}
                      </select>
                    )}
                    <label>
                      <input
                        type="checkbox"
                        checked={choice?.sample_requested || false}
                        onChange={(event) =>
                          setCartChoices((current) => ({
                            ...current,
                            [id]: {
                              variant_id: current[id]?.variant_id,
                              variant_selection: current[id]?.variant_selection || {},
                              sample_requested: event.target.checked,
                            },
                          }))
                        }
                      />{" "}
                      {tx(language, "需要样品", "Sample required")}
                    </label>
                  </div>
                  <div className="quantity-control">
                    <small>{tx(language, "预计数量", "Estimated quantity")}</small>
                    <div>
                      <button
                        onClick={() => update(id, Math.max(moq, qty - moq))}
                        aria-label={tx(language, "减少数量", "Decrease quantity")}
                      >
                        <Minus />
                      </button>
                      <input
                        type="number"
                        min={moq}
                        value={qty}
                        aria-invalid={Boolean(itemError)}
                        aria-describedby={itemError ? `cart-quantity-error-${id}` : undefined}
                        onChange={(e) => update(id, Number(e.target.value))}
                      />
                      <button
                        onClick={() => update(id, qty + moq)}
                        aria-label={tx(language, "增加数量", "Increase quantity")}
                      >
                        <Plus />
                      </button>
                    </div>
                    <span>
                      MOQ: {formatNumber(moq, language)} {tx(language, "件", "units")}
                    </span>
                    {itemError && (
                      <span
                        className="quantity-error"
                        id={`cart-quantity-error-${id}`}
                        role="alert"
                      >
                        {itemError}
                      </span>
                    )}
                  </div>
                  <div className="item-price">
                    <small>{tx(language, "参考单价", "Reference unit price")}</small>
                    <strong>
                      {productPrice(p, language) || tx(language, "询价确认", "Confirm by inquiry")}
                    </strong>
                    <button onClick={() => remove(id)}>
                      <Trash2 /> {tx(language, "移除", "Remove")}
                    </button>
                  </div>
                </article>
              );
            })}
          </section>
          <aside className="quote-summary">
            <h2>{tx(language, "询价摘要", "Inquiry summary")}</h2>
            <dl>
              <dt>{tx(language, "产品种类", "Product types")}</dt>
              <dd>{entries.length}</dd>
              <dt>{tx(language, "预计总件数", "Estimated total units")}</dt>
              <dd>
                {formatNumber(
                  entries.reduce((n, [, q]) => n + q, 0),
                  language,
                )}{" "}
                {tx(language, "件", "units")}
              </dd>
              <dt>{tx(language, "样品需求", "Sample requests")}</dt>
              <dd>
                {formatNumber(
                  Object.values(cartChoices).filter((item) => item.sample_requested).length,
                  language,
                )}{" "}
                {tx(language, "项", "items")}
              </dd>
            </dl>
            <div className="summary-note">
              <Info />
              <p>
                {tx(
                  language,
                  "提交后，供应商将确认最终价格、库存、交期和交易条款。",
                  "After submission, the supplier will confirm final price, inventory, lead time, and trade terms.",
                )}
              </p>
            </div>
            <button
              className="primary full"
              disabled={invalidEntries.length > 0}
              onClick={() => go("/inquiry")}
            >
              {tx(language, "填写询价信息", "Enter inquiry details")} <ArrowRight />
            </button>
            {invalidEntries.length > 0 && (
              <p className="quantity-error" role="alert">
                {tx(
                  language,
                  `请先修正 ${invalidEntries.length} 项低于 MOQ 或无效的数量。`,
                  `Fix ${invalidEntries.length} quantities that are invalid or below MOQ.`,
                )}
              </p>
            )}
            <p className="safe">
              <ShieldCheck />{" "}
              {tx(
                language,
                "联系信息仅用于本次采购沟通",
                "Contact details are used only for this purchasing conversation",
              )}
            </p>
          </aside>
        </div>
      ) : (
        <Empty
          go={go}
          icon={<PackageCheck />}
          title={tx(language, "采购清单还是空的", "Your inquiry list is empty")}
          text={tx(
            language,
            "浏览已审核产品，选择变体和数量后加入这里。",
            "Browse verified products, then add a variant and quantity here.",
          )}
          language={language}
        />
      )}
    </main>
  );
}

function Inquiry({
  go,
  cart,
  cartChoices,
  buyerSessionId,
  track,
  storageScope,
  handlePageAccessResponse,
  language,
}: Common) {
  const [submitted, setSubmitted] = useState(false);
  const [contact, setContact] = useState<"EMAIL" | "WHATSAPP">("EMAIL");
  const [error, setError] = useState("");
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!currentPublicPage || !Object.keys(cart).length) {
      setError(
        tx(
          language,
          "采购清单为空，无法提交询价。",
          "Your inquiry list is empty and cannot be submitted.",
        ),
      );
      return;
    }
    const invalidItems = Object.entries(cart).filter(([productId, quantity]) => {
      const product = products.find((item) => item.id === productId);
      return (
        !product || Boolean(quantityError(product, quantity, cartChoices[productId], language))
      );
    });
    if (invalidItems.length) {
      setError(
        tx(
          language,
          `有 ${invalidItems.length} 项数量低于 MOQ 或无效，请返回采购清单修正。`,
          `${invalidItems.length} quantities are invalid or below MOQ. Return to the inquiry list to fix them.`,
        ),
      );
      return;
    }
    setSubmitted(true);
    setError("");
    const form = new FormData(e.currentTarget);
    const body = {
      public_slug: currentPublicPage.public_slug,
      share_token: currentPublicPage.share_token,
      buyer_session_id: buyerSessionId || undefined,
      contact: {
        name: String(form.get("name") || ""),
        company: String(form.get("company") || ""),
        country: String(form.get("country") || ""),
        email: String(form.get("email") || ""),
        phone: String(form.get("phone") || ""),
        preferred_contact: contact,
      },
      items: Object.entries(cart).map(([product_id, quantity]) => ({
        product_id,
        quantity,
        variant_id: cartChoices[product_id]?.variant_id,
        variant_selection: cartChoices[product_id]?.variant_selection || {},
        sample_requested: cartChoices[product_id]?.sample_requested || false,
      })),
      transaction_mode: String(form.get("transaction_mode") || "QUOTE_REQUEST"),
      target_delivery: String(form.get("target_delivery") || "") || null,
      destination: String(form.get("destination") || ""),
      trade_terms: String(form.get("trade_terms") || ""),
      requirements: String(form.get("requirements") || ""),
    };
    try {
      const response = await fetch(`${CLIENT_API_BASE}/public/inquiries`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": `inquiry-${browserUuid()}`,
          ...(currentPageAccessToken ? { "X-Page-Access-Token": currentPageAccessToken } : {}),
        },
        body: JSON.stringify(body),
      });
      if (handlePageAccessResponse(response)) return;
      const data = await response.json();
      if (!response.ok)
        throw new Error(
          data.message || data.detail || tx(language, "询价提交失败", "Inquiry submission failed"),
        );
      sessionStorage.setItem(
        scopedStorageKey("showra_last_inquiry", storageScope),
        JSON.stringify({
          ...data,
          email: body.contact.email,
          phone: body.contact.phone,
          preferred_contact: body.contact.preferred_contact,
          submitted_at: data.submitted_at || new Date().toISOString(),
        }),
      );
      await track("inquiry_submit", undefined, {
        item_count: body.items.length,
      });
      go("/inquiry/success");
    } catch (reason) {
      setError(
        reason instanceof Error
          ? reason.message
          : tx(
              language,
              "询价提交失败，请稍后重试。",
              "Inquiry submission failed. Try again later.",
            ),
      );
      setSubmitted(false);
    }
  };
  return (
    <main className="simple-page inquiry-page">
      <div className="buyer-crumbs">
        <button onClick={() => go("/procurement-list")}>
          <ArrowLeft /> {tx(language, "返回采购清单", "Back to inquiry list")}
        </button>
      </div>
      <header className="simple-header">
        <p className="eyebrow">REQUEST FOR QUOTATION</p>
        <h1>{tx(language, "告诉我们你的采购需求", "Tell us what you need")}</h1>
        <p>
          {tx(
            language,
            "提交后，供应商将通过你选择的联系方式确认价格、交期与项目细节。",
            "The supplier will use your preferred contact method to confirm pricing, lead time, and project details.",
          )}
        </p>
      </header>
      <div className="inquiry-form-layout">
        <form className="inquiry-form" onSubmit={submit}>
          <section>
            <div className="form-section-title">
              <span>1</span>
              <div>
                <h2>{tx(language, "联系人信息", "Contact details")}</h2>
                <p>
                  {tx(
                    language,
                    "至少保留一种可回复的联系方式",
                    "Provide at least one contact method for a reply",
                  )}
                </p>
              </div>
            </div>
            <div className="form-grid">
              <label>
                {tx(language, "姓名", "Name")} *<input name="name" required autoComplete="name" />
              </label>
              <label>
                {tx(language, "公司", "Company")} *
                <input name="company" required autoComplete="organization" />
              </label>
              <label>
                {tx(language, "国家 / 地区", "Country / region")} *
                <select name="country" required defaultValue="">
                  <option value="" disabled>
                    {tx(language, "请选择", "Select")}
                  </option>
                  <option value="KR">{tx(language, "韩国", "South Korea")}</option>
                  <option value="CN">{tx(language, "中国", "China")}</option>
                  <option value="US">{tx(language, "美国", "United States")}</option>
                </select>
              </label>
              <label>
                {tx(language, "职位", "Job title")}
                <input name="position" autoComplete="organization-title" />
              </label>
              <label>
                {tx(language, "工作邮箱", "Work email")} {contact === "EMAIL" && "*"}
                <input
                  type="email"
                  name="email"
                  required={contact === "EMAIL"}
                  autoComplete="email"
                />
              </label>
              <label>
                {tx(language, "电话 / WhatsApp", "Phone / WhatsApp")}{" "}
                {contact === "WHATSAPP" && "*"}
                <input required={contact === "WHATSAPP"} name="phone" autoComplete="tel" />
              </label>
            </div>
            <div className="reply-choice">
              <span>{tx(language, "首选回复方式", "Preferred reply method")}</span>
              <label className={contact === "EMAIL" ? "active" : ""}>
                <input
                  type="radio"
                  name="reply"
                  checked={contact === "EMAIL"}
                  onChange={() => setContact("EMAIL")}
                />{" "}
                {tx(language, "邮箱", "Email")}
              </label>
              <label className={contact === "WHATSAPP" ? "active" : ""}>
                <input
                  type="radio"
                  name="reply"
                  checked={contact === "WHATSAPP"}
                  onChange={() => setContact("WHATSAPP")}
                />{" "}
                WhatsApp
              </label>
            </div>
          </section>
          <section>
            <div className="form-section-title">
              <span>2</span>
              <div>
                <h2>{tx(language, "项目与交付", "Project and delivery")}</h2>
                <p>
                  {tx(
                    language,
                    "帮助供应商准备更准确的报价",
                    "Help the supplier prepare a more accurate quote",
                  )}
                </p>
              </div>
            </div>
            <div className="form-grid">
              <label>
                {tx(language, "目标交期", "Target delivery date")}
                <input name="target_delivery" type="date" />
              </label>
              <label>
                {tx(language, "目的地", "Destination")}
                <input name="destination" />
              </label>
              <label>
                {tx(language, "贸易条款", "Trade terms")}
                <select name="trade_terms">
                  <option>{tx(language, "请供应商建议", "Supplier recommendation")}</option>
                  <option>FOB Shenzhen</option>
                  <option>EXW</option>
                </select>
              </label>
              <label>
                {tx(language, "提交类型", "Request type")}
                <select name="transaction_mode">
                  <option value="QUOTE_REQUEST">{tx(language, "询价请求", "Quote request")}</option>
                  <option value="DRAFT_ORDER">
                    {tx(
                      language,
                      "采购意向单（待供应商确认）",
                      "Draft order (supplier confirmation required)",
                    )}
                  </option>
                </select>
              </label>
              <label className="wide">
                {tx(language, "补充要求", "Additional requirements")}
                <textarea name="requirements" />
              </label>
              <p className="form-privacy wide">
                {tx(
                  language,
                  "当前询价接口暂不接收附件；如需提供图纸或采购清单，请在补充要求中说明，供应商回复后再发送。",
                  "Attachments are not accepted here yet. Mention any drawings or purchasing files in the requirements and send them after the supplier replies.",
                )}
              </p>
            </div>
          </section>
          <label className="consent">
            <input type="checkbox" required />{" "}
            {tx(
              language,
              `我同意${supplierName()}使用以上信息回复本次询价，并已阅读隐私说明。`,
              `I agree that ${supplierName()} may use this information to reply to this inquiry, and I have read the privacy notice.`,
            )}
          </label>
          {error && (
            <p className="inquiry-error" role="alert">
              {error}
            </p>
          )}
          <button className="primary full" disabled={submitted}>
            {submitted ? (
              <>
                <Clock3 /> {tx(language, "正在提交…", "Submitting…")}
              </>
            ) : (
              <>
                {tx(language, "提交询价", "Submit inquiry")} <Send />
              </>
            )}
          </button>
          <p className="form-privacy">
            <ShieldCheck />{" "}
            {tx(
              language,
              "未提交的表单内容不会用于联系身份关联或营销追踪。",
              "Unsubmitted form content is not linked to your identity or used for marketing tracking.",
            )}
          </p>
        </form>
        <aside className="inquiry-summary">
          <h2>{tx(language, "采购清单", "Inquiry list")}</h2>
          {Object.entries(cart).map(([id, qty]) => {
            const p = products.find((x) => x.id === id)!;
            return (
              <div key={id}>
                <ProductVisual tone={p.tone} product={p} />
                <span>
                  <strong>{p.name}</strong>
                  <small>
                    {p.model} · {formatNumber(qty, language)} {tx(language, "件", "units")}
                  </small>
                </span>
              </div>
            );
          })}
          <button onClick={() => go("/procurement-list")}>
            {tx(language, "编辑采购清单", "Edit inquiry list")}
          </button>
          <dl>
            <dt>{tx(language, "产品种类", "Product types")}</dt>
            <dd>{Object.keys(cart).length}</dd>
            <dt>{tx(language, "预计件数", "Estimated units")}</dt>
            <dd>
              {formatNumber(
                Object.values(cart).reduce((a, b) => a + b, 0),
                language,
              )}{" "}
              {tx(language, "件", "units")}
            </dd>
          </dl>
          <p>
            <Info />{" "}
            {tx(
              language,
              "参考价格不构成最终报价，供应商将结合数量、定制与运输条件确认。",
              "Reference prices are not final quotes; the supplier will confirm based on quantity, customization, and shipping.",
            )}
          </p>
        </aside>
      </div>
    </main>
  );
}

function Success({
  go,
  cart,
  storageScope,
  language,
}: {
  go: (x: string) => void;
  cart: Record<string, number>;
  storageScope: string;
  language: string;
}) {
  const [result, setResult] = useState<{
    number?: string;
    email?: string;
    phone?: string;
    preferred_contact?: "EMAIL" | "PHONE" | "WHATSAPP";
    submitted_at?: string;
  }>({});
  useEffect(() => {
    try {
      setResult(
        JSON.parse(
          sessionStorage.getItem(scopedStorageKey("showra_last_inquiry", storageScope)) || "{}",
        ),
      );
    } catch {}
  }, [storageScope]);
  const replyByPhone =
    result.preferred_contact === "PHONE" || result.preferred_contact === "WHATSAPP";
  const replyMethod = replyByPhone
    ? tx(language, "电话 / WhatsApp", "phone / WhatsApp")
    : tx(language, "邮箱", "email");
  const replyTarget = replyByPhone ? result.phone : result.email;
  const responsePromise = responseTimePromise(language).replace(/[。.]$/, "");
  return (
    <main className="success-page">
      <div className="success-mark">
        <Check />
      </div>
      <p className="eyebrow">REQUEST SUBMITTED</p>
      <h1>{tx(language, "询价已发送", "Inquiry sent")}</h1>
      <p>
        {tx(
          language,
          `${supplierName()}已收到你的采购需求。${responsePromise}，并通过${replyMethod}与你联系。`,
          `${supplierName()} has received your request. ${responsePromise} and will contact you by ${replyMethod}.`,
        )}
      </p>
      <section>
        <header>
          <span>
            <small>{tx(language, "询价编号", "Inquiry number")}</small>
            <strong>{result.number || tx(language, "已提交", "Submitted")}</strong>
          </span>
          <BadgeCheck />
        </header>
        <div>
          <span>
            <small>{tx(language, "产品种类", "Product types")}</small>
            <strong>
              {formatNumber(Object.keys(cart).length, language)} {tx(language, "个", "items")}
            </strong>
          </span>
          <span>
            <small>{tx(language, "预计数量", "Estimated quantity")}</small>
            <strong>
              {formatNumber(
                Object.values(cart).reduce((a, b) => a + b, 0),
                language,
              )}{" "}
              {tx(language, "件", "units")}
            </strong>
          </span>
          <span>
            <small>{tx(language, "回复至", "Reply to")}</small>
            <strong>
              {replyTarget ||
                tx(language, `你提供的${replyMethod}`, `your provided ${replyMethod}`)}
            </strong>
          </span>
        </div>
        <p>
          <Clock3 /> {tx(language, "提交时间：", "Submitted: ")}
          {result.submitted_at
            ? formatDate(result.submitted_at, language, true)
            : tx(language, "刚刚", "just now")}
        </p>
      </section>
      <div className="success-actions">
        <button className="primary" onClick={() => go(showroomBasePath)}>
          {tx(language, "返回产品目录", "Back to product catalog")}
        </button>
        <button className="secondary" onClick={() => go(showroomBasePath)}>
          {tx(language, "继续添加产品", "Add more products")}
        </button>
      </div>
      <p className="safe">
        <ShieldCheck />{" "}
        {tx(language, "刷新页面不会重复提交询价", "Refreshing will not submit the inquiry again")}
      </p>
    </main>
  );
}

function SystemState({
  state,
  go,
  onUnlock,
  language,
}: {
  state: string;
  go: (x: string) => void;
  onUnlock?: (password: string) => Promise<boolean>;
  language: string;
}) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const data: Record<string, [ReactNode, string, string]> = {
    expired: [
      <Clock3 />,
      tx(language, "链接已过期", "This link has expired"),
      tx(
        language,
        "此客户专属页面已超过有效期，请联系供应商获取新的访问链接。",
        "This customer page is past its validity period. Contact the supplier for a new link.",
      ),
    ],
    paused: [
      <Info />,
      tx(language, "页面暂时不可用", "Page temporarily unavailable"),
      tx(
        language,
        "供应商正在更新产品信息，请稍后再试。",
        "The supplier is updating product information. Try again later.",
      ),
    ],
    password: [
      <LockKeyhole />,
      tx(language, "这是受保护的页面", "This page is protected"),
      tx(
        language,
        "请输入供应商提供的访问密码以继续。",
        "Enter the access password provided by the supplier to continue.",
      ),
    ],
    forbidden: [
      <ShieldCheck />,
      tx(language, "没有访问权限", "Access denied"),
      tx(
        language,
        "当前链接与你的访问身份不匹配。",
        "This link does not match your access identity.",
      ),
    ],
    "not-found": [
      <Search />,
      tx(language, "没有找到这个页面", "Page not found"),
      tx(
        language,
        "地址可能有误，或产品页面已经下架。",
        "The address may be incorrect, or the product page may have been removed.",
      ),
    ],
    unavailable: [
      <Info />,
      tx(language, "暂时无法连接展厅", "Showroom temporarily unavailable"),
      tx(
        language,
        "服务暂时不可用，请稍后刷新页面重试。",
        "The service is temporarily unavailable. Refresh and try again later.",
      ),
    ],
  };
  const d = data[state] || data.expired;
  return (
    <main className="state-page">
      <div>{d[0]}</div>
      <p className="eyebrow">SHOWRA SECURE PAGE</p>
      <h1>{d[1]}</h1>
      <p>{d[2]}</p>
      {state === "password" && (
        <label>
          {tx(language, "访问密码", "Access password")}
          <div>
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder={tx(language, "输入访问密码", "Enter access password")}
            />
            <button
              className="primary"
              disabled={busy || !password}
              onClick={async () => {
                setBusy(true);
                const ok = await onUnlock?.(password);
                if (!ok) setError(tx(language, "访问密码不正确", "Incorrect access password"));
                setBusy(false);
              }}
            >
              {busy ? tx(language, "验证中…", "Verifying…") : tx(language, "继续", "Continue")}
            </button>
          </div>
          {error && <small className="inquiry-error">{error}</small>}
        </label>
      )}
      <button className="secondary" onClick={() => go(showroomBasePath)}>
        {tx(language, "返回公开产品目录", "Back to public product catalog")}
      </button>
      {supplierEmail() && (
        <a href={`mailto:${supplierEmail()}`}>
          <Mail /> {tx(language, "联系供应商", "Contact supplier")}
        </a>
      )}
    </main>
  );
}

function BuyerFooter({
  go,
  language,
  dedicatedGrowth,
}: {
  go: (x: string) => void;
  language: string;
  dedicatedGrowth: boolean;
}) {
  if (dedicatedGrowth) {
    return (
      <footer className="buyer-footer growth-footer">
        <div className="footer-brand">
          <span className="brand-mark">{supplierName().slice(0, 1).toUpperCase()}</span>
          <span>
            <strong>{supplierName()}</strong>
            <small>
              {tx(
                language,
                "产品事实由供应商发布，项目适配与商务条件需进一步确认。",
                "Product facts are published by the supplier; project fit and commercial terms require confirmation.",
              )}
            </small>
          </span>
        </div>
        <section>
          <span>
            © {new Date().getFullYear()} {supplierName()}
          </span>
          <span>
            Secure page powered by <b>Showra</b>
          </span>
        </section>
      </footer>
    );
  }
  return (
    <footer className="buyer-footer">
      <div className="footer-brand">
        <span className="brand-mark">{supplierName().slice(0, 1).toUpperCase()}</span>
        <span>
          <strong>{supplierName()}</strong>
          <small>
            {currentPublicPage?.organization.description ||
              tx(
                language,
                "经供应商确认的可信产品资料",
                "Trusted product information confirmed by the supplier",
              )}
          </small>
        </span>
      </div>
      <div>
        <strong>{tx(language, "产品", "Products")}</strong>
        <button onClick={() => go(showroomBasePath)}>
          {tx(language, "产品目录", "Product catalog")}
        </button>
        <button onClick={() => go("/compare")}>
          {tx(language, "产品对比", "Compare products")}
        </button>
        <button onClick={() => go("/procurement-list")}>
          {tx(language, "采购清单", "Inquiry list")}
        </button>
      </div>
      <div>
        <strong>{tx(language, "支持", "Support")}</strong>
        <button onClick={() => go("/inquiry")}>{tx(language, "联系我们", "Contact us")}</button>
        {supplierEmail() && (
          <a href={`mailto:${supplierEmail()}`}>{tx(language, "发送邮件", "Send email")}</a>
        )}
      </div>
      <div>
        <strong>{tx(language, "企业", "Company")}</strong>
        <button onClick={() => go("/inquiry")}>
          {tx(language, "询价与隐私说明", "Inquiry and privacy notice")}
        </button>
      </div>
      <section>
        <span>
          © {new Date().getFullYear()} {supplierName()}
        </span>
        <span>
          Product data powered by <b>Showra</b>
        </span>
      </section>
    </footer>
  );
}

function ProductVisual({
  tone,
  large,
  product,
  asset,
  language: languageProp,
}: {
  tone: string;
  large?: boolean;
  product?: Product;
  asset?: PublicProduct["assets"][number];
  language?: string;
}) {
  const language =
    languageProp ||
    currentPublicPage?.products[0]?.localization_status?.requested_language ||
    currentPublicPage?.language ||
    "zh-CN";
  const image =
    (asset && isCustomerDisplayImage(asset) ? asset : undefined) ||
    product?.source.assets.find(isCustomerDisplayImage);
  const imageUrl = usePublicAssetUrl(image?.id);
  if (image && !imageUrl)
    return (
      <div
        className={`buyer-product-visual loading ${large ? "large" : ""}`}
        role="img"
        aria-label={tx(language, "产品图片加载中", "Product image loading")}
      >
        <span className="product-visual-skeleton" />
      </div>
    );
  if (image && imageUrl)
    return (
      <div className={`buyer-product-visual actual ${large ? "large" : ""}`}>
        <img
          src={imageUrl}
          alt={product?.name || tx(language, "产品图片", "Product image")}
          decoding="async"
          loading={large ? "eager" : "lazy"}
        />
      </div>
    );
  if (product)
    return (
      <div className={`buyer-product-visual empty ${large ? "large" : ""}`}>
        <PackageCheck />
        <span>{tx(language, "暂无公开图片", "No published image")}</span>
      </div>
    );
  return (
    <div className={`buyer-product-visual empty ${large ? "large" : ""}`} data-tone={tone}>
      <PackageCheck />
      <span>{tx(language, "发布产品后显示主图", "The main image appears after publishing")}</span>
    </div>
  );
}
function ProductMini({ p }: { p: Product }) {
  return (
    <span className="product-mini">
      <ProductVisual tone={p.tone} product={p} />
      <b>{p.model}</b>
    </span>
  );
}
function Empty({
  go,
  icon,
  title,
  text,
  language,
}: {
  go: (x: string) => void;
  icon: ReactNode;
  title: string;
  text: string;
  language: string;
}) {
  return (
    <div className="buyer-empty">
      <span>{icon}</span>
      <h2>{title}</h2>
      <p>{text}</p>
      <button className="primary" onClick={() => go(showroomBasePath)}>
        {tx(language, "浏览产品", "Browse products")}
      </button>
    </div>
  );
}
