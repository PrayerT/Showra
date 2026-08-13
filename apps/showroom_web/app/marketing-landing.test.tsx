import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { MarketingLanding, ProductLanding } from "./marketing-landing";

describe("MarketingLanding V2", () => {
  it("explains the three products, their relationship, and pricing in plain language", () => {
    const markup = renderToStaticMarkup(<MarketingLanding />);

    expect(markup).toContain("一个产品编号，从仓库走到客户");
    expect(markup).toContain("仓库管理");
    expect(markup).toContain("产品图册");
    expect(markup).toContain("自动获客");
    expect(markup).toContain("基础免费");
    expect(markup).toContain("付费服务");
    expect(markup).toContain("库存以仓库为准");
    expect(markup).toContain("第一次联系前，由你确认具体活动");
    expect(markup).not.toContain("SKU");
    expect(markup).not.toContain("Pilot");
    expect(markup).not.toContain("自动成为事实");
  });

  it("uses internal routes and keeps the unfinished demo form honest", () => {
    const markup = renderToStaticMarkup(<MarketingLanding />);

    expect(markup).toContain('href="/wms"');
    expect(markup).toContain('href="/catalog"');
    expect(markup).toContain('href="/growth"');
    expect(markup).not.toContain('target="_blank"');
    expect(markup).toContain("怎么称呼");
    expect(markup).toContain("手机号码");
    expect(markup).not.toContain("预约成功");
  });

  it.each(["wms", "catalog", "growth"] as const)(
    "renders a distinct %s product detail page",
    (product) => {
      const markup = renderToStaticMarkup(<ProductLanding product={product} />);
      expect(markup).toContain("回到产品总览");
      expect(markup).toContain("三个实际场景");
      expect(markup).not.toContain('target="_blank"');
    },
  );
});
