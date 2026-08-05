import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  FileImage,
  Image as ImageIcon,
  LoaderCircle,
  PackageCheck,
  Save,
  Tag,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  ApiError,
  assetBlob,
  idempotencyKey,
  useShowra,
  type RawCategory,
  type RawProduct,
} from "../api";
import { Badge, Button, EmptyState, PageHeader } from "../components";
import { ownerAssetCanBePublic, ownerCustomerImageCount } from "../owner-product-readiness";
import { Link } from "../router";

type OwnerProductWorkflowProps = {
  productId?: string;
  onCreated?: (productId: string) => void;
};

type Notice = {
  kind: "success" | "error";
  text: string;
};

const productStatuses: Record<string, string> = {
  DRAFT: "资料刚建立",
  PROCESSING: "资料整理中",
  NEEDS_INPUT: "还需要补资料",
  NEEDS_REVIEW: "可以确认公开",
  ACTIVE: "客户可以看到",
  PAUSED: "已暂停展示",
  ARCHIVED: "已归档",
};

const currencies = ["CNY", "USD", "EUR"];

const ownerImageTypeLabels: Record<string, string> = {
  WHITE_BACKGROUND: "白底图",
  SCENE_IMAGE: "场景图",
  DETAIL_IMAGE: "细节图",
  DIMENSION_IMAGE: "尺寸图",
  PACKAGING_IMAGE: "包装图",
  CHANNEL_PACK_IMAGE: "渠道图",
};

function ownerImageTypeLabel(asset: RawProduct["assets"][number], short = false) {
  const label = ownerImageTypeLabels[String(asset.type)] || "产品图片";
  return short ? label.replace("图片", "图") : label;
}

function isGeneratedReviewImage(asset: RawProduct["assets"][number]) {
  return (
    asset.generated === true &&
    asset.mime_type.startsWith("image/") &&
    String(asset.type) !== "ORIGINAL_IMAGE"
  );
}

function ownerImageStatus(asset: RawProduct["assets"][number]) {
  if (ownerAssetCanBePublic(asset) && String(asset.public_visibility) === "PUBLIC")
    return { label: "客户可见", tone: "success" };
  if (isGeneratedReviewImage(asset)) {
    if (String(asset.qa_status) === "NEEDS_REVIEW") return { label: "待确认", tone: "warning" };
    if (String(asset.qa_status) === "PASSED") return { label: "已确认", tone: "success" };
    if (String(asset.qa_status) === "FAILED") return { label: "不用", tone: "danger" };
    return { label: "生成中", tone: "info" };
  }
  return ownerAssetCanBePublic(asset)
    ? { label: "可以使用", tone: "neutral" }
    : { label: "检查中", tone: "info" };
}

function productIdFromPath() {
  const match = window.location.pathname.match(/^\/products\/([^/]+)/);
  return match?.[1] && match[1] !== "new" ? match[1] : "";
}

function formValue(value: unknown) {
  return value == null ? "" : String(value);
}

function fact(value: string) {
  return {
    value,
    source_type: "declared",
    evidence_ids: [],
    confidence: 0,
    confirmation_status: "unconfirmed",
  };
}

function cleanCommercialTerms(terms: Record<string, unknown>, currency: string) {
  return {
    ...Object.fromEntries(Object.entries(terms).filter(([key]) => !key.startsWith("_"))),
    currency,
  };
}

function numericValue(value: string) {
  return value.trim() === "" ? null : Number(value);
}

function sellingPointValues(value: string) {
  return value
    .split(/[\n,，;；]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function ownerErrorMessage(error: unknown) {
  if (!(error instanceof Error)) return "这次操作没有完成，请稍后再试。";
  if (error instanceof ApiError) {
    if (error.status === 403) return "当前账号不能整理产品，请联系企业负责人。";
    if (error.status === 404) return "没有找到这个产品，它可能已经被移除。";
    if (error.status >= 500) return "系统暂时没有完成这次操作，请稍后再试。";
  }

  const message = error.message;
  if (/Transition from|DRAFT|PROCESSING|NEEDS_INPUT/i.test(message))
    return "产品资料还在整理，内容已经保存；整理完成后即可给客户看。";
  if (/PAUSED.*ACTIVE|resume/i.test(message)) return "产品暂时未能恢复展示，请刷新后再试。";

  const translated = message
    .replaceAll("price_min", "最低价格")
    .replaceAll("price_max", "最高价格")
    .replaceAll("lead_time_days", "交付天数")
    .replaceAll("moq", "最小起订量")
    .replaceAll("商品", "产品")
    .replaceAll("public_visibility", "图片公开状态")
    .replace(/HTTP\s*\d+/gi, "系统响应异常")
    .trim();

  if (!translated || /[A-Z_]{4,}/.test(translated))
    return "这次操作没有完成，请检查填写内容后再试。";
  return translated;
}

function OwnerProductImage({
  asset,
  alt,
  compact = false,
}: {
  asset: RawProduct["assets"][number];
  alt: string;
  compact?: boolean;
}) {
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    let objectUrl = "";
    setUrl("");
    setFailed(false);
    void assetBlob(asset.id)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [asset.id]);

  if (!url)
    return (
      <span
        className={compact ? "asset-empty compact" : "asset-empty"}
        style={compact ? undefined : { display: "grid", gap: 8, placeItems: "center" }}
      >
        {failed ? <AlertTriangle /> : <FileImage />}
        {!compact && <small>{failed ? "图片暂时无法显示" : "正在准备图片"}</small>}
      </span>
    );

  return (
    <img
      className={compact ? "asset-image compact" : "asset-image"}
      src={url}
      alt={alt}
      loading={compact ? "lazy" : "eager"}
      style={
        compact
          ? {
              width: "100%",
              height: "100%",
              padding: 4,
              background: "#fff",
              objectFit: "contain",
            }
          : {
              width: "100%",
              maxWidth: "100%",
              maxHeight: "100%",
              objectFit: "contain",
            }
      }
    />
  );
}

export function OwnerProductWorkflowPage({ productId, onCreated }: OwnerProductWorkflowProps = {}) {
  const ctx = useShowra();
  const routedProductId = productId || productIdFromPath();
  const [createdProductId, setCreatedProductId] = useState("");
  const activeProductId = createdProductId || routedProductId;
  const product = ctx.products.find((item) => item.id === activeProductId);
  const isNew = !activeProductId;

  const [name, setName] = useState("");
  const [model, setModel] = useState("");
  const [noModel, setNoModel] = useState(false);
  const [categoryId, setCategoryId] = useState("");
  const [newCategoryName, setNewCategoryName] = useState("");
  const [description, setDescription] = useState("");
  const [sellingPoints, setSellingPoints] = useState("");
  const [currency, setCurrency] = useState(ctx.organization?.default_currency || "CNY");
  const [priceMin, setPriceMin] = useState("");
  const [priceMax, setPriceMax] = useState("");
  const [moq, setMoq] = useState("");
  const [leadTimeDays, setLeadTimeDays] = useState("");
  const [selectedImageId, setSelectedImageId] = useState("");
  const [imageBusyId, setImageBusyId] = useState("");
  const [reviewBusyId, setReviewBusyId] = useState("");
  const [rejectConfirmId, setRejectConfirmId] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const createProductKey = useRef(idempotencyKey("owner-product"));
  const createCategoryKey = useRef(idempotencyKey("owner-category"));

  useEffect(() => {
    if (!product) return;
    setName(formValue(product.name.value));
    setModel(formValue(product.model_number.value));
    setNoModel(
      !String(product.model_number.value || "").trim() &&
        product.model_number.confirmation_status === "unknown",
    );
    setCategoryId(product.category_id || "");
    setDescription(formValue(product.description.value));
    setSellingPoints(product.selling_points.join("\n"));
    setCurrency(
      formValue(product.commercial_terms.currency) || ctx.organization?.default_currency || "CNY",
    );
    setPriceMin(formValue(product.commercial_terms.price_min));
    setPriceMax(formValue(product.commercial_terms.price_max));
    setMoq(formValue(product.commercial_terms.moq));
    setLeadTimeDays(formValue(product.commercial_terms.lead_time_days));
  }, [product?.id, product?.updated_at]);

  const images = useMemo(
    () =>
      product?.assets.filter(
        (asset) => asset.mime_type.startsWith("image/") && asset.type !== "ORIGINAL_IMAGE",
      ) || [],
    [product?.assets],
  );
  const pendingReviewImages = useMemo(
    () =>
      images.filter(
        (asset) => isGeneratedReviewImage(asset) && String(asset.qa_status) === "NEEDS_REVIEW",
      ),
    [images],
  );
  const selectedImage = images.find((asset) => asset.id === selectedImageId) || images[0] || null;

  useEffect(() => {
    if (!selectedImageId || !images.some((asset) => asset.id === selectedImageId))
      setSelectedImageId(pendingReviewImages[0]?.id || images[0]?.id || "");
  }, [images, pendingReviewImages, selectedImageId]);

  if (activeProductId && !product)
    return (
      <EmptyState
        title="没有找到这个产品"
        description="产品可能已经移除，或不属于当前企业。"
        action={
          <Link className="button secondary" to="/products">
            返回产品资料
          </Link>
        }
      />
    );

  const validate = (makePublic: boolean) => {
    if (!name.trim()) return "请先填写产品名称。";
    if (!noModel && !model.trim()) return "请填写型号，或勾选“此产品没有型号”。";
    if (makePublic && !categoryId && !newCategoryName.trim())
      return "请选择产品分类；没有现成分类时，可以直接输入一个新分类。";
    if (makePublic && !description.trim()) return "请填写一段产品说明，让客户知道它适合做什么。";
    if (makePublic && product && visibleImages === 0)
      return "请至少选择一张已经检查合格的处理图给客户看。";

    const numbers = [
      [priceMin, "最低价格"],
      [priceMax, "最高价格"],
      [moq, "最小起订量"],
      [leadTimeDays, "交付天数"],
    ] as const;
    for (const [value, label] of numbers) {
      if (value.trim() && (!Number.isFinite(Number(value)) || Number(value) < 0))
        return `${label}应填写为不小于 0 的数字。`;
    }
    if (leadTimeDays.trim() && !Number.isInteger(Number(leadTimeDays)))
      return "交付天数请填写整数。";
    if (priceMin.trim() && priceMax.trim() && Number(priceMin) > Number(priceMax))
      return "最低价格不能高于最高价格。";
    return "";
  };

  const createProduct = async (resolvedCategoryId: string) => {
    const created = await ctx.api<RawProduct>("/products", {
      method: "POST",
      idempotencyKey: createProductKey.current,
      body: JSON.stringify({
        capture_profile: "FAST",
        name: fact(name.trim()),
        model_number: fact(noModel ? "" : model.trim()),
        description: fact(description.trim()),
        category_id: resolvedCategoryId || null,
        commercial_terms: { currency },
      }),
    });
    return created;
  };

  const saveConfirmedFacts = async (target: RawProduct, resolvedCategoryId: string) => {
    const publicTerms = cleanCommercialTerms(target.commercial_terms, currency);
    await ctx.api(`/products/${target.id}`, {
      method: "PATCH",
      body: JSON.stringify({
        category_id: resolvedCategoryId || null,
        commercial_terms: publicTerms,
      }),
    });

    await ctx.api(`/products/${target.id}/facts/name`, {
      method: "POST",
      body: JSON.stringify({ value: name.trim(), confirmation_status: "confirmed" }),
    });
    await ctx.api(`/products/${target.id}/facts/model_number`, {
      method: "POST",
      body: JSON.stringify({
        value: noModel ? null : model.trim(),
        confirmation_status: noModel ? "unknown" : "confirmed",
      }),
    });
    await ctx.api(`/products/${target.id}/facts/description`, {
      method: "POST",
      body: JSON.stringify({
        value: description.trim() || null,
        confirmation_status: description.trim() ? "confirmed" : "unknown",
      }),
    });

    const commercialFacts: Array<[string, number | null]> = [
      ["price_min", numericValue(priceMin)],
      ["price_max", numericValue(priceMax)],
      ["moq", numericValue(moq)],
      ["lead_time_days", numericValue(leadTimeDays)],
    ];
    for (const [field, value] of commercialFacts) {
      await ctx.api(`/products/${target.id}/commercial-facts/${field}`, {
        method: "POST",
        body: JSON.stringify({
          value,
          confirmation_status: value == null ? "unknown" : "confirmed",
          source_type: "declared",
        }),
      });
    }

    const points = sellingPointValues(sellingPoints);
    await ctx.api(`/products/${target.id}/commercial-facts/selling_points`, {
      method: "POST",
      body: JSON.stringify({
        value: points,
        confirmation_status: points.length ? "confirmed" : "unknown",
        source_type: "declared",
      }),
    });
  };

  const save = async (makePublic: boolean) => {
    const validationError = validate(makePublic);
    if (validationError) {
      setNotice({ kind: "error", text: validationError });
      return;
    }

    setBusy(true);
    setNotice(null);
    let target: RawProduct | null = null;
    const creatingNow = !product;
    try {
      let resolvedCategoryId = categoryId;
      if (!resolvedCategoryId && newCategoryName.trim()) {
        const category = await ctx.api<RawCategory>("/categories", {
          method: "POST",
          idempotencyKey: createCategoryKey.current,
          body: JSON.stringify({ display_name: newCategoryName.trim() }),
        });
        resolvedCategoryId = category.id;
        setCategoryId(category.id);
        setNewCategoryName("");
        createCategoryKey.current = idempotencyKey("owner-category");
      }
      target = product || (await createProduct(resolvedCategoryId));
      await saveConfirmedFacts(target, resolvedCategoryId);
      const latest = await ctx.api<RawProduct>(`/products/${target.id}`);

      if (makePublic) {
        if (latest.status === "NEEDS_REVIEW") {
          await ctx.api(`/products/${target.id}/publish`, {
            method: "POST",
            body: JSON.stringify({ reason: "负责人确认产品资料" }),
          });
          setNotice({ kind: "success", text: "产品已经可以给客户看。" });
        } else if (latest.status === "PAUSED") {
          await ctx.api(`/products/${target.id}/resume`, {
            method: "POST",
            body: JSON.stringify({ reason: "负责人恢复产品展示" }),
          });
          setNotice({ kind: "success", text: "产品已经恢复展示，客户可以看到。" });
        } else if (latest.status === "ACTIVE") {
          setNotice({ kind: "success", text: "修改已经保存，客户看到的资料已更新。" });
        } else if (latest.status === "ARCHIVED") {
          setNotice({ kind: "error", text: "这个产品已经归档，不能重新给客户看。" });
        } else {
          setNotice({
            kind: "success",
            text: "资料已经保存，系统整理完成后即可给客户看。",
          });
        }
      } else {
        setNotice({
          kind: "success",
          text:
            latest.status === "ACTIVE"
              ? "修改已经保存，客户看到的资料已更新。"
              : "产品资料已经保存。",
        });
      }
      await ctx.refresh();
      if (creatingNow) {
        setCreatedProductId(target.id);
        onCreated?.(target.id);
      }
    } catch (error) {
      await ctx.refresh();
      if (creatingNow && target) {
        setCreatedProductId(target.id);
        onCreated?.(target.id);
      }
      setNotice({ kind: "error", text: ownerErrorMessage(error) });
    } finally {
      setBusy(false);
    }
  };

  const updateImageVisibility = async (
    asset: RawProduct["assets"][number],
    showToCustomers: boolean,
  ) => {
    if (!product) return;
    setImageBusyId(asset.id);
    setNotice(null);
    try {
      await ctx.api(`/products/${product.id}/assets/${asset.id}/visibility`, {
        method: "POST",
        body: JSON.stringify({ public_visibility: showToCustomers ? "PUBLIC" : "PRIVATE" }),
      });
      await ctx.refresh();
      setNotice({
        kind: "success",
        text: showToCustomers ? "这张图片会展示给客户。" : "这张图片已改为仅企业内部可见。",
      });
    } catch (error) {
      setNotice({ kind: "error", text: ownerErrorMessage(error) });
    } finally {
      setImageBusyId("");
    }
  };

  const reviewGeneratedImage = async (
    asset: RawProduct["assets"][number],
    decision: "approve" | "reject",
  ) => {
    if (!product) return;
    setReviewBusyId(asset.id);
    setNotice(null);
    try {
      await ctx.api(`/products/${product.id}/assets/${asset.id}/image-review`, {
        method: "POST",
        body: JSON.stringify({ decision }),
      });
      setRejectConfirmId("");
      const nextPendingImage = pendingReviewImages.find((item) => item.id !== asset.id);
      if (nextPendingImage) setSelectedImageId(nextPendingImage.id);
      await ctx.refresh();
      setNotice({
        kind: "success",
        text:
          decision === "approve"
            ? "这张生成图已经确认。现在可以选择是否给客户看。"
            : "这张生成图已标记为不用，不会给客户看。",
      });
    } catch (error) {
      setNotice({ kind: "error", text: ownerErrorMessage(error) });
    } finally {
      setReviewBusyId("");
    }
  };

  const status = product ? productStatuses[product.status] || "等待处理" : "新产品";
  const visibleImages = product ? ownerCustomerImageCount(product) : 0;
  const currencyOptions = Array.from(new Set([...currencies, currency])).filter(Boolean);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void save(true);
  };

  return (
    <form className="owner-simple-page owner-record-detail" onSubmit={submit}>
      <div className="crumbs">
        <Link to="/products">
          <ArrowLeft /> 产品资料
        </Link>
      </div>
      <PageHeader
        eyebrow="产品与图册"
        title={isNew ? "整理新产品" : name || "整理产品"}
        description="把客户真正需要看的产品信息确认清楚；留空的内容不会自行编造。"
        actions={
          <>
            <Button variant="secondary" disabled={busy} onClick={() => void save(false)}>
              {busy ? <LoaderCircle className="spin" /> : <Save />}
              只保存
            </Button>
            <Button type="submit" disabled={busy}>
              {busy ? <LoaderCircle className="spin" /> : <PackageCheck />}
              保存并给客户看
            </Button>
          </>
        }
      />

      <div className="review-status">
        <Badge>{status}</Badge>
        {product && <span>{visibleImages} 张图片会展示给客户</span>}
      </div>

      {notice && (
        <div className={notice.kind === "error" ? "form-error" : "insight"} role="status">
          {notice.kind === "error" ? <AlertTriangle /> : <CheckCircle2 />}
          <span>{notice.text}</span>
          {notice.kind === "success" && product?.status === "ACTIVE" && (
            <Link className="button secondary" to="/pages/new">
              下一步：去发图册
            </Link>
          )}
        </div>
      )}

      {pendingReviewImages.length > 0 && (
        <section
          className="panel owner-pending-image-callout"
          aria-labelledby="pending-image-title"
        >
          <ImageIcon />
          <span>
            <h2 id="pending-image-title">{pendingReviewImages.length} 张新图等您确认</h2>
            <p>系统生成的图片需要您看一眼，确认无误后才能给客户看。</p>
          </span>
          <Button
            onClick={() => {
              setSelectedImageId(pendingReviewImages[0].id);
              window.requestAnimationFrame(() =>
                document.getElementById("owner-image-review-section")?.scrollIntoView({
                  behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
                    ? "auto"
                    : "smooth",
                  block: "start",
                }),
              );
            }}
          >
            现在确认
          </Button>
        </section>
      )}

      <div className="owner-record-detail-grid">
        <section className="panel owner-business-facts" style={{ minWidth: 0 }}>
          <header>
            <Tag />
            <h2>产品基本资料</h2>
          </header>
          <div className="editor-form" style={{ marginTop: 18 }}>
            <label className="wide">
              产品名称
              <input
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="例如 不锈钢离心泵"
              />
            </label>
            <label>
              型号
              <input
                value={model}
                disabled={noModel}
                onChange={(event) => setModel(event.target.value)}
                placeholder="例如 CP-200"
              />
            </label>
            <label>
              产品分类
              <select
                value={categoryId}
                onChange={(event) => {
                  setCategoryId(event.target.value);
                  if (event.target.value) setNewCategoryName("");
                }}
              >
                <option value="">请选择分类</option>
                {ctx.categories.map((category) => (
                  <option value={category.id} key={category.id}>
                    {category.display_name}
                  </option>
                ))}
              </select>
            </label>
            {!categoryId && (
              <label>
                没有合适分类？
                <input
                  value={newCategoryName}
                  onChange={(event) => setNewCategoryName(event.target.value)}
                  placeholder="直接输入新分类，例如 遥控器"
                />
              </label>
            )}
            <label className="wide asset-visibility-control">
              <input
                type="checkbox"
                checked={noModel}
                onChange={(event) => {
                  setNoModel(event.target.checked);
                  if (event.target.checked) setModel("");
                }}
              />
              <span>
                <strong>此产品没有型号</strong>
                <small>确认后，客户页面不会显示空型号。</small>
              </span>
            </label>
            <label className="wide">
              产品说明
              <textarea
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="用两三句话说明用途、特点和适用场景"
              />
            </label>
            <label className="wide">
              产品卖点
              <textarea
                value={sellingPoints}
                onChange={(event) => setSellingPoints(event.target.value)}
                placeholder={"每行写一个卖点\n例如：耐腐蚀\n维护方便"}
              />
              <small>每行一个，客户阅读更清楚。</small>
            </label>
          </div>
        </section>

        <section className="panel owner-business-facts" style={{ minWidth: 0 }}>
          <header>
            <PackageCheck />
            <h2>交易参考</h2>
          </header>
          <div className="editor-form" style={{ marginTop: 18 }}>
            <label>
              币种
              <select value={currency} onChange={(event) => setCurrency(event.target.value)}>
                {currencyOptions.map((item) => (
                  <option value={item} key={item}>
                    {item}
                  </option>
                ))}
              </select>
            </label>
            <label>
              最小起订量
              <input
                type="number"
                min="0"
                step="1"
                inputMode="numeric"
                value={moq}
                onChange={(event) => setMoq(event.target.value)}
                placeholder="例如 100"
              />
            </label>
            <label>
              最低价格
              <input
                type="number"
                min="0"
                step="any"
                inputMode="decimal"
                value={priceMin}
                onChange={(event) => setPriceMin(event.target.value)}
                placeholder="选填"
              />
            </label>
            <label>
              最高价格
              <input
                type="number"
                min="0"
                step="any"
                inputMode="decimal"
                value={priceMax}
                onChange={(event) => setPriceMax(event.target.value)}
                placeholder="选填"
              />
            </label>
            <label className="wide">
              交付天数
              <input
                type="number"
                min="0"
                step="1"
                inputMode="numeric"
                value={leadTimeDays}
                onChange={(event) => setLeadTimeDays(event.target.value)}
                placeholder="例如 15"
              />
            </label>
          </div>
          <p className="muted" style={{ margin: "16px 0 0" }}>
            不确定的内容可以留空。填写并保存后，视为负责人已经确认。
          </p>
        </section>

        <section
          id="owner-image-review-section"
          className="panel owner-business-facts"
          style={{ minWidth: 0, gridColumn: "1 / -1" }}
        >
          <header>
            <ImageIcon />
            <h2>图片整理</h2>
            <Badge tone={visibleImages ? "success" : "warning"}>
              {visibleImages ? `${visibleImages} 张已选择` : "还没有选择"}
            </Badge>
          </header>
          <p className="owner-image-help">
            原图只留作内部处理，不会展示；这里仅显示处理后的图片。系统生成的图片要先由您确认，再决定是否给客户看。
          </p>
          {!product ? (
            <div className="empty-state" style={{ minHeight: 180 }}>
              <ImageIcon />
              <strong>保存产品后再选择图片</strong>
              <p>原图不会在这里展示；已有的处理图会在完成后显示。</p>
            </div>
          ) : images.length && selectedImage ? (
            <div style={{ minWidth: 0, marginTop: 16 }}>
              <div className="main-product-visual owner-product-main-preview">
                <OwnerProductImage
                  asset={selectedImage}
                  alt={`${name || "产品"}图片 ${images.indexOf(selectedImage) + 1}`}
                />
                <span className="asset-label">
                  <ImageIcon /> {ownerImageTypeLabel(selectedImage)}
                </span>
              </div>
              <div className="thumbnail-row owner-image-thumbnails">
                {images.map((asset, index) => {
                  const assetStatus = ownerImageStatus(asset);
                  return (
                    <button
                      type="button"
                      className={selectedImage.id === asset.id ? "selected" : ""}
                      aria-label={`查看第 ${index + 1} 张${ownerImageTypeLabel(asset)}`}
                      aria-pressed={selectedImage.id === asset.id}
                      onClick={() => {
                        setSelectedImageId(asset.id);
                        setRejectConfirmId("");
                      }}
                      key={asset.id}
                    >
                      <span className="product-thumb actual">
                        <OwnerProductImage asset={asset} alt="" compact />
                      </span>
                      <strong>{ownerImageTypeLabel(asset, true)}</strong>
                      <Badge tone={assetStatus.tone}>{assetStatus.label}</Badge>
                    </button>
                  );
                })}
              </div>
              {isGeneratedReviewImage(selectedImage) &&
                String(selectedImage.qa_status) === "NEEDS_REVIEW" && (
                  <section
                    className="owner-image-review"
                    aria-labelledby="owner-image-review-title"
                  >
                    <span className="owner-image-step">第 1 步</span>
                    <div>
                      <h3 id="owner-image-review-title">请确认这张生成图</h3>
                      <p>请看产品外观、颜色和图片里的文字是否正确。</p>
                    </div>
                    {rejectConfirmId === selectedImage.id ? (
                      <div className="owner-image-review-confirm" role="alert">
                        <strong>确定不要这张图吗？</strong>
                        <small>确认后，它不会给客户看。</small>
                        <div>
                          <Button
                            variant="danger"
                            disabled={reviewBusyId === selectedImage.id}
                            onClick={() => void reviewGeneratedImage(selectedImage, "reject")}
                          >
                            {reviewBusyId === selectedImage.id && <LoaderCircle className="spin" />}
                            确认不要
                          </Button>
                          <Button
                            variant="ghost"
                            disabled={reviewBusyId === selectedImage.id}
                            onClick={() => setRejectConfirmId("")}
                          >
                            返回
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="owner-image-review-actions">
                        <Button
                          disabled={reviewBusyId === selectedImage.id}
                          onClick={() => void reviewGeneratedImage(selectedImage, "approve")}
                        >
                          {reviewBusyId === selectedImage.id ? (
                            <LoaderCircle className="spin" />
                          ) : (
                            <CheckCircle2 />
                          )}
                          可以使用
                        </Button>
                        <Button
                          variant="secondary"
                          disabled={reviewBusyId === selectedImage.id}
                          onClick={() => setRejectConfirmId(selectedImage.id)}
                        >
                          不要这张
                        </Button>
                      </div>
                    )}
                  </section>
                )}
              {isGeneratedReviewImage(selectedImage) &&
                String(selectedImage.qa_status) === "PASSED" && (
                  <div className="owner-image-reviewed" role="status">
                    <CheckCircle2 />
                    <span>
                      <strong>这张生成图已经确认</strong>
                      <small>下面再决定是否给客户看。</small>
                    </span>
                  </div>
                )}
              <div className="asset-actions">
                <span className="owner-image-step">第 2 步</span>
                <label
                  className="asset-visibility-control"
                  title={
                    !ownerAssetCanBePublic(selectedImage) &&
                    String(selectedImage.public_visibility) !== "PUBLIC"
                      ? "这张图片检查完成后才能展示给客户"
                      : undefined
                  }
                >
                  <input
                    type="checkbox"
                    checked={String(selectedImage.public_visibility) === "PUBLIC"}
                    disabled={
                      imageBusyId === selectedImage.id ||
                      (!ownerAssetCanBePublic(selectedImage) &&
                        String(selectedImage.public_visibility) !== "PUBLIC")
                    }
                    onChange={(event) =>
                      void updateImageVisibility(selectedImage, event.target.checked)
                    }
                  />
                  <span>
                    <strong>
                      {String(selectedImage.public_visibility) === "PUBLIC"
                        ? "这张图片会给客户看"
                        : "这张图片仅企业内部可见"}
                    </strong>
                    <small>
                      {imageBusyId === selectedImage.id
                        ? "正在保存…"
                        : ownerAssetCanBePublic(selectedImage)
                          ? "可以随时调整"
                          : isGeneratedReviewImage(selectedImage) &&
                              String(selectedImage.qa_status) === "NEEDS_REVIEW"
                            ? "请先点击上面的“可以使用”"
                            : "图片检查完成后才能展示给客户"}
                    </small>
                  </span>
                </label>
              </div>
            </div>
          ) : (
            <div className="empty-state" style={{ minHeight: 180 }}>
              <ImageIcon />
              <strong>还没有处理后的图片</strong>
              <p>原图只留作内部处理；请等待员工完成图片处理。</p>
            </div>
          )}
        </section>
      </div>

      <section
        className={
          visibleImages ? "panel owner-product-owner-hint" : "panel owner-product-impact warning"
        }
        role="status"
      >
        {visibleImages ? <CheckCircle2 /> : <AlertTriangle />}
        <span>
          <h2>{visibleImages ? "图片已经准备好" : "公开前还要选择图片"}</h2>
          <p>
            {visibleImages
              ? "保存后系统仍会做最后检查，确认可以公开才会真正给客户看。"
              : "至少选择一张已经检查合格的处理图，产品才能正式给客户看。"}
          </p>
        </span>
      </section>
    </form>
  );
}
