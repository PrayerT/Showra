import {
  AlertTriangle,
  ArrowLeft,
  Check,
  CheckCheck,
  ChevronLeft,
  ChevronRight,
  CloudUpload,
  Image as ImageIcon,
  Search,
  ShieldCheck,
  X,
  ZoomIn,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { assetBlob, useShowra, type RawProduct } from "../api";
import { Badge, Button, EmptyState, PageHeader } from "../components";
import { canEditProducts } from "../permissions";
import { Link } from "../router";

type ProductAsset = RawProduct["assets"][number];
type ReviewItem = { product: RawProduct; asset: ProductAsset };
type ReviewFilter = "all" | "white" | "scene" | "warning";
type BatchReviewResponse = {
  requested_count: number;
  succeeded_count: number;
  failed_count: number;
  results: Array<{
    product_id: string;
    asset_id: string;
    status: "SUCCEEDED" | "FAILED";
    changed?: boolean;
    errors?: Record<string, unknown>;
  }>;
};

const PAGE_SIZE = 18;
const reviewableTypes = new Set(["WHITE_BACKGROUND", "SCENE_IMAGE", "DETAIL_IMAGE"]);

function assetReviewWarning(asset: ProductAsset) {
  const metadata = (asset.review_metadata || {}) as Record<string, unknown>;
  const automatic = (metadata.automatic || {}) as Record<string, unknown>;
  const framing = (automatic.framing || {}) as Record<string, unknown>;
  const width = Number(asset.width || 0);
  const height = Number(asset.height || 0);
  return framing.applied === false || (Boolean(width && height) && Math.min(width, height) < 800);
}

function assetTypeLabel(asset: ProductAsset) {
  return (
    {
      WHITE_BACKGROUND: "白底图",
      SCENE_IMAGE: "场景图",
      DETAIL_IMAGE: "细节图",
    }[asset.type] || "生成图"
  );
}

function assetDimensions(asset: ProductAsset) {
  const width = Number(asset.width || 0);
  const height = Number(asset.height || 0);
  return width && height ? `${width} × ${height}` : "尺寸待读取";
}

function errorText(error: unknown) {
  if (error instanceof Error) return error.message;
  return "批量审核没有完成，请刷新后重试。";
}

function ReviewAssetImage({
  asset,
  alt,
  eager = false,
}: {
  asset: ProductAsset;
  alt: string;
  eager?: boolean;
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
      <span className="bulk-review-image-placeholder" role="status">
        {failed ? <AlertTriangle /> : <ImageIcon />}
        <small>{failed ? "图片读取失败" : "正在读取图片"}</small>
      </span>
    );
  return <img src={url} alt={alt} loading={eager ? "eager" : "lazy"} />;
}

export function BulkImageReviewPage() {
  const ctx = useShowra();
  const canReview = canEditProducts(ctx.organization?.role);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<ReviewFilter>("all");
  const [page, setPage] = useState(1);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [focusedId, setFocusedId] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: "success" | "error"; text: string } | null>(null);

  const pending = useMemo<ReviewItem[]>(
    () =>
      ctx.products
        .flatMap((product) =>
          product.assets.map((asset) => ({ product, asset }) satisfies ReviewItem),
        )
        .filter(
          ({ asset }) =>
            asset.generated === true &&
            asset.mime_type.startsWith("image/") &&
            reviewableTypes.has(asset.type) &&
            asset.qa_status === "NEEDS_REVIEW",
        )
        .sort((left, right) => {
          const warningDifference =
            Number(assetReviewWarning(right.asset)) - Number(assetReviewWarning(left.asset));
          if (warningDifference) return warningDifference;
          return right.asset.created_at.localeCompare(left.asset.created_at);
        }),
    [ctx.products],
  );
  const normalizedQuery = query.trim().toLocaleLowerCase("zh-CN");
  const filtered = useMemo(
    () =>
      pending.filter(({ product, asset }) => {
        if (filter === "white" && asset.type !== "WHITE_BACKGROUND") return false;
        if (filter === "scene" && asset.type !== "SCENE_IMAGE") return false;
        if (filter === "warning" && !assetReviewWarning(asset)) return false;
        if (!normalizedQuery) return true;
        return [product.name?.value, product.model_number?.value, product.category?.display_name]
          .join(" ")
          .toLocaleLowerCase("zh-CN")
          .includes(normalizedQuery);
      }),
    [filter, normalizedQuery, pending],
  );
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const pageItems = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const focused =
    pending.find(({ asset }) => asset.id === focusedId) || pageItems[0] || pending[0] || null;
  const selectedItems = pending.filter(({ asset }) => selectedIds.has(asset.id));
  const pageSelected =
    pageItems.length > 0 && pageItems.every(({ asset }) => selectedIds.has(asset.id));
  const warningCount = pending.filter(({ asset }) => assetReviewWarning(asset)).length;
  const productCount = new Set(pending.map(({ product }) => product.id)).size;

  useEffect(() => {
    setPage(1);
  }, [filter, normalizedQuery]);
  useEffect(() => {
    if (page > totalPages) setPage(totalPages);
  }, [page, totalPages]);
  useEffect(() => {
    const pendingIds = new Set(pending.map(({ asset }) => asset.id));
    setSelectedIds((current) => new Set([...current].filter((id) => pendingIds.has(id))));
    if (focusedId && !pendingIds.has(focusedId)) setFocusedId(pending[0]?.asset.id || "");
  }, [focusedId, pending]);

  const toggleSelected = (assetId: string, selected: boolean) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (selected) next.add(assetId);
      else next.delete(assetId);
      return next;
    });
  };

  const togglePage = (selected: boolean) => {
    setSelectedIds((current) => {
      const next = new Set(current);
      pageItems.forEach(({ asset }) => (selected ? next.add(asset.id) : next.delete(asset.id)));
      return next;
    });
  };

  const reviewSelected = async (
    decision: "approve" | "reject",
    publicVisibility: "PUBLIC" | "PRIVATE",
  ) => {
    if (!selectedItems.length || busy) return;
    if (
      decision === "reject" &&
      !window.confirm(`确定将所选 ${selectedItems.length} 张图片标记为不用吗？`)
    )
      return;
    setBusy(true);
    setNotice(null);
    try {
      const response = await ctx.api<BatchReviewResponse>("/products/assets/image-review/batch", {
        method: "POST",
        body: JSON.stringify({
          reviews: selectedItems.map(({ product, asset }) => ({
            product_id: product.id,
            asset_id: asset.id,
            decision,
            public_visibility: publicVisibility,
            comment: comment.trim(),
          })),
        }),
      });
      const failedIds = new Set(
        response.results.filter((item) => item.status === "FAILED").map((item) => item.asset_id),
      );
      setSelectedIds(failedIds);
      if (failedIds.size) setFocusedId([...failedIds][0]);
      setComment("");
      await ctx.refresh();
      setNotice({
        kind: response.failed_count ? "error" : "success",
        text: response.failed_count
          ? `${response.succeeded_count} 张处理成功，${response.failed_count} 张需要重新检查。`
          : decision === "approve" && publicVisibility === "PUBLIC"
            ? `${response.succeeded_count} 张图片已审核通过并公开。`
            : decision === "approve"
              ? `${response.succeeded_count} 张图片已审核通过，仍保持私有。`
              : `${response.succeeded_count} 张图片已标记为不用。`,
      });
    } catch (error) {
      setNotice({ kind: "error", text: errorText(error) });
    } finally {
      setBusy(false);
    }
  };

  const moveFocus = (offset: number) => {
    if (!focused || !filtered.length) return;
    const currentIndex = filtered.findIndex(({ asset }) => asset.id === focused.asset.id);
    const nextIndex = Math.min(filtered.length - 1, Math.max(0, currentIndex + offset));
    const next = filtered[nextIndex];
    setFocusedId(next.asset.id);
    setPage(Math.floor(nextIndex / PAGE_SIZE) + 1);
  };

  return (
    <div className="bulk-review-page">
      <div className="crumbs">
        <Link to="/products">
          <ArrowLeft /> 产品资料
        </Link>
        <ChevronRight /> 批量图片审核
      </div>
      <PageHeader
        eyebrow="产品资产"
        title="批量图片审核"
        description="一次检查多件产品图片；每张图片仍保留独立审核人、时间和公开状态记录。"
        actions={
          <span className="bulk-review-save-state">
            <CloudUpload /> 操作自动保存
          </span>
        }
      />

      <section className="bulk-review-summary" aria-label="待审核汇总">
        {[
          ["涉及产品", productCount],
          ["待审核图片", pending.length],
          ["建议重点检查", warningCount],
          ["本次已选择", selectedIds.size],
        ].map(([label, value]) => (
          <div key={label}>
            <strong>{value}</strong>
            <span>{label}</span>
          </div>
        ))}
      </section>

      {notice && (
        <div
          className={`bulk-review-notice ${notice.kind}`}
          role={notice.kind === "error" ? "alert" : "status"}
        >
          {notice.kind === "error" ? <AlertTriangle /> : <Check />}
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} aria-label="关闭提示">
            <X />
          </button>
        </div>
      )}

      <section className="bulk-review-toolbar" aria-label="筛选待审核图片">
        <label className="bulk-review-select-page">
          <input
            type="checkbox"
            checked={pageSelected}
            onChange={(event) => togglePage(event.target.checked)}
          />
          <span>选择本页 {pageItems.length} 张</span>
        </label>
        <div className="bulk-review-filters" role="group" aria-label="图片类型">
          {(
            [
              ["all", "全部", pending.length],
              [
                "white",
                "白底图",
                pending.filter(({ asset }) => asset.type === "WHITE_BACKGROUND").length,
              ],
              [
                "scene",
                "场景图",
                pending.filter(({ asset }) => asset.type === "SCENE_IMAGE").length,
              ],
              ["warning", "重点检查", warningCount],
            ] as Array<[ReviewFilter, string, number]>
          ).map(([value, label, count]) => (
            <button
              type="button"
              key={value}
              className={filter === value ? "active" : ""}
              aria-pressed={filter === value}
              onClick={() => setFilter(value)}
            >
              {label} <b>{count}</b>
            </button>
          ))}
        </div>
        <label className="bulk-review-search">
          <Search />
          <span className="sr-only">搜索产品或型号</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索产品或型号"
          />
        </label>
      </section>

      {!pending.length ? (
        <EmptyState
          title="所有生成图片都已完成审核"
          description="待审核队列已经清空；已发布产品会继续使用审核通过且公开的图片。"
          action={
            <Link className="button secondary" to="/products">
              返回产品列表
            </Link>
          }
        />
      ) : (
        <div className="bulk-review-workspace">
          <section className="bulk-review-grid-section" aria-label="待审核图片列表">
            {pageItems.length ? (
              <div className="bulk-review-grid">
                {pageItems.map(({ product, asset }) => {
                  const selected = selectedIds.has(asset.id);
                  const focusedAsset = focused?.asset.id === asset.id;
                  const warning = assetReviewWarning(asset);
                  return (
                    <article
                      className={`${selected ? "selected" : ""} ${focusedAsset ? "focused" : ""}`}
                      key={asset.id}
                    >
                      <div className="bulk-review-card-image">
                        <button
                          type="button"
                          onClick={() => setFocusedId(asset.id)}
                          aria-label={`放大检查${String(product.name?.value || "未命名产品")}的${assetTypeLabel(asset)}`}
                        >
                          <ReviewAssetImage
                            asset={asset}
                            alt={`${String(product.name?.value || "未命名产品")}的${assetTypeLabel(asset)}`}
                          />
                          <span className="bulk-review-zoom">
                            <ZoomIn />
                          </span>
                        </button>
                        <label className="bulk-review-card-check">
                          <input
                            type="checkbox"
                            checked={selected}
                            onChange={(event) => toggleSelected(asset.id, event.target.checked)}
                            aria-label={`选择${String(product.name?.value || "未命名产品")}的${assetTypeLabel(asset)}`}
                          />
                        </label>
                        <span className={`bulk-review-qa ${warning ? "warning" : "passed"}`}>
                          {warning ? <AlertTriangle /> : <Check />}
                          {warning ? "建议细看" : "自动检查正常"}
                        </span>
                      </div>
                      <button
                        type="button"
                        className="bulk-review-card-copy"
                        onClick={() => setFocusedId(asset.id)}
                      >
                        <strong>{String(product.name?.value || "产品名称待确认")}</strong>
                        <span>
                          {String(product.model_number?.value || "型号待确认")} ·{" "}
                          {assetTypeLabel(asset)}
                        </span>
                        <small>{assetDimensions(asset)}</small>
                      </button>
                    </article>
                  );
                })}
              </div>
            ) : (
              <EmptyState title="没有匹配图片" description="请调整类型筛选或搜索关键词。" />
            )}
            <nav className="bulk-review-pagination" aria-label="审核图片分页">
              <Button variant="secondary" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                <ChevronLeft /> 上一页
              </Button>
              <span>
                第 {page} / {totalPages} 页，共 {filtered.length} 张
              </span>
              <Button
                variant="secondary"
                disabled={page >= totalPages}
                onClick={() => setPage(page + 1)}
              >
                下一页 <ChevronRight />
              </Button>
            </nav>
          </section>

          {focused && (
            <aside className="bulk-review-inspector" aria-label="当前图片检查">
              <header>
                <span>
                  <strong>当前检查</strong>
                  <small>
                    第 {filtered.findIndex(({ asset }) => asset.id === focused.asset.id) + 1} /{" "}
                    {filtered.length} 张
                  </small>
                </span>
                <div>
                  <button type="button" onClick={() => moveFocus(-1)} aria-label="上一张图片">
                    <ChevronLeft />
                  </button>
                  <button type="button" onClick={() => moveFocus(1)} aria-label="下一张图片">
                    <ChevronRight />
                  </button>
                </div>
              </header>
              <div className="bulk-review-inspector-image">
                <ReviewAssetImage
                  asset={focused.asset}
                  alt={`${String(focused.product.name?.value || "未命名产品")}审核大图`}
                  eager
                />
              </div>
              <div className="bulk-review-inspector-title">
                <strong>{String(focused.product.name?.value || "产品名称待确认")}</strong>
                <span>
                  {String(focused.product.model_number?.value || "型号待确认")} ·{" "}
                  {assetTypeLabel(focused.asset)}
                </span>
              </div>
              <dl className="bulk-review-checks">
                <div>
                  <dt>分辨率</dt>
                  <dd className="passed">
                    <Check /> {assetDimensions(focused.asset)}
                  </dd>
                </div>
                <div>
                  <dt>画面规范化</dt>
                  <dd className={assetReviewWarning(focused.asset) ? "warning" : "passed"}>
                    {assetReviewWarning(focused.asset) ? <AlertTriangle /> : <Check />}
                    {assetReviewWarning(focused.asset) ? "建议人工细看" : "检查正常"}
                  </dd>
                </div>
                <div>
                  <dt>审核状态</dt>
                  <dd>
                    <Badge tone="warning">待审核</Badge>
                  </dd>
                </div>
              </dl>
              <label className="bulk-review-comment">
                <span>审核备注（应用于本次所选图片）</span>
                <textarea
                  value={comment}
                  onChange={(event) => setComment(event.target.value)}
                  maxLength={1000}
                  placeholder="例如：图片与实物结构一致"
                />
              </label>
              <label className="bulk-review-inspector-check">
                <input
                  type="checkbox"
                  checked={selectedIds.has(focused.asset.id)}
                  onChange={(event) => toggleSelected(focused.asset.id, event.target.checked)}
                />
                <span>将当前图片加入本次批量操作</span>
              </label>
            </aside>
          )}
        </div>
      )}

      {pending.length > 0 && (
        <section className="bulk-review-actions" aria-label="批量审核操作">
          <div>
            <strong>{selectedIds.size}</strong>
            <span>
              <b>张图片已选择</b>
              <small>审核和公开状态均会按图片独立记录</small>
            </span>
          </div>
          <div>
            <Button
              variant="danger"
              disabled={!canReview || !selectedItems.length || busy}
              onClick={() => void reviewSelected("reject", "PRIVATE")}
            >
              <X /> 标记不用
            </Button>
            <Button
              variant="secondary"
              disabled={!canReview || !selectedItems.length || busy}
              onClick={() => void reviewSelected("approve", "PRIVATE")}
            >
              <ShieldCheck /> 通过，保持私有
            </Button>
            <Button
              disabled={!canReview || !selectedItems.length || busy}
              onClick={() => void reviewSelected("approve", "PUBLIC")}
            >
              <CheckCheck /> {busy ? "处理中…" : "通过并设为公开"}
            </Button>
          </div>
        </section>
      )}
    </div>
  );
}
