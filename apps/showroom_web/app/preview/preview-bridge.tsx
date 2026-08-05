"use client";

import { useEffect, useState } from "react";
import { ShowroomApp } from "../showroom-app";
import type { PublicPage } from "../public-api";

type PreviewMessage = {
  type: "showra:preview-page";
  page: PublicPage;
};

export function ShowroomPreviewBridge() {
  const [page, setPage] = useState<PublicPage>();

  useEffect(() => {
    const receive = (event: MessageEvent<PreviewMessage>) => {
      if (event.data?.type !== "showra:preview-page") return;
      setPage(event.data.page);
    };
    window.addEventListener("message", receive);
    window.parent.postMessage({ type: "showra:preview-ready" }, "*");
    return () => window.removeEventListener("message", receive);
  }, []);

  if (!page)
    return (
      <main className="preview-bridge-loading" role="status">
        <span />
        正在同步真实页面预览…
      </main>
    );

  return <ShowroomApp initialPage={page} basePath="/preview" previewMode />;
}
