import { ShowroomApp } from "../showroom-app";
import { fetchPublicPage } from "../public-api";
import type { Metadata } from "next";

const origin = process.env.SHOWRA_PUBLIC_ORIGIN || "http://localhost:3000";

export async function generateMetadata({
  params,
  searchParams,
}: {
  params: Promise<{ slug?: string[] }>;
  searchParams: Promise<{ lang?: string }>;
}): Promise<Metadata> {
  const parts = (await params).slug || [];
  const lang = (await searchParams).lang;
  const language = lang === "en" ? "en" : "zh-CN";
  const result = await fetchPublicPage(parts, undefined, undefined, lang);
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
  const language = lang === "en" ? "en" : "zh-CN";
  const result = await fetchPublicPage(parts, undefined, undefined, lang);
  const catalogIndex = parts.indexOf("p");
  const shareIndex = parts.indexOf("s");
  const basePath =
    shareIndex >= 0
      ? `/s/${parts[shareIndex + 1]}`
      : `/p/${catalogIndex >= 0 ? parts[catalogIndex + 1] : result.page?.public_slug || "jiaguang"}`;
  const jsonLd = result.page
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
