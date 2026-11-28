import { CompanyRegistryClient } from "./client.ts";

export function createCompanyRegistryClient(
  appCode: string | undefined
): CompanyRegistryClient | null {
  if (appCode === undefined || appCode === "") return null;
  return new CompanyRegistryClient(appCode);
}

export { CompanyRegistryClient } from "./client.ts";
export type { RegisteredCompany } from "./types.ts";
