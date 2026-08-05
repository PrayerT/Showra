import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Boxes,
  BriefcaseBusiness,
  CheckCircle2,
  Clock3,
  FileCheck2,
  Image as ImageIcon,
  PackageSearch,
  Search,
  ShieldCheck,
  UserRound,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useShowra, type RawInquiry, type RawProduct } from "./api";
import { Badge, EmptyState, PageHeader } from "./components";
import {
  ownerCustomerImageCount,
  ownerGeneratedImageReviewCount,
  ownerProductIsReady,
  ownerProductReadyReasons,
} from "./owner-product-readiness";
import { Link } from "./router";

const inquiryStage: Record<string, string> = {
  SUBMITTED: "新询价",
  ACKNOWLEDGED: "已接单",
  QUOTING: "准备报价",
  NEGOTIATING: "商务洽谈",
  WON: "已成交",
  LOST: "已结束",
  SPAM: "无效信息",
};

const productStage: Record<string, string> = {
  NEEDS_REVIEW: "等待确认",
  NEEDS_INPUT: "需要补资料",
  PROCESSING: "资料整理中",
  ACTIVE: "已发布",
  DRAFT: "草稿",
  PAUSED: "已暂停",
  ARCHIVED: "已归档",
};

const activeInquiryStages = new Set(["SUBMITTED", "ACKNOWLEDGED", "QUOTING", "NEGOTIATING"]);

const currentRecordId = () => window.location.pathname.split("/").filter(Boolean).pop() || "";

const displayInquiryNumber = (value: string) =>
  `询价单 ${value.replace(/^RFQ-/i, "") || "编号待确认"}`;

const regionNames =
  typeof Intl.DisplayNames === "function"
    ? new Intl.DisplayNames(["zh-CN"], { type: "region" })
    : null;

const countryName = (value?: string | null) => {
  const country = value?.trim();
  if (!country) return "待补充";
  if (!/^[a-z]{2}$/i.test(country)) return country;
  const code = country.toUpperCase();
  try {
    const translated = regionNames?.of(code);
    return translated && translated !== code ? translated : "其他地区";
  } catch {
    return "其他地区";
  }
};

const dateTime = (value?: string | null) =>
  value
    ? new Date(value).toLocaleString("zh-CN", {
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "尚未安排";

const inquiryContactDue = (inquiry: RawInquiry) =>
  inquiry.acknowledged_at ? inquiry.next_follow_up_at : inquiry.first_response_due_at;

const inquiryNeedsAttention = (inquiry: RawInquiry) => {
  const dueAt = inquiryContactDue(inquiry);
  return Boolean(
    dueAt && new Date(dueAt).getTime() < Date.now() && activeInquiryStages.has(inquiry.status),
  );
};

const productScore = (product: RawProduct) => {
  const score = Number(product.completeness?.total_score || 0);
  return Number.isFinite(score) ? Math.max(0, Math.min(100, score)) : 0;
};

const productIsPublic = (product: RawProduct) => ownerProductIsReady(product);

const productNeedsWork = (product: RawProduct) =>
  !ownerProductIsReady(product) || ownerGeneratedImageReviewCount(product) > 0;

const productBusinessStage = (product: RawProduct) => {
  const pendingImages = ownerGeneratedImageReviewCount(product);
  if (pendingImages) return `${pendingImages} 张新图待确认`;
  if (productIsPublic(product)) return "可以发给客户";
  return productStage[product.status] || "等待处理";
};

const productImpact = (product: RawProduct) => {
  if (product.status === "ARCHIVED") return "已经归档，不再用于新的客户资料。";
  if (product.status === "PAUSED") return "客户暂时看不到该产品，需要确认后再恢复。";
  const pendingImages = ownerGeneratedImageReviewCount(product);
  if (pendingImages) return `系统生成了 ${pendingImages} 张新图，请您确认是否采用。`;
  const reasons = ownerProductReadyReasons(product);
  if (reasons.length) return `还差：${reasons.slice(0, 2).join("；")}。`;
  return "已经可以放进客户图册。";
};

const productOwnerHint = (product: RawProduct) => {
  if (product.status === "PROCESSING") return "资料正在整理，当前不需要老板操作。";
  if (productNeedsWork(product)) return "在本页补齐资料并选好图片，然后确认给客户看。";
  return "这个产品已经可以直接加入客户图册。";
};

function OwnerStatusFilters<T extends string>({
  value,
  onChange,
  options,
  label,
}: {
  value: T;
  onChange: (value: T) => void;
  options: Array<{ value: T; label: string }>;
  label: string;
}) {
  return (
    <div className="owner-record-statuses" role="group" aria-label={label}>
      {options.map((option) => (
        <button
          type="button"
          aria-pressed={value === option.value}
          className={value === option.value ? "active" : ""}
          onClick={() => onChange(option.value)}
          key={option.value}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function OwnerInquiryListPage() {
  const ctx = useShowra();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"all" | "active" | "closed">("all");
  const normalizedQuery = query.trim().toLocaleLowerCase("zh-CN");
  const inquiries = useMemo(
    () =>
      ctx.inquiries
        .filter((inquiry) => inquiry.status !== "SPAM")
        .filter((inquiry) => {
          if (status === "active" && !activeInquiryStages.has(inquiry.status)) return false;
          if (status === "closed" && !["WON", "LOST"].includes(inquiry.status)) return false;
          if (!normalizedQuery) return true;
          return [
            displayInquiryNumber(inquiry.number),
            inquiry.contact.company,
            inquiry.contact.name,
            countryName(inquiry.contact.country),
            inquiry.items.map((item) => item.product.name?.value || "").join(" "),
          ]
            .join(" ")
            .toLocaleLowerCase("zh-CN")
            .includes(normalizedQuery);
        })
        .sort((left, right) => right.updated_at.localeCompare(left.updated_at)),
    [ctx.inquiries, normalizedQuery, status],
  );

  return (
    <div className="owner-simple-page owner-records-page">
      <PageHeader
        eyebrow="客户与订单"
        title="客户询价"
        description="只看客户需求、负责人和下一次联系时间。报价审批与成交订单仍单独处理。"
      />
      <section className="panel owner-record-toolbar" aria-label="筛选客户询价">
        <label className="owner-record-search">
          <Search />
          <span>搜索客户或采购内容</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="客户名称、询价编号或产品"
          />
        </label>
        <OwnerStatusFilters
          label="询价状态"
          value={status}
          onChange={setStatus}
          options={[
            { value: "all", label: "全部" },
            { value: "active", label: "跟进中" },
            { value: "closed", label: "已结束" },
          ]}
        />
        <span className="owner-record-count">{inquiries.length} 条</span>
      </section>
      {inquiries.length ? (
        <div className="owner-record-list">
          {inquiries.map((inquiry) => {
            const dueAt = inquiryContactDue(inquiry);
            const overdue = inquiryNeedsAttention(inquiry);
            return (
              <Link to={`/inquiries/${inquiry.id}`} key={inquiry.id}>
                <span className="owner-record-icon">
                  <BriefcaseBusiness />
                </span>
                <span className="owner-record-main">
                  <strong>
                    {inquiry.contact.company || inquiry.contact.name || "客户名称待补充"}
                  </strong>
                  <small>
                    {displayInquiryNumber(inquiry.number)} · 联系人{" "}
                    {inquiry.contact.name || "待补充"}
                  </small>
                  <small>
                    {inquiry.items
                      .slice(0, 2)
                      .map(
                        (item) =>
                          `${item.product.name?.value || item.product.model_number?.value || "产品待确认"} × ${item.quantity}`,
                      )
                      .join("；") || "采购内容待确认"}
                  </small>
                </span>
                <span className="owner-record-owner">
                  <small>负责人</small>
                  <strong>{inquiry.assigned_to_email || "等待分配"}</strong>
                </span>
                <span className={overdue ? "owner-record-due overdue" : "owner-record-due"}>
                  <Clock3 />
                  <span>
                    <small>{overdue ? "已经逾期" : "应联系时间"}</small>
                    <strong>{dateTime(dueAt)}</strong>
                  </span>
                </span>
                <Badge tone={overdue ? "danger" : inquiry.status === "WON" ? "success" : "info"}>
                  {inquiryStage[inquiry.status] || "处理中"}
                </Badge>
                <ArrowRight />
              </Link>
            );
          })}
        </div>
      ) : (
        <EmptyState
          title="没有符合条件的询价"
          description="可以换一个客户名称，或切换上方状态后再看。"
        />
      )}
    </div>
  );
}

export function OwnerInquiryDetailPage() {
  const ctx = useShowra();
  const inquiry = ctx.inquiries.find((item) => item.id === currentRecordId());
  if (!inquiry || inquiry.status === "SPAM")
    return (
      <EmptyState
        title="没有找到这条询价"
        description="记录可能已经移除，或不属于当前企业。"
        action={
          <Link className="button secondary" to="/inquiries">
            返回客户询价
          </Link>
        }
      />
    );
  const dueAt = inquiryContactDue(inquiry);
  const overdue = inquiryNeedsAttention(inquiry);
  return (
    <div className="owner-simple-page owner-record-detail">
      <div className="crumbs">
        <Link to="/inquiries">
          <ArrowLeft /> 客户询价
        </Link>
        <ArrowRight /> {displayInquiryNumber(inquiry.number)}
      </div>
      <PageHeader
        eyebrow={displayInquiryNumber(inquiry.number)}
        title={inquiry.contact.company || inquiry.contact.name || "客户名称待补充"}
        description="这是一张老板只读业务卡，不包含报价编辑和系统运行记录。"
      />
      {overdue && (
        <p className="owner-simple-warning" role="alert">
          <AlertTriangle /> 这位客户已经超过应联系时间，请尽快安排负责人处理。
        </p>
      )}
      <div className="owner-record-detail-grid">
        <section className="panel owner-business-facts">
          <header>
            <UserRound />
            <h2>客户与负责人</h2>
          </header>
          <dl>
            <div>
              <dt>联系人</dt>
              <dd>{inquiry.contact.name || "待补充"}</dd>
            </div>
            <div>
              <dt>国家或地区</dt>
              <dd>{countryName(inquiry.contact.country)}</dd>
            </div>
            <div>
              <dt>联系方式</dt>
              <dd>{inquiry.contact.email || inquiry.contact.phone || "待补充"}</dd>
            </div>
            <div>
              <dt>负责人</dt>
              <dd>{inquiry.assigned_to_email || "等待分配"}</dd>
            </div>
            <div>
              <dt>应联系时间</dt>
              <dd>{dateTime(dueAt)}</dd>
            </div>
            <div>
              <dt>当前阶段</dt>
              <dd>
                <Badge>{inquiryStage[inquiry.status] || "处理中"}</Badge>
              </dd>
            </div>
          </dl>
        </section>
        <section className="panel owner-business-facts owner-requirement-card">
          <header>
            <PackageSearch />
            <h2>客户需要什么</h2>
          </header>
          <p>{inquiry.requirements || "客户还没有补充详细要求。"}</p>
          <dl>
            <div>
              <dt>交付地点</dt>
              <dd>{inquiry.destination || "待确认"}</dd>
            </div>
            <div>
              <dt>期望交付</dt>
              <dd>
                {inquiry.target_delivery
                  ? new Date(inquiry.target_delivery).toLocaleDateString("zh-CN")
                  : "待确认"}
              </dd>
            </div>
            <div>
              <dt>贸易条件</dt>
              <dd>{inquiry.trade_terms || "待确认"}</dd>
            </div>
          </dl>
        </section>
      </div>
      <section className="panel owner-request-items">
        <header>
          <Boxes />
          <h2>采购清单</h2>
          <Badge>{inquiry.items.length} 个产品</Badge>
        </header>
        {inquiry.items.map((item) => (
          <article key={item.id}>
            <span>
              <strong>{item.product.name?.value || "产品名称待确认"}</strong>
              <small>{item.product.model_number?.value || "型号待确认"}</small>
            </span>
            <b>数量 {item.quantity}</b>
            {item.sample_requested && <Badge tone="info">需要样品</Badge>}
          </article>
        ))}
      </section>
      <section className="panel owner-quote-entry">
        <header>
          <ShieldCheck />
          <h2>正式报价与风险</h2>
        </header>
        {inquiry.accepted_quote ? (
          <div className="owner-accepted-quote">
            <CheckCircle2 />
            <span>
              <strong>买家已经接受正式报价</strong>
              <small>
                {inquiry.accepted_quote.number} · 第 {inquiry.accepted_quote.version} 版 ·{" "}
                {inquiry.accepted_quote.currency}{" "}
                {Number(inquiry.accepted_quote.total_amount).toLocaleString("zh-CN", {
                  minimumFractionDigits: 2,
                })}
              </small>
            </span>
            <Link className="button secondary" to="/orders">
              查看成交订单
            </Link>
          </div>
        ) : (
          <div className="owner-quote-guidance">
            <AlertTriangle />
            <span>
              <strong>尚未形成买家接受的正式报价</strong>
              <small>销售准备报价后，超过金额、折扣或毛利安全线的版本会进入审批箱。</small>
            </span>
            <Link className="button secondary" to="/approvals">
              查看待审批报价
            </Link>
          </div>
        )}
      </section>
    </div>
  );
}

export function OwnerProductListPage() {
  const ctx = useShowra();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"all" | "work" | "public">("work");
  const normalizedQuery = query.trim().toLocaleLowerCase("zh-CN");
  const products = useMemo(
    () =>
      ctx.products
        .filter((product) => (product.commercial_terms || {})._demo_data !== true)
        .filter((product) => {
          if (status === "work" && !productNeedsWork(product)) return false;
          if (status === "public" && !productIsPublic(product)) return false;
          if (!normalizedQuery) return true;
          return [product.name?.value, product.model_number?.value, product.category?.display_name]
            .join(" ")
            .toLocaleLowerCase("zh-CN")
            .includes(normalizedQuery);
        })
        .sort((left, right) => right.updated_at.localeCompare(left.updated_at)),
    [ctx.products, normalizedQuery, status],
  );
  return (
    <div className="owner-simple-page owner-records-page">
      <PageHeader
        eyebrow="产品与图册"
        title="选择一个产品开始整理"
        description="先补齐给客户看的名称、说明和图片；整理好后就能放进图册。"
        actions={
          <>
            <Link className="button secondary" to="/products/image-review">
              <ImageIcon /> 批量审核图片
            </Link>
            <Link className="button secondary" to="/pages/new">
              去发图册
            </Link>
          </>
        }
      />
      <section className="panel owner-record-toolbar" aria-label="筛选产品资料">
        <label className="owner-record-search">
          <Search />
          <span>搜索产品</span>
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="产品名称、型号或分类"
          />
        </label>
        <OwnerStatusFilters
          label="产品状态"
          value={status}
          onChange={setStatus}
          options={[
            { value: "all", label: "全部" },
            { value: "work", label: "待整理" },
            { value: "public", label: "可发客户" },
          ]}
        />
        <span className="owner-record-count">{products.length} 个</span>
      </section>
      {products.length ? (
        <div className="owner-product-records">
          {products.map((product) => (
            <Link to={`/products/${product.id}`} key={product.id}>
              <span className="owner-record-icon">
                <Boxes />
              </span>
              <span className="owner-record-main">
                <strong>{product.name?.value || "产品名称待确认"}</strong>
                <small>
                  {product.model_number?.value || "型号待确认"} ·{" "}
                  {product.category?.display_name || "分类待确认"}
                </small>
                <small>{productImpact(product)}</small>
              </span>
              <span className="owner-product-stat">
                <small>还需处理</small>
                <strong>{ownerProductReadyReasons(product).length} 项</strong>
              </span>
              <span className="owner-product-stat">
                <small>客户可见处理图</small>
                <strong>{ownerCustomerImageCount(product)} 张</strong>
              </span>
              <Badge
                tone={
                  productNeedsWork(product)
                    ? "warning"
                    : productIsPublic(product)
                      ? "success"
                      : "info"
                }
              >
                {productBusinessStage(product)}
              </Badge>
              <ArrowRight />
            </Link>
          ))}
        </div>
      ) : (
        <EmptyState
          title="没有符合条件的产品"
          description="可以换一个名称或型号，或切换上方状态后再看。"
        />
      )}
    </div>
  );
}

export function OwnerProductDetailPage() {
  const ctx = useShowra();
  const product = ctx.products.find((item) => item.id === currentRecordId());
  if (!product)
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
  const score = productScore(product);
  const images = ownerCustomerImageCount(product);
  const publicStatus = productIsPublic(product);
  return (
    <div className="owner-simple-page owner-record-detail">
      <div className="crumbs">
        <Link to="/products">
          <ArrowLeft /> 产品资料
        </Link>
        <ArrowRight /> {product.name?.value || "产品名称待确认"}
      </div>
      <PageHeader
        eyebrow={product.category?.display_name || "分类待确认"}
        title={product.name?.value || "产品名称待确认"}
        description={
          product.model_number?.value ? `型号：${product.model_number.value}` : "型号还没有确认"
        }
      />
      <div className="owner-product-summary">
        <section className="panel">
          <FileCheck2 />
          <span>
            <small>公开状态</small>
            <strong>{productBusinessStage(product)}</strong>
          </span>
          <Badge
            tone={productNeedsWork(product) ? "warning" : publicStatus ? "success" : "warning"}
          >
            {publicStatus && productNeedsWork(product)
              ? "已发布但待补"
              : publicStatus
                ? "可以给客户"
                : "暂不对外"}
          </Badge>
        </section>
        <section className="panel">
          <CheckCircle2 />
          <span>
            <small>资料完整度</small>
            <strong>{score}%</strong>
          </span>
          <Badge tone={score >= 80 ? "success" : "warning"}>
            {score >= 80 ? "基本完整" : "需要补充"}
          </Badge>
        </section>
        <section className="panel">
          <ImageIcon />
          <span>
            <small>客户可见处理图</small>
            <strong>{images} 张</strong>
          </span>
          <Badge tone={images ? "success" : "danger"}>
            {images ? "处理图已选择" : "缺少处理图"}
          </Badge>
        </section>
      </div>
      <section
        className={
          productNeedsWork(product)
            ? "panel owner-product-impact warning"
            : "panel owner-product-impact"
        }
      >
        {productNeedsWork(product) ? <AlertTriangle /> : <CheckCircle2 />}
        <span>
          <h2>对销售的影响</h2>
          <p>{productImpact(product)}</p>
        </span>
      </section>
      <section className="panel owner-product-owner-hint">
        <UserRound />
        <span>
          <h2>负责人提示</h2>
          <p>{productOwnerHint(product)}</p>
        </span>
      </section>
      <p className="owner-record-updated">最近更新：{dateTime(product.updated_at)}</p>
    </div>
  );
}
