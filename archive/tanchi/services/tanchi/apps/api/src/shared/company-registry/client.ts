import type { RegisteredCompany } from "./types.ts";

const REGISTRY_ENDPOINT =
  "https://paentbase.market.alicloudapi.com/utn/ic/Base/V2";
const REGISTRY_TIMEOUT_MS = 15000;

type RegistryData = Readonly<{
  CreditNo?: string | null;
  CompanyName?: string | null;
  BusinessScope?: string | null;
  CompanyAddress?: string | null;
  CompanyStatus?: string | null;
  Industry?: string | null;
  LegalPerson?: string | null;
  RegCapital?: string | null;
  EstablishDate?: string | null;
  Province?: string | null;
  City?: string | null;
  District?: string | null;
}>;

type RegistryResponse = Readonly<{
  statusCode?: number;
  statusMessage?: string;
  data?: RegistryData;
}>;

const textOrEmpty = (value: string | null | undefined): string => value ?? "";

export class CompanyRegistryClient {
  constructor(private readonly appCode: string) {}

  async verifyByName(name: string): Promise<RegisteredCompany | null> {
    try {
      const url = `${REGISTRY_ENDPOINT}?keyword=${encodeURIComponent(name)}`;
      const response = await fetch(url, {
        headers: { Authorization: `APPCODE ${this.appCode}` },
        signal: AbortSignal.timeout(REGISTRY_TIMEOUT_MS),
      });
      if (!response.ok) {
        throw new Error(`[company-registry] verify failed: ${response.status}`);
      }
      const body = (await response.json()) as RegistryResponse;
      const data = body.data;
      if (body.statusCode !== 1 || data === undefined) return null;
      const creditCode = textOrEmpty(data.CreditNo).trim();
      const companyName = textOrEmpty(data.CompanyName).trim();
      if (creditCode === "" || companyName === "") return null;
      return {
        creditCode,
        companyName,
        businessScope: textOrEmpty(data.BusinessScope),
        registeredAddress: textOrEmpty(data.CompanyAddress),
        businessStatus: textOrEmpty(data.CompanyStatus),
        industry: textOrEmpty(data.Industry),
        legalPerson: textOrEmpty(data.LegalPerson),
        regCapital: textOrEmpty(data.RegCapital),
        establishDate: data.EstablishDate ?? null,
        province: textOrEmpty(data.Province),
        city: textOrEmpty(data.City),
        district: textOrEmpty(data.District),
      };
    } catch (error) {
      console.error(
        `[company-registry] verifyByName failed name=${name}: ${
          error instanceof Error ? error.message : String(error)
        }`
      );
      return null;
    }
  }
}
