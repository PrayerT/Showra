"use client";

import Image from "next/image";
import {
  ArrowLeft,
  ArrowRight,
  BookOpenCheck,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  ClipboardCheck,
  FileCheck2,
  ImageIcon,
  Languages,
  MapPin,
  PackageCheck,
  SearchCheck,
  ShieldCheck,
  Warehouse,
} from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";
import styles from "./marketing-landing.module.css";

type ProductKey = "wms" | "catalog" | "growth";

const brandMark = "/brand/wanshi-mark.svg";

const products: Array<{
  key: ProductKey;
  name: string;
  shortName: string;
  price: string;
  title: string;
  summary: string;
  icon: typeof Warehouse;
  href: string;
}> = [
  {
    key: "wms",
    name: "仓库管理",
    shortName: "管货",
    price: "基础免费",
    title: "先把货管清楚",
    summary: "产品编号、库位和库存，先在仓库里对得上。",
    icon: Warehouse,
    href: "/wms",
  },
  {
    key: "catalog",
    name: "产品图册",
    shortName: "管资料",
    price: "基础免费",
    title: "再把产品讲清楚",
    summary: "照片、规格和客户页面，都接着同一个产品编号整理。",
    icon: BookOpenCheck,
    href: "/catalog",
  },
  {
    key: "growth",
    name: "自动获客",
    shortName: "找机会",
    price: "付费服务",
    title: "拿着产品资料去找机会",
    summary: "先找企业，再查来源；第一次联系前，仍由你确认。",
    icon: SearchCheck,
    href: "/growth",
  },
];

const detailContent = {
  wms: {
    product: "ONES 仓库管理",
    price: "基础免费",
    eyebrow: "先把货管清楚",
    title: "货在哪里、还有多少，别再靠人记",
    lede:
      "给每件货一个产品编号，入库时记数量和库位。以后找货、盘点、查库存，都沿着这个编号走。",
    heroImage: "/landing/wms-warehouse-overview.jpg",
    heroAlt: "制造工厂仓库中，带编号的金属零件正在进入货架区",
    tone: "green",
    steps: [
      {
        label: "01 · 入库",
        title: "到货先贴产品编号",
        body: "扫一下，数量和产品就能对应起来。",
        image: "/landing/wms-receiving-scan.jpg",
        alt: "仓管员给刚到货的金属齿轮扫码入库",
      },
      {
        label: "02 · 找货",
        title: "按编号找到库位",
        body: "货放哪、还剩多少，不用翻表格也不用问人。",
        image: "/landing/wms-location-find.jpg",
        alt: "仓管员在货架通道按产品编号查找库位",
      },
      {
        label: "03 · 盘点",
        title: "账上和现场对得上",
        body: "盘点发现差异，先看清楚，再由仓库处理。",
        image: "/landing/wms-stock-count.jpg",
        alt: "仓库人员在工作台核对齿轮实物和盘点记录",
      },
    ],
    next: { href: "/catalog", label: "下一步：整理产品图册", icon: BookOpenCheck },
  },
  catalog: {
    product: "ONES 产品图册",
    price: "基础免费",
    eyebrow: "再把产品讲清楚",
    title: "照片、规格、客户页面，放在一起整理",
    lede:
      "仓库里的产品编号不变，继续补上名称、图片和规格。做好的资料先确认，再给客户看。",
    heroImage: "/landing/catalog-product-review-real.jpg",
    heroAlt: "万识真实产品审核工作台",
    tone: "paper",
    steps: [
      {
        label: "01 · 整理",
        title: "名称和规格集中核对",
        body: "确认过的事实和原始资料放在同一个工作台。",
        image: "/landing/catalog-mobile-capture-real.jpg",
        alt: "万识真实移动端产品资料采集页面",
      },
      {
        label: "02 · 图片",
        title: "做好以后先确认",
        body: "白底图和场景图先由你看过，不满意就不发布。",
        image: "/landing/catalog-ai-image-review-confirmed-real.jpg",
        alt: "万识真实图片确认页面",
      },
      {
        label: "03 · 页面",
        title: "客户看到完整产品页",
        body: "不用再把图片、参数和文件分开传一遍。",
        image: "/landing/catalog-buyer-page-real.jpg",
        alt: "万识客户产品页面，展示产品和采购入口",
      },
    ],
    next: { href: "/growth", label: "下一步：寻找市场机会", icon: SearchCheck },
  },
  growth: {
    product: "ONES 自动获客",
    price: "付费服务 · 少量开放",
    eyebrow: "拿着资料去找机会",
    title: "先找，再查，最后由你决定",
    lede:
      "系统根据已经确认的产品资料查找企业、核对公开来源。第一次要不要联系客户，最后仍由你决定。",
    heroImage: "/landing/growth-team-product-review.jpg",
    heroAlt: "制造企业团队拿着齿轮产品资料核对企业研究结果",
    tone: "dark",
    steps: [
      {
        label: "01 · 找企业",
        title: "先缩小搜索范围",
        body: "系统找可能需要这类产品的企业，不要求你先交一份客户名单。",
        image: "/landing/growth-company-research.jpg",
        alt: "外贸人员根据工业产品研究目标企业",
      },
      {
        label: "02 · 查来源",
        title: "官网和公开资料再核一遍",
        body: "查不清的内容不往下放，留给人判断。",
        image: "/landing/growth-evidence-review.jpg",
        alt: "外贸团队核对企业官网和公开资料",
      },
      {
        label: "03 · 你确认",
        title: "点头以后才联系",
        body: "未经具体活动授权，不会向任何企业发送消息。",
        image: "/landing/growth-human-approval.jpg",
        alt: "负责人在首次联系前进行人工审核",
      },
    ],
    next: { href: "/#demo", label: "预约一次产品演示", icon: ClipboardCheck },
  },
} as const;

function Brand({ inverse = false }: { inverse?: boolean }) {
  return (
    <a
      className={`${styles.brand} ${inverse ? styles.brandInverse : ""}`}
      href="/"
      aria-label="万识 ONES 首页"
    >
      <span className={styles.brandMark} aria-hidden="true">
        <Image src={brandMark} alt="" width={40} height={40} priority unoptimized />
      </span>
      <span>
        <span className={styles.brandNames}>
          <strong>万识</strong>
          <span>ONES</span>
        </span>
        <small>一个产品编号，从仓库走到客户</small>
      </span>
    </a>
  );
}

function SiteHeader({ inverse = false }: { inverse?: boolean }) {
  return (
    <header className={`${styles.nav} ${inverse ? styles.navInverse : ""}`}>
      <Brand inverse={inverse} />
      <nav aria-label="主要导航">
        <a href="/#products">三个产品</a>
        <a href="/#connection">怎么连起来</a>
        <a href="/#pricing">免费与付费</a>
      </nav>
      <a className={styles.navCta} href="/#demo">
        预约演示
      </a>
    </header>
  );
}

function Reveal({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={className} data-reveal="true">
      {children}
    </div>
  );
}

function useReveal(rootRef: React.RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const items = Array.from(root.querySelectorAll<HTMLElement>("[data-reveal]"));
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduceMotion || !("IntersectionObserver" in window)) {
      items.forEach((item) => item.setAttribute("data-visible", "true"));
      return;
    }
    root.classList.add(styles.motionReady);
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          entry.target.setAttribute("data-visible", "true");
          observer.unobserve(entry.target);
        });
      },
      { rootMargin: "0px 0px -8%", threshold: 0.12 },
    );
    items.forEach((item) => observer.observe(item));
    return () => observer.disconnect();
  }, [rootRef]);
}

function ProductTrail({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`${styles.productTrail} ${compact ? styles.productTrailCompact : ""}`}>
      {products.map(({ key, name, shortName, price, icon: Icon }, index) => (
        <div className={styles.trailGroup} key={key}>
          <div className={styles.trailProduct}>
            <span><Icon aria-hidden="true" /></span>
            <div>
              <small>{name}</small>
              <strong>{shortName}</strong>
              <em>{price}</em>
            </div>
          </div>
          {index < products.length - 1 && <ArrowRight aria-hidden="true" />}
        </div>
      ))}
    </div>
  );
}

function ProductVisualSwitcher() {
  const [active, setActive] = useState<ProductKey>("wms");
  const current = products.find((product) => product.key === active) ?? products[0];
  const visuals: Record<ProductKey, { image: string; alt: string; note: string }> = {
    wms: {
      image: "/landing/factory-workshop.jpg",
      alt: "制造工厂员工在工作台查看产品记录",
      note: "工厂使用场景",
    },
    catalog: {
      image: "/landing/catalog-products-real.jpg",
      alt: "万识真实产品工作台",
      note: "真实运行页面",
    },
    growth: {
      image: "/landing/growth-team-overview.jpg",
      alt: "制造企业团队讨论市场机会",
      note: "自动获客使用场景",
    },
  };

  function move(direction: -1 | 1) {
    const index = products.findIndex((product) => product.key === active);
    setActive(products[(index + direction + products.length) % products.length].key);
  }

  return (
    <div className={styles.heroVisual} aria-label="三个产品展示">
      <div className={styles.visualImage}>
        <Image
          key={active}
          src={visuals[active].image}
          alt={visuals[active].alt}
          fill
          priority
          sizes="(max-width: 900px) 100vw, 52vw"
          unoptimized
        />
        <span className={styles.visualSource}>{visuals[active].note}</span>
      </div>
      <div className={styles.visualBar}>
        <button type="button" onClick={() => move(-1)} aria-label="查看上一个产品">
          <ChevronLeft aria-hidden="true" />
        </button>
        <div>
          <small>{current.price}</small>
          <strong>{current.name}</strong>
          <span>{current.summary}</span>
        </div>
        <button type="button" onClick={() => move(1)} aria-label="查看下一个产品">
          <ChevronRight aria-hidden="true" />
        </button>
      </div>
      <div className={styles.visualDots} aria-label="选择产品">
        {products.map((product) => (
          <button
            key={product.key}
            type="button"
            className={product.key === active ? styles.visualDotActive : ""}
            onClick={() => setActive(product.key)}
            aria-label={`展示${product.name}`}
            aria-pressed={product.key === active}
          >
            <span />
          </button>
        ))}
      </div>
    </div>
  );
}

function DemoForm() {
  const [message, setMessage] = useState("");

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMessage("预约接口还没有接通。这些信息没有发送，也没有保存。");
  }

  return (
    <form className={styles.demoForm} onSubmit={handleSubmit}>
      <h3>预约一次产品演示</h3>
      <p>拿三个真实产品，现场走一遍仓库、图册和自动获客。</p>
      <label>
        <span>怎么称呼</span>
        <input name="name" autoComplete="name" placeholder="例如：王总" required />
      </label>
      <label>
        <span>手机号码</span>
        <input
          name="phone"
          type="tel"
          inputMode="tel"
          autoComplete="tel"
          placeholder="方便联系您的号码"
          required
        />
      </label>
      <label>
        <span>主要做什么产品</span>
        <input name="product" placeholder="例如：粉末冶金、五金、灯具" required />
      </label>
      <button className={styles.primaryButton} type="submit">
        预约免费演示 <ArrowRight aria-hidden="true" />
      </button>
      <small>只用于安排演示，不发无关广告。</small>
      {message && (
        <p className={styles.formMessage} role="status">
          <FileCheck2 aria-hidden="true" /> {message}
        </p>
      )}
    </form>
  );
}

function Footer({ inverse = false }: { inverse?: boolean }) {
  return (
    <footer className={`${styles.footer} ${inverse ? styles.footerInverse : ""}`}>
      <Brand inverse={inverse} />
      <nav aria-label="页脚导航">
        <a href="/wms">仓库管理</a>
        <a href="/catalog">产品图册</a>
        <a href="/growth">自动获客</a>
        <a href="/#pricing">免费与付费</a>
      </nav>
      <span>© 2026 万识 ONES</span>
    </footer>
  );
}

export function MarketingLanding() {
  const rootRef = useRef<HTMLDivElement>(null);
  useReveal(rootRef);

  return (
    <div className={styles.page} id="top" ref={rootRef}>
      <a className="skip-link" href="#marketing-main">跳到主要内容</a>
      <SiteHeader />

      <main id="marketing-main">
        <section className={styles.hero} aria-labelledby="marketing-title">
          <div className={styles.heroCopy}>
            <p className={styles.pill}><PackageCheck aria-hidden="true" /> ONES 是一套产品</p>
            <h1 id="marketing-title">一个产品编号，从仓库走到客户</h1>
            <p className={styles.heroLede}>
              仓库管理、产品图册、自动获客，分开解决三件事。产品编号把货、资料和客户机会接在一起。
            </p>
            <div className={styles.heroActions}>
              <a className={styles.primaryButton} href="#products">
                看看包含什么 <ArrowRight aria-hidden="true" />
              </a>
              <a className={styles.secondaryButton} href="#pricing">先看免费与付费</a>
            </div>
            <ProductTrail compact />
          </div>
          <ProductVisualSwitcher />
        </section>

        <section className={styles.productSection} id="products" aria-labelledby="products-title">
          <Reveal className={styles.sectionIntro}>
            <p className={styles.eyebrow}>三个产品，各管一段</p>
            <h2 id="products-title">不是三个名字放在一起，而是前后接得上的三件事</h2>
            <p>先从最基础的仓库和图册开始。需要主动找客户时，再开通自动获客。</p>
          </Reveal>
          <div className={styles.productList}>
            {products.map(({ key, name, price, title, summary, icon: Icon, href }, index) => (
              <Reveal className={`${styles.productRow} ${styles[`productRow${key}`]}`} key={key}>
                <div className={styles.productNumber}>0{index + 1}</div>
                <span className={styles.productIcon}><Icon aria-hidden="true" /></span>
                <div className={styles.productCopy}>
                  <div className={styles.productTopline}>
                    <strong>{name}</strong><span>{price}</span>
                  </div>
                  <h3>{title}</h3>
                  <p>{summary}</p>
                </div>
                <a className={styles.textLink} href={href}>
                  了解{name} <ArrowRight aria-hidden="true" />
                </a>
              </Reveal>
            ))}
          </div>
        </section>

        <section className={styles.connectionSection} id="connection" aria-labelledby="connection-title">
          <Reveal className={`${styles.sectionIntro} ${styles.sectionIntroCentered}`}>
            <p className={styles.eyebrow}>一个产品编号贯穿全程</p>
            <h2 id="connection-title">货没变，编号没变；后面的资料和机会都接着它走</h2>
          </Reveal>
          <Reveal><ProductTrail /></Reveal>
          <Reveal className={styles.connectionNote}>
            <ShieldCheck aria-hidden="true" />
            <p><strong>库存以仓库为准。</strong>产品图册读取已确认的资料；自动获客只使用获准的产品和公开企业信息。</p>
          </Reveal>
        </section>

        <section className={styles.pricingSection} id="pricing" aria-labelledby="pricing-title">
          <Reveal className={styles.sectionIntro}>
            <p className={styles.eyebrow}>免费与付费，直接说清楚</p>
            <h2 id="pricing-title">先把基础工作跑起来，再决定要不要主动找客户</h2>
          </Reveal>
          <div className={styles.pricingGrid}>
            <Reveal className={styles.freePanel}>
              <span className={styles.priceBadge}>基础免费</span>
              <h3>仓库管理 + 产品图册</h3>
              <ul>
                <li><Check aria-hidden="true" /> 产品编号、库位和库存</li>
                <li><Check aria-hidden="true" /> 产品档案、图片和规格</li>
                <li><Check aria-hidden="true" /> 图册、客户页面和询价入口</li>
                <li><Check aria-hidden="true" /> 资料可导出，不绑卡，不自动续费</li>
              </ul>
              <a className={styles.secondaryButton} href="/catalog">看看产品图册</a>
            </Reveal>
            <Reveal className={styles.paidPanel}>
              <span className={styles.paidBadge}>付费服务</span>
              <h3>自动获客</h3>
              <ul>
                <li><Check aria-hidden="true" /> 按产品资料寻找可能匹配的企业</li>
                <li><Check aria-hidden="true" /> 核对官网和公开来源</li>
                <li><Check aria-hidden="true" /> 查不清就停下，不把推测当事实</li>
                <li><Check aria-hidden="true" /> 第一次联系前，由你确认具体活动</li>
              </ul>
              <a className={styles.goldButton} href="/growth">了解自动获客</a>
            </Reveal>
          </div>
        </section>

        <section className={styles.demoSection} id="demo" aria-labelledby="demo-title">
          <Reveal className={styles.demoCopy}>
            <p className={styles.eyebrow}>看一次真实流程</p>
            <h2 id="demo-title">拿三个产品，当场看清怎么从仓库走到客户</h2>
            <p>约 30 分钟。先看仓库和图册，再看自动获客哪些地方需要人工确认。</p>
            <div className={styles.demoFacts}>
              <span><CheckCircle2 aria-hidden="true" /> 不用先谈合同</span>
              <span><CheckCircle2 aria-hidden="true" /> 不自动联系客户</span>
            </div>
          </Reveal>
          <Reveal><DemoForm /></Reveal>
        </section>
      </main>
      <Footer />
    </div>
  );
}

export function ProductLanding({ product }: { product: ProductKey }) {
  const rootRef = useRef<HTMLDivElement>(null);
  useReveal(rootRef);
  const content = detailContent[product];
  const dark = content.tone === "dark";
  const NextIcon = content.next.icon;

  return (
    <div
      className={`${styles.page} ${styles.detailPage} ${styles[`detail${content.tone}`]}`}
      ref={rootRef}
    >
      <a className="skip-link" href="#product-main">跳到主要内容</a>
      <SiteHeader inverse={dark} />
      <main id="product-main">
        <section className={styles.detailHero} aria-labelledby="product-title">
          <div className={styles.detailHeroCopy}>
            <p className={styles.detailPill}>{content.product} · {content.price}</p>
            <h1 id="product-title">{content.title}</h1>
            <p>{content.lede}</p>
            <div className={styles.heroActions}>
              <a className={dark ? styles.goldButton : styles.primaryButton} href="#details">
                看三个实际场景 <ArrowRight aria-hidden="true" />
              </a>
              <a className={dark ? styles.outlineLightButton : styles.secondaryButton} href="/">
                <ArrowLeft aria-hidden="true" /> 回到产品总览
              </a>
            </div>
          </div>
          <figure className={styles.detailHeroVisual}>
            <Image
              src={content.heroImage}
              alt={content.heroAlt}
              fill
              priority
              sizes="(max-width: 900px) 100vw, 48vw"
              unoptimized
            />
            <figcaption>{product === "catalog" ? "真实运行页面" : "使用场景图"}</figcaption>
          </figure>
        </section>

        <section className={styles.detailSteps} id="details" aria-labelledby="details-title">
          <Reveal className={`${styles.sectionIntro} ${styles.sectionIntroCentered}`}>
            <p className={styles.eyebrow}>{content.eyebrow}</p>
            <h2 id="details-title">
              {product === "wms" && "入库、找货、盘点，围绕产品编号走"}
              {product === "catalog" && "整理、确认、给客户看，三步完成"}
              {product === "growth" && "找企业、查来源、你确认"}
            </h2>
          </Reveal>
          <div className={styles.stepGrid}>
            {content.steps.map((step) => (
              <Reveal className={styles.stepCard} key={step.label}>
                <div className={styles.stepImage}>
                  <Image
                    src={step.image}
                    alt={step.alt}
                    fill
                    sizes="(max-width: 760px) 100vw, 33vw"
                    unoptimized
                  />
                </div>
                <small>{step.label}</small>
                <h3>{step.title}</h3>
                <p>{step.body}</p>
              </Reveal>
            ))}
          </div>
        </section>

        {product === "wms" && (
          <section className={styles.stockSection} aria-labelledby="stock-title">
            <Reveal className={styles.stockCopy}>
              <p className={styles.eyebrow}>真实库存关系</p>
              <h2 id="stock-title">仓库管数量，万识只读取</h2>
              <p>万识不会替仓库改库存。仓库暂时连不上时，也不会把旧数字装成实时库存。</p>
            </Reveal>
            <Reveal className={styles.stockCard}>
              <div><PackageCheck aria-hidden="true" /><span>产品编号</span><strong>PM-GEROTOR-CUSTOM</strong></div>
              <dl>
                <div><dt>在库</dt><dd>120</dd></div>
                <div><dt>预留</dt><dd>0</dd></div>
                <div><dt>可用</dt><dd>120</dd></div>
              </dl>
              <p><MapPin aria-hidden="true" /> 试用仓库 / A-01</p>
            </Reveal>
          </section>
        )}

        {product === "catalog" && (
          <section className={styles.boundarySection} aria-labelledby="catalog-boundary-title">
            <Reveal>
              <ImageIcon aria-hidden="true" />
              <h2 id="catalog-boundary-title">AI 可以做图，不能替工厂编参数</h2>
              <p>材料、尺寸、认证、价格、起订量和交期，没有证据就先留空。生成图片也要确认后才公开。</p>
            </Reveal>
            <Reveal>
              <Languages aria-hidden="true" />
              <h2>需要时再做多语言</h2>
              <p>同一份确认过的产品资料可以继续生成英文页面，不必再从头录一遍。</p>
            </Reveal>
          </section>
        )}

        {product === "growth" && (
          <section className={styles.growthBoundary} aria-labelledby="growth-boundary-title">
            <Reveal>
              <ShieldCheck aria-hidden="true" />
              <h2 id="growth-boundary-title">没确认具体活动，就不联系任何企业</h2>
              <p>找企业和查公开资料不等于可以发送。首次联系必须经过活动级授权；回复、询价、退订或投诉出现后，自动跟进会停下来。</p>
            </Reveal>
          </section>
        )}

        <section className={styles.nextSection}>
          <Reveal>
            <span>ONES 的下一段</span>
            <h2>{content.next.label}</h2>
            <a className={dark ? styles.goldButton : styles.primaryButton} href={content.next.href}>
              <NextIcon aria-hidden="true" /> 继续看 <ArrowRight aria-hidden="true" />
            </a>
          </Reveal>
        </section>
      </main>
      <Footer inverse={dark} />
    </div>
  );
}
