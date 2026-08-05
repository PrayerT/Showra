import type { Metadata } from "next";
import { ShowroomPreviewBridge } from "./preview-bridge";

export const metadata: Metadata = {
  title: "销售页面实时预览",
  robots: { index: false, follow: false },
};

export default function PreviewPage() {
  return <ShowroomPreviewBridge />;
}
