export type RegisteredCompany = Readonly<{
  creditCode: string;
  companyName: string;
  businessScope: string;
  registeredAddress: string;
  businessStatus: string;
  industry: string;
  legalPerson: string;
  regCapital: string;
  establishDate: string | null;
  province: string;
  city: string;
  district: string;
}>;
