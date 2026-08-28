import { describe, expect, it } from "bun:test";
import { parseBusinessLicenseContent } from "../../src/shared/business-license-ocr/client.ts";

const validFields = {
  companyName: "示例企业（个体工商户）",
  unifiedSocialCreditCode: "91320100MA1234567X",
  legalRepresentative: "示例经营者",
  registeredAddress: "示例地址",
  businessScope: "一般项目：示例经营范围",
  suggestedMailboxLocalPart: "example-company",
  confidence: 0.97,
};

describe("business license OCR response parsing", () => {
  it.each(["business_license", "business license", "营业执照"])(
    "accepts the recognized business-license label %s",
    (documentType) => {
      const parsed = parseBusinessLicenseContent(
        JSON.stringify({ documentType, ...validFields })
      );

      expect(parsed.companyName).toBe(validFields.companyName);
      expect(parsed.unifiedSocialCreditCode).toBe(
        validFields.unifiedSocialCreditCode
      );
    }
  );

  it("rejects an image that the model does not identify as a business license", () => {
    expect(() =>
      parseBusinessLicenseContent(
        JSON.stringify({ documentType: "unknown", ...validFields })
      )
    ).toThrow('business license OCR rejected document type "unknown"');
  });
});
