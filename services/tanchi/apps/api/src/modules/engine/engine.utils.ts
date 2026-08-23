import type { EngineProduct } from "./engine.types.ts";

export function extractJson(text: string): unknown {
  const fenced = text.match(/```(?:json)?\s*([\s\S]*?)```/i);
  const candidate = fenced?.[1] ?? text;
  const start = candidate.indexOf("{");
  const end = candidate.lastIndexOf("}");
  if (start === -1 || end === -1 || end < start) {
    throw new Error("[engine] no JSON object found in LLM output");
  }
  return JSON.parse(candidate.slice(start, end + 1));
}

export function productLines(product: EngineProduct): ReadonlyArray<string> {
  const lines: string[] = [];
  if (product.name !== "") lines.push(`- Product name: ${product.name}`);
  if (product.sellingPoints.length > 0) {
    lines.push("- Selling points:");
    for (const point of product.sellingPoints) lines.push(`    - ${point}`);
  }
  if (product.applicationScenarios.length > 0) {
    lines.push("- Application scenarios:");
    for (const scenario of product.applicationScenarios) {
      lines.push(`    - ${scenario}`);
    }
  }
  if (product.parameters.length > 0) {
    lines.push("- Key parameters:");
    for (const parameter of product.parameters) {
      lines.push(`    - ${parameter.key}: ${parameter.value}`);
    }
  }
  if (product.images.length > 0) {
    lines.push(`- Product images: ${product.images.join(", ")}`);
  }
  return lines;
}

export function lengthBucket(body: string): string {
  const length = body.length;
  if (length < 400) return "short";
  if (length < 900) return "medium";
  return "long";
}

export function normalizeDomain(domain: string): string {
  return domain
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, "")
    .replace(/^www\./, "")
    .replace(/\/.*$/, "");
}
