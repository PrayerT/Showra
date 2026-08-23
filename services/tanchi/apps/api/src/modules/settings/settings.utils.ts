import type * as ResponseDto from "./dto/response/index.ts";
import type {
  PgIcp,
  PgMarket,
  PgOrganizationProfile,
} from "./repository/settings/settings.entities.ts";

export function convertPgIcpToSettingsIcpDto(
  icp: PgIcp
): ResponseDto.SettingsIcpDto {
  return {
    id: icp.id,
    name: icp.name,
    archetype: icp.archetype ?? "",
    description: icp.description,
    perceivedValue: icp.perceived_value ?? "",
    angle: icp.angle ?? "",
    goldenRule: icp.golden_rule ?? "",
  };
}

function convertPgMarketToSettingsMarketDto(
  market: PgMarket,
  icps: ReadonlyArray<PgIcp>
): ResponseDto.SettingsMarketDto {
  return {
    id: market.id,
    name: market.name,
    country: market.country,
    region: market.region,
    outreachLanguage: market.outreach_language,
    companyProfile: market.company_profile,
    followUp: {
      intervals: market.follow_up_intervals,
      excludedWeekdays: market.excluded_weekdays,
    },
    leadsPerDay: market.leads_per_day,
    runsPerDay: market.runs_per_day,
    icps: icps.map(convertPgIcpToSettingsIcpDto),
  };
}

export function convertToSettingsDto(
  organizationName: string,
  profile: PgOrganizationProfile | null,
  markets: ReadonlyArray<PgMarket>,
  icps: ReadonlyArray<PgIcp>
): ResponseDto.SettingsDto {
  const icpsByMarket = icps.reduce<Map<string, ReadonlyArray<PgIcp>>>(
    (accumulator, icp) => {
      const current = accumulator.get(icp.market_id) ?? [];
      return accumulator.set(icp.market_id, [...current, icp]);
    },
    new Map()
  );

  return {
    company: {
      name: organizationName,
      website: profile?.website ?? "",
    },
    resources: {
      productPageUrl: profile?.product_page_url ?? "",
      salesDeckUrl: profile?.sales_deck_url ?? "",
    },
    product: convertPgProductToShowraProductDto(profile?.product_data ?? null),
    markets: markets.map((market) =>
      convertPgMarketToSettingsMarketDto(
        market,
        icpsByMarket.get(market.id) ?? []
      )
    ),
  };
}

function convertPgProductToShowraProductDto(
  raw: Readonly<Record<string, unknown>> | null
): ResponseDto.ShowraProductDto {
  const stringArray = (value: unknown): ReadonlyArray<string> =>
    Array.isArray(value)
      ? value.filter((item): item is string => typeof item === "string")
      : [];
  const parameters = Array.isArray(raw?.parameters)
    ? (raw.parameters as ReadonlyArray<unknown>)
        .filter(
          (item): item is Record<string, unknown> =>
            typeof item === "object" && item !== null
        )
        .map((item) => {
          const record = item as Record<string, unknown>;
          return {
            key: typeof record.key === "string" ? record.key : "",
            value: String(record.value ?? ""),
          };
        })
        .filter((item) => item.key !== "")
    : [];
  return {
    name: typeof raw?.name === "string" ? raw.name : "",
    sellingPoints: stringArray(raw?.sellingPoints),
    applicationScenarios: stringArray(raw?.applicationScenarios),
    parameters,
    images: stringArray(raw?.images),
  };
}
