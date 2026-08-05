import type { Metadata } from "next";
import { headers } from "next/headers";
import type { ReactNode } from "react";
import "./styles.css";
import "./a11y.css";

export const metadata: Metadata = {
  title: "Showra｜可信产品展厅",
  description: "浏览经供应商审核的工业与户外照明产品，创建采购清单并提交询价。",
};

export default async function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  const requestHeaders = await headers();
  const language = requestHeaders.get("x-showra-language") === "en" ? "en" : "zh-CN";
  return (
    <html lang={language}>
      <body>{children}</body>
    </html>
  );
}
