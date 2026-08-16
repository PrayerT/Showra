import type { MetadataRoute } from "next";
import { SERVER_API_BASE } from "./public-api";
export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const origin = process.env.SHOWRA_PUBLIC_ORIGIN || "http://localhost:3000";
  const marketingPages: MetadataRoute.Sitemap = ["", "/wms", "/catalog", "/growth"].map(
    (path, index) => ({
      url: `${origin}${path}`,
      changeFrequency: "weekly" as const,
      priority: index === 0 ? 1 : 0.9,
    }),
  );
  try {
    const response = await fetch(`${SERVER_API_BASE}/public/catalogs`, {
      cache: "no-store",
      headers: { "X-Forwarded-Proto": "https" },
    });
    if (!response.ok) return marketingPages;
    const pages: Array<{
      slug: string;
      updated_at: string;
      products: Array<{ id: string }>;
    }> = await response.json();
    return [
      ...marketingPages,
      ...pages.flatMap((page) => [
      {
        url: `${origin}/p/${page.slug}`,
        lastModified: page.updated_at,
        changeFrequency: "weekly" as const,
        priority: 1,
      },
      ...page.products.map((product) => ({
        url: `${origin}/p/${page.slug}/products/${product.id}`,
        lastModified: page.updated_at,
        changeFrequency: "monthly" as const,
        priority: 0.8,
      })),
      ]),
    ];
  } catch {
    return marketingPages;
  }
}
