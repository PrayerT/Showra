import { describe, expect, it } from "vitest";
import { resolveShowroomLanguage, type PublicPage, type PublicProduct } from "./public-api";
import {
  isCuratedCatalogPage,
  resolveShowroomRoutePath,
  scopeShowroomNavigationTarget,
  shouldShowGeneratedAssetLabel,
} from "./showroom-app";

const generatedImage: PublicProduct["assets"][number] = {
  id: "asset-1",
  type: "SCENE_IMAGE",
  mime_type: "image/webp",
  generated: true,
  qa_status: "PASSED",
  public_visibility: "PUBLIC",
};

const pageWithAiLabels = (visible: boolean) =>
  ({ access: { downloads_allowed: false, ai_labels_visible: visible } }) as PublicPage;

describe("showroom language", () => {
  it("opens an English catalog in English unless the visitor picks Chinese", () => {
    expect(resolveShowroomLanguage(undefined, "en")).toBe("en");
    expect(resolveShowroomLanguage(undefined, "zh-CN")).toBe("zh-CN");
    expect(resolveShowroomLanguage("zh-CN", "en")).toBe("zh-CN");
    expect(resolveShowroomLanguage("en", "zh-CN")).toBe("en");
  });
});

describe("targeted showroom routing", () => {
  const basePath = "/s/customer-token";

  it("resolves every share-link child route relative to its own showroom", () => {
    expect(resolveShowroomRoutePath(basePath, basePath)).toBe("/");
    expect(resolveShowroomRoutePath(`${basePath}/products/product-1`, basePath)).toBe(
      "/products/product-1",
    );
    expect(resolveShowroomRoutePath(`${basePath}/compare`, basePath)).toBe("/compare");
    expect(resolveShowroomRoutePath(`${basePath}/procurement-list`, basePath)).toBe(
      "/procurement-list",
    );
    expect(resolveShowroomRoutePath(`${basePath}/inquiry`, basePath)).toBe("/inquiry");
    expect(resolveShowroomRoutePath(`${basePath}/inquiry/success`, basePath)).toBe(
      "/inquiry/success",
    );
  });

  it("keeps targeted navigation under the share token without double-prefixing", () => {
    expect(scopeShowroomNavigationTarget("/inquiry", basePath, true)).toBe(`${basePath}/inquiry`);
    expect(scopeShowroomNavigationTarget("/procurement-list", basePath, true)).toBe(
      `${basePath}/procurement-list`,
    );
    expect(scopeShowroomNavigationTarget(`${basePath}/compare`, basePath, true)).toBe(
      `${basePath}/compare`,
    );
    expect(scopeShowroomNavigationTarget("/inquiry", "/p/public-catalog", false)).toBe("/inquiry");
  });
});

describe("generated asset disclosure", () => {
  it("shows the AI disclosure only when the page allows buyer-facing AI labels", () => {
    expect(shouldShowGeneratedAssetLabel(generatedImage, pageWithAiLabels(true))).toBe(true);
    expect(shouldShowGeneratedAssetLabel(generatedImage, pageWithAiLabels(false))).toBe(false);
    expect(
      shouldShowGeneratedAssetLabel(
        { ...generatedImage, generated: false },
        pageWithAiLabels(true),
      ),
    ).toBe(false);
  });
});

describe("curated targeted catalogs", () => {
  const pageWithProducts = (count: number, type = "TARGETED") =>
    ({
      type,
      products: Array.from({ length: count }, (_, index) => ({ id: `product-${index}` })),
    }) as unknown as PublicPage;

  it("uses the focused catalog layout only for small multi-product targeted pages", () => {
    expect(isCuratedCatalogPage(pageWithProducts(4))).toBe(true);
    expect(isCuratedCatalogPage(pageWithProducts(1))).toBe(false);
    expect(isCuratedCatalogPage(pageWithProducts(7))).toBe(false);
    expect(isCuratedCatalogPage(pageWithProducts(4, "PUBLIC_CATALOG"))).toBe(false);
  });
});
