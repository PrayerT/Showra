import { ShowroomApp } from "../showroom-app";
import { fetchPublicPage, resolveShowroomLanguage } from "../public-api";
import { MarketingLanding, ProductLanding } from "../marketing-landing";
import type { Metadata } from "next";

const origin = process.env.SHOWRA_PUBLIC_ORIGIN || "http://localhost:3000";
const controlledPrivatePageVariant = "CONTROLLED_PRIVATE_PAGE_CASE_V1";

export async function generateMetadata({
  params,
  searchParams,
}: {
  params: Promise<{ slug?: string[] }>;
  searchParams: Promise<{ lang?: string }>;
}): Promise<Metadata> {
  const parts = (await params).slug || [];
  const lang = (await searchParams).lang;
  const explicit = lang === "en" || lang === "zh-CN" ? lang : undefined;
  if (parts.length === 0) {
    return {
      title: "万识 ONES｜一个产品编号，从仓库走到客户",
      description:
        "ONES 包含仓库管理、产品图册和自动获客。仓库管理与产品图册基础免费，自动获客是付费服务。",
      alternates: { canonical: origin },
      openGraph: {
        title: "万识 ONES｜一个产品编号，从仓库走到客户",
        description: "仓库管理、产品图册和自动获客，由同一个产品编号连起来。",
        url: origin,
        type: "website",
        locale: "zh_CN",
      },
    };
  }
  const marketingProduct = parts.length === 1 && ["wms", "catalog", "growth"].includes(parts[0]);
  if (marketingProduct) {
    const labels = { wms: "仓库管理", catalog: "产品图册", growth: "自动获客" } as const;
    const descriptions = {
      wms: "给每件货一个产品编号，入库、找货和盘点都沿着这个编号走。基础免费。",
      catalog: "把照片、规格和客户页面接到同一个产品编号上。基础免费。",
      growth: "根据已确认的产品资料查找企业、核对公开来源。付费服务，目前少量开放。",
    } as const;
    const key = parts[0] as keyof typeof labels;
    return {
      title: `${labels[key]}｜万识 ONES`,
      description: descriptions[key],
      alternates: { canonical: `${origin}/${key}` },
      openGraph: {
        title: `${labels[key]}｜万识 ONES`,
        description: descriptions[key],
        url: `${origin}/${key}`,
        type: "website",
        locale: "zh_CN",
      },
    };
  }
  const result = await fetchPublicPage(parts, undefined, undefined, explicit);
  const language = resolveShowroomLanguage(explicit, result.page?.language);
  if (!result.page)
    return {
      title: language === "en" ? "Showra secure product page" : "Showra 安全产品页面",
      description:
        language === "en"
          ? "Secure supplier product and purchasing information."
          : "安全查看供应商产品与采购信息。",
      robots: { index: false, follow: false },
    };
  const page = result.page;
  const controlledPrivate =
    String(page.configuration.page_variant || "") === controlledPrivatePageVariant;
  if (controlledPrivate) {
    return {
      title: language === "en" ? "Showra internal research preview" : "Showra 内部研究预览",
      description:
        language === "en"
          ? "Controlled private research preview with no contact or delivery authority."
          : "受控私有研究预览，不授予联系、渠道或发送权限。",
      referrer: "no-referrer",
      robots: { index: false, follow: false, noarchive: true },
    };
  }
  const path = `/${parts.join("/")}`;
  const description =
    String(page.configuration.hero_description || "") ||
    page.organization.description ||
    (language === "en"
      ? `Browse verified products, specifications, and purchasing information from ${page.organization.brand_name || page.organization.name}.`
      : `浏览 ${page.organization.brand_name || page.organization.name} 已审核的产品、规格和采购信息。`);
  const localizedUrl = `${origin}${path}?lang=${encodeURIComponent(language)}`;
  return {
    title: `${page.name}｜${page.organization.brand_name || page.organization.name}`,
    description,
    alternates: {
      canonical: localizedUrl,
      languages: Object.fromEntries(
        (page.seo?.available_languages || [page.language]).map((language) => [
          language,
          `${origin}${path}?lang=${encodeURIComponent(language)}`,
        ]),
      ),
    },
    robots: {
      index: page.type === "PUBLIC_CATALOG" && page.seo_index,
      follow: true,
    },
    openGraph: {
      title: page.name,
      description,
      url: localizedUrl,
      type: "website",
      locale: language === "en" ? "en_US" : "zh_CN",
      alternateLocale: language === "en" ? ["zh_CN"] : ["en_US"],
    },
  };
}

export default async function CatchAllPage({
  params,
  searchParams,
}: {
  params: Promise<{ slug?: string[] }>;
  searchParams: Promise<{ lang?: string }>;
}) {
  const parts = (await params).slug || [];
  const lang = (await searchParams).lang;
  const explicit = lang === "en" || lang === "zh-CN" ? lang : undefined;
  if (parts.length === 0) return <MarketingLanding />;
  if (parts.length === 1 && ["wms", "catalog", "growth"].includes(parts[0])) {
    return <ProductLanding product={parts[0] as "wms" | "catalog" | "growth"} />;
  }
  const result = await fetchPublicPage(parts, undefined, undefined, explicit);
  const language = resolveShowroomLanguage(explicit, result.page?.language);
  const catalogIndex = parts.indexOf("p");
  const shareIndex = parts.indexOf("s");
  const basePath =
    shareIndex >= 0
      ? `/s/${parts[shareIndex + 1]}`
      : `/p/${catalogIndex >= 0 ? parts[catalogIndex + 1] : result.page?.public_slug || "jiaguang"}`;
  const controlledPrivate =
    String(result.page?.configuration.page_variant || "") === controlledPrivatePageVariant;
  const jsonLd =
    result.page && !controlledPrivate
      ? {
          "@context": "https://schema.org",
          "@type": "ItemList",
          name: result.page.name,
          url: `${origin}${basePath}?lang=${encodeURIComponent(language)}`,
          provider: {
            "@type": "Organization",
            name: result.page.organization.brand_name || result.page.organization.name,
          },
          itemListElement: result.page.products.map((product, index) => ({
            "@type": "ListItem",
            position: index + 1,
            item: {
              "@type": "Product",
              name: product.name.value || product.model_number.value,
              model: product.model_number.value,
              url: `${origin}${basePath}/products/${product.id}?lang=${encodeURIComponent(language)}`,
            },
          })),
        }
      : null;
  return (
    <>
      {jsonLd && (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{
            __html: JSON.stringify(jsonLd).replaceAll("<", "\\u003c"),
          }}
        />
      )}
      <ShowroomApp
        initialPage={result.page}
        initialState={result.state}
        initialLanguage={language}
        basePath={basePath}
      />
    </>
  );
}
