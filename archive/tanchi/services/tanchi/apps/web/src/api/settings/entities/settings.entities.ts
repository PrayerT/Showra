export type SettingsIcp = Readonly<{
  id: string | null;
  name: string;
  archetype: string;
  description: string;
  perceivedValue: string;
  angle: string;
  goldenRule: string;
}>;

export type SettingsFollowUp = Readonly<{
  intervals: ReadonlyArray<number>;
  excludedWeekdays: ReadonlyArray<number>;
}>;

export type SettingsMarket = Readonly<{
  id: string | null;
  name: string;
  country: string;
  region: string;
  outreachLanguage: string;
  companyProfile: string;
  leadsPerDay: number;
  runsPerDay: number;
  followUp: SettingsFollowUp;
  icps: ReadonlyArray<SettingsIcp>;
}>;

export type ShowraProduct = Readonly<{
  name: string;
  sellingPoints: ReadonlyArray<string>;
  applicationScenarios: ReadonlyArray<string>;
  parameters: ReadonlyArray<Readonly<{ key: string; value: string }>>;
  images: ReadonlyArray<string>;
}>;

export type SettingsDto = Readonly<{
  company: Readonly<{ name: string; website: string }>;
  resources: Readonly<{ productPageUrl: string | null; salesDeckUrl: string | null }>;
  product?: ShowraProduct;
  markets: ReadonlyArray<SettingsMarket>;
}>;

export type CatalogProductDto = Readonly<{
  snapshot_id: string;
  product_id: string;
  name: string;
  model_number: string | null;
  status: string;
  category: string | null;
  snapshot_version: number;
}>;

export type GeneratedProfileDto = Readonly<{ companyProfile: string }>;
