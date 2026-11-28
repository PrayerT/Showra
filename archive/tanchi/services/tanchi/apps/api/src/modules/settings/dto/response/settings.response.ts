export type SettingsIcpDto = Readonly<{
  id: string;
  name: string;
  archetype: string;
  description: string;
  perceivedValue: string;
  angle: string;
  goldenRule: string;
}>;

export type SettingsMarketDto = Readonly<{
  id: string;
  name: string;
  country: string;
  region: string;
  outreachLanguage: string;
  companyProfile: string;
  followUp: Readonly<{
    intervals: ReadonlyArray<number>;
    excludedWeekdays: ReadonlyArray<number>;
  }>;
  leadsPerDay: number;
  runsPerDay: number;
  icps: ReadonlyArray<SettingsIcpDto>;
}>;

export type ShowraProductDto = Readonly<{
  name: string;
  sellingPoints: ReadonlyArray<string>;
  applicationScenarios: ReadonlyArray<string>;
  parameters: ReadonlyArray<Readonly<{ key: string; value: string }>>;
  images: ReadonlyArray<string>;
}>;

export type SettingsDto = Readonly<{
  company: Readonly<{
    name: string;
    website: string;
  }>;
  resources: Readonly<{
    productPageUrl: string;
    salesDeckUrl: string;
  }>;
  product: ShowraProductDto;
  markets: ReadonlyArray<SettingsMarketDto>;
}>;

export type GeneratedCompanyProfileDto = Readonly<{
  companyProfile: string;
}>;
