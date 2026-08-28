import { DashScopeBusinessLicenseOcr } from "./client.ts";
import type { BusinessLicenseOcr } from "./types.ts";

export function createBusinessLicenseOcr(
  apiKey: string | undefined,
  model: string
): BusinessLicenseOcr | null {
  if (apiKey === undefined || apiKey.trim() === "") return null;
  return new DashScopeBusinessLicenseOcr(apiKey, model);
}

export type {
  BusinessLicenseFields,
  BusinessLicenseOcr,
  BusinessLicenseOcrResult,
} from "./types.ts";
