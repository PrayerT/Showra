import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  Clipboard,
  ExternalLink,
  FileStack,
  Package,
  PauseCircle,
  PencilLine,
  Printer,
  Search,
  Send,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  assetBlob,
  idempotencyKey,
  type RawPage,
  type RawProduct,
  useShowra,
} from "./api";
import { Badge, Button, EmptyState, PageHeader } from "./components";
import { ownerAssetCanBePublic, ownerProductReadyReasons } from "./owner-product-readiness";
import { Link } from "./router";

const SHOWROOM_BASE =
  import.meta.env.VITE_SHOWROOM_BASE_URL ||
  `${window.location.protocol}//${window.location.hostname}:3000`;

const currentRecordId = () => window.location.pathname.split("/").filter(Boolean).at(-1) || "";

const pageStatusLabel: Record<string, string> = {
  PUBLISHED: "正在使用",
  PAUSED: "已暂停",
  DRAFT: "尚未发出",
  ARCHIVED: "已归档",
};

const formatDate = (value?: string | null) =>
  value
    ? new Date(value).toLocaleString("zh-CN", {
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "尚未发出";

function pageUrl(page: RawPage) {
  const activeLink = page.share_links.find(
    (link) =>
      link.token &&
      link.is_active !== false &&
      (!link.expires_at || new Date(link.expires_at).getTime() > Date.now()),
  );
  if (page.type === "PUBLIC_CATALOG" && page.public_slug)
    return `${SHOWROOM_BASE}/p/${page.public_slug}`;
  return activeLink?.token ? `${SHOWROOM_BASE}/s/${activeLink.token}` : "";
}

function isOwnerTestPage(page: RawPage) {
  return /\be2e\b|\btest\b|fixture|测试数据/i.test(
    [page.name, ...page.share_links.map((link) => link.recipient_name || link.label)].join(" "),
  );
}

function ownerError(error: unknown) {
  const message = error instanceof Error ? error.message : "操作没有完成";
  const details =
    error instanceof ApiError ? `${message} ${JSON.stringify(error.payload || {})}` : message;
  if (/localization|description|name|语言|文案/i.test(details))
    return "有产品的名称或说明还没有确认，请先整理产品后再发布。";
  if (/产品|products|演示/i.test(details))
    return "所选产品里还有不能发给客户的内容，请返回第一步重新检查。";
  if (/state|状态|transition/i.test(details)) return "图册状态已经变化，请刷新后再试。";
  if (error instanceof ApiError && error.status === 400)
    return "这份图册还不能发出，请返回检查客户名称和所选产品。";
  if (error instanceof ApiError && error.status >= 500)
    return "服务暂时没有响应，草稿已经保留，请稍后再试。";
  return message || "操作没有完成，请稍后再试。";
}

async function copyText(value: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return;
    }
  } catch {
    // Fall through to the browser-compatible copy path below.
  }
  const input = document.createElement("textarea");
  input.value = value;
  input.setAttribute("readonly", "");
  input.style.position = "fixed";
  input.style.opacity = "0";
  document.body.appendChild(input);
  input.select();
  document.execCommand("copy");
  input.remove();
}

function ProductThumb({ product }: { product: RawProduct }) {
  const asset = product.assets.find(
    (item) =>
      item.mime_type.startsWith("image/") &&
      ownerAssetCanBePublic(item) &&
      item.public_visibility === "PUBLIC",
  );
  const [src, setSrc] = useState("");
  useEffect(() => {
    let active = true;
    let objectUrl = "";
    if (!asset) return;
    void assetBlob(asset.id)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch(() => setSrc(""));
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [asset?.id]);
  return (
    <span className="owner-catalog-product-thumb" aria-hidden="true">
      {src ? <img src={src} alt="" /> : <Package />}
    </span>
  );
}

export function OwnerCatalogListPage() {
  const ctx = useShowra();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"PUBLISHED" | "PAUSED" | "DRAFT">("PUBLISHED");
  const normalizedQuery = query.trim().toLocaleLowerCase("zh-CN");
  const visiblePages = useMemo(
    () => ctx.pages.filter((page) => !isOwnerTestPage(page)),
    [ctx.pages],
  );
  const pages = useMemo(
    () =>
      visiblePages
        .filter((page) => page.status === status)
        .filter((page) => {
          if (!normalizedQuery) return true;
          return [page.name, ...page.share_links.map((link) => link.recipient_name || link.label)]
            .join(" ")
            .toLocaleLowerCase("zh-CN")
            .includes(normalizedQuery);
        })
        .sort((left, right) => right.updated_at.localeCompare(left.updated_at)),
    [normalizedQuery, status, visiblePages],
  );
  const counts = {
    PUBLISHED: visiblePages.filter((page) => page.status === "PUBLISHED").length,
    PAUSED: visiblePages.filter((page) => page.status === "PAUSED").length,
    DRAFT: visiblePages.filter((page) => page.status === "DRAFT").length,
  };
  return (
    <div className="owner-simple-page owner-catalog-list-page">
      <PageHeader
        eyebrow="产品与图册"
        title="客户图册"
        description="查看已经发出的图册，或用三步给一个客户发新图册。"
        actions={
          <Link className="button primary" to="/pages/new">
            <Send /> 发新图册
          </Link>
        }
      />
      <section className="panel owner-catalog-toolbar" aria-label="筛选客户图册">
        <div className="owner-catalog-statuses" role="group" aria-label="图册状态">
          {(
            [
              ["PUBLISHED", "正在使用"],
              ["PAUSED", "已暂停"],
              ["DRAFT", "尚未发出"],
            ] as const
          ).map(([value, label]) => (
            <button
              type="button"
              className={status === value ? "active" : ""}
              aria-pressed={status === value}
              onClick={() => setStatus(value)}
              key={value}
            >
              {label} <span>{counts[value]}</span>
            </button>
          ))}
        </div>
        <label className="owner-catalog-search">
          <Search />
          <span className="sr-only">搜索图册或客户</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索图册或客户"
          />
        </label>
      </section>
      {pages.length ? (
        <div className="owner-catalog-cards">
          {pages.map((page) => {
            const recipient = page.share_links.find((link) => link.recipient_name)?.recipient_name;
            return (
              <article className="panel" key={page.id}>
                <span className="owner-catalog-card-icon">
                  <FileStack />
                </span>
                <div>
                  <span className="owner-catalog-card-title">
                    <h2>{page.name || "未命名图册"}</h2>
                    <Badge
                      tone={
                        page.status === "PUBLISHED"
                          ? "success"
                          : page.status === "PAUSED"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {pageStatusLabel[page.status] || "待处理"}
                    </Badge>
                  </span>
                  <p>
                    {page.type === "PUBLIC_CATALOG"
                      ? "长期公开图册"
                      : `发给：${recipient || "客户名称待补充"}`}
                  </p>
                  <small>
                    {page.product_count} 个产品 · 最近更新 {formatDate(page.updated_at)}
                  </small>
                </div>
                <Link className="button secondary" to={`/pages/${page.id}`}>
                  {page.status === "PUBLISHED"
                    ? "打开并分享"
                    : page.status === "PAUSED"
                      ? "查看并恢复"
                      : "继续完成"}
                  <ArrowRight />
                </Link>
              </article>
            );
          })}
        </div>
      ) : (
        <EmptyState
          title={query ? "没有找到相符的图册" : `${pageStatusLabel[status]}的图册还没有`}
          description={
            query ? "换一个图册名称或客户名称再试。" : "需要时可以从右上角发一份新图册。"
          }
          action={
            !query ? (
              <Link className="button primary" to="/pages/new">
                发新图册
              </Link>
            ) : undefined
          }
        />
      )}
    </div>
  );
}

type OwnerCatalogDraft = {
  step: number;
  selected: string[];
  recipient: string;
  title: string;
  intro: string;
  responseDays: number;
  titleTouched?: boolean;
  createdPageId?: string;
};

export function OwnerCatalogWizardPage() {
  const ctx = useShowra();
  const editedPageId = /^\/pages\/[\w-]+\/edit$/.test(window.location.pathname)
    ? window.location.pathname.split("/")[2]
    : "";
  const editedPage = ctx.pages.find((page) => page.id === editedPageId);
  const draftKey = `showra_owner_catalog_v1_${ctx.organization?.id || "unknown"}_${editedPageId || "new"}`;
  const storedDraft = useMemo(() => {
    try {
      return JSON.parse(localStorage.getItem(draftKey) || "null") as OwnerCatalogDraft | null;
    } catch {
      return null;
    }
  }, [draftKey]);
  const firstRecipient = editedPage?.share_links.find(
    (link) => link.recipient_name,
  )?.recipient_name;
  const initialConfiguration = editedPage?.configuration || {};
  const [step, setStep] = useState(() => storedDraft?.step ?? 0);
  const [selected, setSelected] = useState<string[]>(() => {
    const ids =
      storedDraft?.selected || editedPage?.page_products.map((entry) => entry.product.id) || [];
    return ids.filter((id) => {
      const product = ctx.products.find((item) => item.id === id);
      return product && ownerProductReadyReasons(product).length === 0;
    });
  });
  const [recipient, setRecipient] = useState(() => storedDraft?.recipient || firstRecipient || "");
  const [title, setTitle] = useState(
    () => storedDraft?.title || editedPage?.name || "客户产品图册",
  );
  const [titleTouched, setTitleTouched] = useState(
    () => storedDraft?.titleTouched ?? Boolean(editedPage?.name),
  );
  const [intro, setIntro] = useState(
    () =>
      storedDraft?.intro ||
      String(initialConfiguration.hero_description || "这是我们为您挑选的产品，欢迎随时询价。"),
  );
  const [responseDays, setResponseDays] = useState(
    () =>
      storedDraft?.responseDays ||
      Math.max(1, Math.ceil(Number(initialConfiguration.response_hours || 24) / 24)),
  );
  const [createdPageId, setCreatedPageId] = useState(
    () => storedDraft?.createdPageId || editedPageId || "",
  );
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [successUrl, setSuccessUrl] = useState("");
  const [successMessage, setSuccessMessage] = useState("");
  const createPageKey = useRef(idempotencyKey("owner-catalog"));
  const createLinkKey = useRef(idempotencyKey("owner-catalog-link"));
  const language = ctx.organization?.default_language || "zh-CN";
  const currency = ctx.organization?.default_currency || "CNY";
  const isChinese = language !== "en";
  const responseHours = Math.max(1, Math.min(3, responseDays)) * 24;
  const responsePromise = isChinese
    ? `我们会在 ${responseDays} 天内回复您的询价。`
    : `We will reply within ${responseDays} day${responseDays === 1 ? "" : "s"}.`;

  useEffect(() => {
    if (successUrl) return;
    const draft: OwnerCatalogDraft = {
      step,
      selected,
      recipient,
      title,
      intro,
      responseDays,
      titleTouched,
      createdPageId: createdPageId || undefined,
    };
    localStorage.setItem(draftKey, JSON.stringify(draft));
  }, [
    createdPageId,
    draftKey,
    intro,
    recipient,
    responseDays,
    selected,
    step,
    successUrl,
    title,
    titleTouched,
  ]);

  useEffect(() => {
    if (step > 0 && selected.length === 0) setStep(0);
  }, [selected.length, step]);

  const products = useMemo(
    () =>
      ctx.products
        .filter((product) => (product.commercial_terms || {})._demo_data !== true)
        .map((product) => ({ product, reasons: ownerProductReadyReasons(product) }))
        .filter(({ product }) => {
          if (!query.trim()) return true;
          return [product.name?.value, product.model_number?.value]
            .join(" ")
            .toLocaleLowerCase("zh-CN")
            .includes(query.trim().toLocaleLowerCase("zh-CN"));
        })
        .sort((left, right) => {
          if (!left.reasons.length && right.reasons.length) return -1;
          if (left.reasons.length && !right.reasons.length) return 1;
          return right.product.updated_at.localeCompare(left.product.updated_at);
        }),
    [ctx.products, query],
  );
  const selectedProducts = selected
    .map((id) => ctx.products.find((product) => product.id === id))
    .filter((product): product is RawProduct => Boolean(product));
  const readyCount = products.filter((item) => !item.reasons.length).length;

  const goNext = () => {
    setError("");
    const selectionChanged = selected.some((id) => {
      const product = ctx.products.find((item) => item.id === id);
      return !product || ownerProductReadyReasons(product).length > 0;
    });
    if (!selected.length || selectionChanged) {
      setError("请至少选择一个可以发给客户的产品。");
      setStep(0);
      return;
    }
    if (step === 1) {
      if (!recipient.trim()) {
        setError("请填写客户或公司名称。");
        return;
      }
      if (!title.trim()) {
        setError("请填写图册名称。");
        return;
      }
      if (!intro.trim()) {
        setError("请写一句给客户看的介绍。");
        return;
      }
    }
    setStep((current) => Math.min(2, current + 1));
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const publish = async () => {
    const selectionChanged =
      !selected.length ||
      selected.some((id) => {
        const product = ctx.products.find((item) => item.id === id);
        return !product || ownerProductReadyReasons(product).length > 0;
      });
    if (selectionChanged) {
      setError("所选产品的资料已经变化，请返回第一步重新选择。");
      setStep(0);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const safeTitle = title.trim();
      const configuration = {
        downloads_allowed: true,
        ai_labels_visible: true,
        eyebrow: isChinese ? "为您准备的产品图册" : "SELECTED FOR YOU",
        hero_title: safeTitle,
        hero_description: intro.trim(),
        cta_label: isChinese ? "提交询价" : "Send inquiry",
        response_promise: responsePromise,
        response_hours: responseHours,
        visible_commercial_fields: [
          "price",
          "price_min",
          "price_max",
          "moq",
          "lead_time_days",
          "selling_points",
          "certifications",
        ],
        localizations: {
          [language]: {
            name: safeTitle,
            eyebrow: isChinese ? "为您准备的产品图册" : "SELECTED FOR YOU",
            hero_title: safeTitle,
            hero_description: intro.trim(),
            cta_label: isChinese ? "提交询价" : "Send inquiry",
            response_promise: responsePromise,
          },
        },
      };
      const payload = {
        name: safeTitle,
        type: "TARGETED",
        language,
        currency,
        tracking_level: "DETAILED",
        seo_index: false,
        configuration,
        page_products: selected.map((productId, position) => ({
          product_id: productId,
          position,
          is_visible: true,
        })),
      };
      let page: RawPage;
      if (createdPageId) {
        page = await ctx.api<RawPage>(`/pages/${createdPageId}`, {
          method: "PATCH",
          body: JSON.stringify(payload),
        });
      } else {
        page = await ctx.api<RawPage>("/pages", {
          method: "POST",
          body: JSON.stringify(payload),
          idempotencyKey: createPageKey.current,
        });
        setCreatedPageId(page.id);
      }
      let link = page.share_links.find(
        (item) =>
          item.token &&
          item.is_active !== false &&
          (!item.expires_at || new Date(item.expires_at).getTime() > Date.now()),
      );
      if (!link) {
        link = await ctx.api<RawPage["share_links"][number]>(`/pages/${page.id}/links`, {
          method: "POST",
          body: JSON.stringify({
            label: `${recipient.trim()}图册`,
            recipient_name: recipient.trim(),
            source: "DIRECT",
            campaign: "",
            is_active: true,
          }),
          idempotencyKey: createLinkKey.current,
        });
      } else if (link.recipient_name !== recipient.trim()) {
        link = await ctx.api<RawPage["share_links"][number]>(`/pages/${page.id}/links/${link.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            label: `${recipient.trim()}图册`,
            recipient_name: recipient.trim(),
            is_active: true,
          }),
        });
      }
      if (page.status === "DRAFT")
        await ctx.api(`/pages/${page.id}/publish`, { method: "POST", body: "{}" });
      else if (page.status === "PAUSED")
        await ctx.api(`/pages/${page.id}/resume`, { method: "POST", body: "{}" });
      const url = `${SHOWROOM_BASE}/s/${link.token}`;
      setSuccessUrl(url);
      localStorage.removeItem(draftKey);
      await ctx.refresh();
    } catch (publishError) {
      setError(ownerError(publishError));
    } finally {
      setBusy(false);
    }
  };

  const copyLink = async () => {
    await copyText(successUrl);
    setSuccessMessage("客户链接已经复制，可以直接粘贴发送。 ");
  };
  const shareLink = async () => {
    if (navigator.share) {
      try {
        await navigator.share({ title, text: `这是为您准备的产品图册：${title}`, url: successUrl });
        setSuccessMessage("已经打开手机分享菜单。");
        return;
      } catch (shareError) {
        if ((shareError as DOMException)?.name === "AbortError") return;
      }
    }
    await copyLink();
  };

  if (editedPageId && !editedPage)
    return (
      <EmptyState
        title="没有找到这份图册"
        description="图册可能已经移除，或不属于当前企业。"
        action={
          <Link className="button secondary" to="/pages">
            返回客户图册
          </Link>
        }
      />
    );

  if (successUrl)
    return (
      <div className="owner-simple-page owner-catalog-success">
        <section className="panel">
          <span className="owner-catalog-success-icon">
            <CheckCircle2 />
          </span>
          <p className="eyebrow">已经发好</p>
          <h1>{title}</h1>
          <p>{recipient} 的客户链接已经生成。复制后可以发到微信、短信或邮件，客户无需登录。</p>
          <div className="owner-catalog-success-link">
            <span>客户链接</span>
            <strong>{successUrl}</strong>
          </div>
          {successMessage && (
            <p className="owner-catalog-success-message" role="status">
              <Check /> {successMessage}
            </p>
          )}
          <div className="owner-catalog-success-actions">
            <Button onClick={() => void copyLink()}>
              <Clipboard /> 复制客户链接
            </Button>
            <Button variant="secondary" onClick={() => void shareLink()}>
              <Send /> 用手机发送
            </Button>
            <a className="button secondary" href={successUrl} target="_blank" rel="noreferrer">
              <ExternalLink /> 打开客户页面
            </a>
            <button
              type="button"
              className="button ghost"
              onClick={() => {
                window.open(successUrl, "_blank", "noopener,noreferrer");
                setSuccessMessage("已打开客户页面；在浏览器菜单中选择“打印”，即可存为 PDF。");
              }}
            >
              <Printer /> 打开后打印或存 PDF
            </button>
          </div>
          <Link className="owner-catalog-back-link" to="/pages">
            返回客户图册
          </Link>
        </section>
      </div>
    );

  return (
    <div className="owner-simple-page owner-catalog-wizard">
      <div className="crumbs">
        <Link to="/pages">
          <ArrowLeft /> 客户图册
        </Link>
        <ArrowRight /> {editedPage ? "继续完成图册" : "发新图册"}
      </div>
      <PageHeader
        eyebrow="产品与图册"
        title={editedPage ? "继续完成这份图册" : "给客户发一份图册"}
        description="一共三步：选产品、写给谁、确认发送。草稿会自动保留。"
      />
      <ol className="owner-catalog-steps" aria-label="发图册步骤">
        {["选择产品", "客户与内容", "确认发送"].map((label, index) => (
          <li className={step === index ? "active" : step > index ? "done" : ""} key={label}>
            <span>{step > index ? <Check /> : index + 1}</span>
            <strong>{label}</strong>
          </li>
        ))}
      </ol>
      <section className="panel owner-catalog-wizard-panel">
        {step === 0 && (
          <>
            <header className="owner-catalog-wizard-head">
              <div>
                <h2>选择要发给客户的产品</h2>
                <p>
                  {readyCount
                    ? `有 ${readyCount} 个产品已经准备好。没有准备好的产品会说明还差什么。`
                    : "目前还没有能直接发给客户的产品，请先整理一个产品。"}
                </p>
              </div>
              <span>{selected.length} 个已选</span>
            </header>
            <label className="owner-catalog-product-search">
              <Search />
              <span className="sr-only">搜索产品</span>
              <input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索产品名称或型号"
              />
            </label>
            <div className="owner-catalog-product-list">
              {products.map(({ product, reasons }) => {
                const checked = selected.includes(product.id);
                const disabled = reasons.length > 0;
                return (
                  <article
                    className={disabled ? "not-ready" : checked ? "selected" : ""}
                    key={product.id}
                  >
                    <label>
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={disabled}
                        onChange={(event) =>
                          setSelected((current) =>
                            event.target.checked
                              ? [...current, product.id]
                              : current.filter((id) => id !== product.id),
                          )
                        }
                      />
                      <ProductThumb product={product} />
                      <span>
                        <strong>{product.name?.value || "产品名称待补充"}</strong>
                        <small>{product.model_number?.value || "没有填写型号"}</small>
                        {disabled ? (
                          <em>{reasons.slice(0, 2).join("；")}</em>
                        ) : (
                          <em className="ready">已经可以发给客户</em>
                        )}
                      </span>
                    </label>
                    {disabled && (product.commercial_terms || {})._demo_data !== true && (
                      <Link to={`/products/${product.id}`}>去整理</Link>
                    )}
                  </article>
                );
              })}
            </div>
            {!products.length && (
              <EmptyState title="没有找到这个产品" description="换一个产品名称或型号再试。" />
            )}
          </>
        )}
        {step === 1 && (
          <div className="owner-catalog-copy-step">
            <header className="owner-catalog-wizard-head">
              <div>
                <h2>写清楚发给谁</h2>
                <p>只填客户看得懂的内容，其余设置由系统按安全默认值处理。</p>
              </div>
            </header>
            <div className="owner-catalog-form">
              <label>
                <span>
                  客户或公司名称 <b>*</b>
                </span>
                <input
                  value={recipient}
                  onChange={(event) => {
                    const value = event.target.value;
                    setRecipient(value);
                    if (!titleTouched)
                      setTitle(value.trim() ? `${value.trim()}产品图册` : "客户产品图册");
                  }}
                  placeholder="例如：广州华丰贸易"
                  autoComplete="organization"
                />
                <small>客户打开图册时不会看到后台信息。</small>
              </label>
              <label>
                <span>
                  图册名称 <b>*</b>
                </span>
                <input
                  value={title}
                  onChange={(event) => {
                    setTitleTouched(true);
                    setTitle(event.target.value);
                  }}
                  placeholder="例如：华丰贸易空调配件图册"
                />
              </label>
              <label className="wide">
                <span>
                  给客户的一句话 <b>*</b>
                </span>
                <textarea
                  value={intro}
                  onChange={(event) => setIntro(event.target.value)}
                  maxLength={160}
                  placeholder="例如：这是按您的需求挑选的产品，价格和交期欢迎直接询问。"
                />
                <small>{intro.length}/160 字</small>
              </label>
              <fieldset className="wide">
                <legend>承诺多久回复</legend>
                <div className="owner-catalog-response-options">
                  {[1, 2, 3].map((days) => (
                    <label className={responseDays === days ? "active" : ""} key={days}>
                      <input
                        type="radio"
                        name="response-days"
                        checked={responseDays === days}
                        onChange={() => setResponseDays(days)}
                      />
                      {days} 天内回复
                    </label>
                  ))}
                </div>
              </fieldset>
            </div>
          </div>
        )}
        {step === 2 && (
          <div className="owner-catalog-review-step">
            <header className="owner-catalog-wizard-head">
              <div>
                <h2>确认后就可以发给客户</h2>
                <p>请最后看一遍客户、产品和封面内容。</p>
              </div>
            </header>
            <div className="owner-catalog-review-layout">
              <div className="owner-catalog-review-facts">
                <dl>
                  <div>
                    <dt>发给</dt>
                    <dd>{recipient}</dd>
                  </div>
                  <div>
                    <dt>产品数量</dt>
                    <dd>{selectedProducts.length} 个</dd>
                  </div>
                  <div>
                    <dt>客户语言</dt>
                    <dd>{isChinese ? "中文" : "英文"}</dd>
                  </div>
                  <div>
                    <dt>回复承诺</dt>
                    <dd>{responseDays} 天内</dd>
                  </div>
                </dl>
                <div className="owner-catalog-review-products">
                  <strong>客户会看到这些产品</strong>
                  {selectedProducts.map((product) => (
                    <span key={product.id}>
                      <Check /> {product.name?.value || "产品名称待补充"}
                    </span>
                  ))}
                </div>
              </div>
              <div className="owner-catalog-buyer-preview" aria-label="客户页面预览">
                <small>客户看到的封面</small>
                <p>{isChinese ? "为您准备的产品图册" : "SELECTED FOR YOU"}</p>
                <h3>{title}</h3>
                <span>{intro}</span>
                <button type="button" tabIndex={-1}>
                  {isChinese ? "提交询价" : "Send inquiry"}
                </button>
                <em>{responsePromise}</em>
              </div>
            </div>
          </div>
        )}
        {error && (
          <p className="owner-catalog-error" role="alert">
            <AlertTriangle /> {error}
          </p>
        )}
        <footer className="owner-catalog-wizard-actions">
          {step > 0 ? (
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() => {
                setError("");
                setStep((current) => Math.max(0, current - 1));
              }}
            >
              <ArrowLeft /> 上一步
            </Button>
          ) : (
            <Link className="button secondary" to="/pages">
              取消
            </Link>
          )}
          {step < 2 ? (
            <Button onClick={goNext} disabled={step === 0 && !selected.length}>
              {step === 0 ? "下一步：填写客户" : "下一步：确认发送"} <ArrowRight />
            </Button>
          ) : (
            <Button onClick={() => void publish()} disabled={busy}>
              <Send /> {busy ? "正在生成客户链接…" : "确认发布并生成链接"}
            </Button>
          )}
        </footer>
      </section>
    </div>
  );
}

export function OwnerCatalogDetailPage() {
  const ctx = useShowra();
  const page = ctx.pages.find((item) => item.id === currentRecordId());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  if (!page)
    return (
      <EmptyState
        title="没有找到这份图册"
        description="图册可能已经移除，或不属于当前企业。"
        action={
          <Link className="button secondary" to="/pages">
            返回客户图册
          </Link>
        }
      />
    );
  const url = pageUrl(page);
  const recipient = page.share_links.find((link) => link.recipient_name)?.recipient_name;
  const transition = async (action: "publish" | "resume" | "pause") => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await ctx.api(`/pages/${page.id}/${action}`, { method: "POST", body: "{}" });
      await ctx.refresh();
      setMessage(
        action === "pause"
          ? "图册已暂停，原来的客户链接暂时不能打开。"
          : "图册已经可以继续发给客户。 ",
      );
    } catch (transitionError) {
      setError(ownerError(transitionError));
    } finally {
      setBusy(false);
    }
  };
  const copy = async () => {
    if (!url) return;
    await copyText(url);
    setMessage("客户链接已经复制，可以直接粘贴发送。 ");
  };
  return (
    <div className="owner-simple-page owner-catalog-detail">
      <div className="crumbs">
        <Link to="/pages">
          <ArrowLeft /> 客户图册
        </Link>
        <ArrowRight /> {page.name}
      </div>
      <PageHeader
        eyebrow={page.type === "PUBLIC_CATALOG" ? "长期公开图册" : "客户专属图册"}
        title={page.name || "未命名图册"}
        description={
          page.type === "PUBLIC_CATALOG"
            ? "这份图册面向所有拿到公开链接的客户。"
            : `发给：${recipient || "客户名称待补充"}`
        }
        actions={
          page.status === "PUBLISHED" && url ? (
            <Button onClick={() => void copy()}>
              <Clipboard /> 复制客户链接
            </Button>
          ) : page.status === "PAUSED" ? (
            <Button onClick={() => void transition("resume")} disabled={busy}>
              <CheckCircle2 /> {busy ? "正在恢复…" : "重新开放"}
            </Button>
          ) : page.type === "TARGETED" ? (
            <Link className="button primary" to={`/pages/${page.id}/edit`}>
              <PencilLine /> 继续完成
            </Link>
          ) : (
            <Link className="button primary" to="/pages/new">
              <Send /> 发一份客户图册
            </Link>
          )
        }
      />
      {message && (
        <p className="owner-catalog-detail-message" role="status">
          <CheckCircle2 /> {message}
        </p>
      )}
      {error && (
        <p className="owner-catalog-error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      <div className="owner-catalog-detail-grid">
        <section className="panel owner-catalog-detail-summary">
          <header>
            <h2>图册情况</h2>
            <Badge
              tone={
                page.status === "PUBLISHED"
                  ? "success"
                  : page.status === "PAUSED"
                    ? "warning"
                    : "neutral"
              }
            >
              {pageStatusLabel[page.status] || "待处理"}
            </Badge>
          </header>
          <dl>
            <div>
              <dt>产品</dt>
              <dd>{page.product_count} 个</dd>
            </div>
            <div>
              <dt>客户语言</dt>
              <dd>{page.language === "en" ? "英文" : "中文"}</dd>
            </div>
            <div>
              <dt>最近更新</dt>
              <dd>{formatDate(page.updated_at)}</dd>
            </div>
          </dl>
          <div className="owner-catalog-detail-actions">
            {page.status === "PUBLISHED" && url && (
              <a className="button secondary" href={url} target="_blank" rel="noreferrer">
                <ExternalLink /> 打开客户页面
              </a>
            )}
            {page.type === "TARGETED" && (
              <Link className="button secondary" to={`/pages/${page.id}/edit`}>
                <PencilLine /> 修改图册
              </Link>
            )}
            {page.status === "PUBLISHED" && (
              <Button variant="ghost" onClick={() => void transition("pause")} disabled={busy}>
                <PauseCircle /> 暂停客户访问
              </Button>
            )}
          </div>
        </section>
        <section className="panel owner-catalog-detail-products">
          <header>
            <h2>图册里的产品</h2>
            <span>{page.page_products.length} 个</span>
          </header>
          {page.page_products.length ? (
            page.page_products.map((entry) => (
              <Link to={`/products/${entry.product.id}`} key={entry.id}>
                <ProductThumb product={entry.product} />
                <span>
                  <strong>{entry.product.name?.value || "产品名称待补充"}</strong>
                  <small>{entry.product.model_number?.value || "没有填写型号"}</small>
                </span>
                <ArrowRight />
              </Link>
            ))
          ) : (
            <EmptyState
              title="还没有选择产品"
              description="继续完成图册时，先选择要发给客户的产品。"
            />
          )}
        </section>
      </div>
    </div>
  );
}
