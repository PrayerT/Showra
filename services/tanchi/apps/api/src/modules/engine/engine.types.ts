export type EngineProductParameter = Readonly<{
  key: string;
  value: string;
}>;

export type EngineProduct = Readonly<{
  name: string;
  sellingPoints: ReadonlyArray<string>;
  applicationScenarios: ReadonlyArray<string>;
  parameters: ReadonlyArray<EngineProductParameter>;
  images: ReadonlyArray<string>;
}>;

export type EngineOffer = Readonly<{
  companyName: string;
  website: string;
  productPageUrl: string;
  salesDeckUrl: string;
  product: EngineProduct;
}>;

export type MarketContext = Readonly<{
  country: string;
  region: string;
  outreachLanguage: string;
  companyProfile: string;
}>;
