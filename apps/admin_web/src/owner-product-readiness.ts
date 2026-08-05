import type { RawProduct } from "./api";

const confirmedText = (field: RawProduct["name"]) =>
  field?.confirmation_status === "confirmed" && Boolean(String(field.value || "").trim());

export function ownerProductReadyReasons(product: RawProduct) {
  const reasons = Array.isArray(product.customer_ready_reasons)
    ? product.customer_ready_reasons.map((reason) =>
        reason === "还没有选好给客户看的图片" ? "还没有选好给客户看的处理图" : reason,
      )
    : [];
  if (!Array.isArray(product.customer_ready_reasons)) {
    if ((product.commercial_terms || {})._demo_data === true) reasons.push("这是演示产品");
    if (product.status !== "ACTIVE") reasons.push("还没有确认可给客户看");
    if (!confirmedText(product.name)) reasons.push("产品名称尚未确认");
    if (!confirmedText(product.description)) reasons.push("产品说明尚未确认");
    if (product.model_number?.value && product.model_number.confirmation_status !== "confirmed")
      reasons.push("产品型号尚未确认");
    if (!product.category_id) reasons.push("还没有选择产品分类");
  }
  if (!ownerCustomerImageCount(product)) reasons.push("还没有选好给客户看的处理图");
  return Array.from(new Set(reasons));
}

export function ownerCustomerImageCount(product: RawProduct) {
  return product.assets.filter(
    (asset) =>
      asset.mime_type.startsWith("image/") &&
      ownerAssetCanBePublic(asset) &&
      asset.public_visibility === "PUBLIC",
  ).length;
}

export function ownerGeneratedImageReviewCount(product: RawProduct) {
  return product.assets.filter(
    (asset) =>
      asset.generated === true &&
      asset.mime_type.startsWith("image/") &&
      asset.type !== "ORIGINAL_IMAGE" &&
      asset.qa_status === "NEEDS_REVIEW",
  ).length;
}

export function ownerAssetCanBePublic(asset: RawProduct["assets"][number]) {
  return asset.type !== "ORIGINAL_IMAGE" && asset.qa_status === "PASSED";
}

export function ownerProductIsReady(product: RawProduct) {
  return ownerProductReadyReasons(product).length === 0;
}
