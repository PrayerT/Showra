import type { MetadataRoute } from "next";
export default function robots(): MetadataRoute.Robots {
  const origin = process.env.SHOWRA_PUBLIC_ORIGIN || "http://localhost:3000";
  return {
    rules: {
      userAgent: "*",
      allow: ["/", "/wms", "/catalog", "/growth", "/p/"],
      disallow: ["/s/", "/inquiry", "/procurement-list"],
    },
    sitemap: `${origin}/sitemap.xml`,
  };
}
