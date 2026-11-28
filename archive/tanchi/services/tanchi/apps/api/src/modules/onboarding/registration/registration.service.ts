import { createHash, createHmac, randomBytes, randomInt } from "node:crypto";
import { APIError } from "better-auth/api";
import type { BusinessLicenseOcr } from "@shared/business-license-ocr";
import type { CompanyRegistryClient, RegisteredCompany } from "@shared/company-registry";
import type { SmsSender } from "@shared/sms";
import type { auth as authInstance } from "@shared/auth";
import type { OnboardingRepository } from "../repository/onboarding/onboarding.repository.ts";
import type { RegistrationRepository } from "./registration.repository.ts";
import type * as RequestDto from "../dto/request/index.ts";
import type * as ResponseDto from "../dto/response/index.ts";
import {
  BusinessSignUpErrors,
  LicenseRecognitionErrors,
  PhoneVerificationErrors,
} from "../onboarding.errors.ts";
import {
  LICENSE_CHALLENGE_TTL_MS,
  PHONE_CODE_LENGTH,
  PHONE_CODE_TTL_MS,
  PHONE_RESEND_COOLDOWN_MS,
  PHONE_VERIFICATION_TOKEN_TTL_MS,
} from "../onboarding.constants.ts";
import * as onboardingUtils from "../onboarding.utils.ts";
import type {
  EnterpriseVerificationStatus,
  RegistrationProof,
  RegistryStatus,
} from "./registration.entities.ts";

type Auth = typeof authInstance;

type BusinessSignUpSuccess = Readonly<{
  setCookies: ReadonlyArray<string>;
  body: ResponseDto.SignedUpDto;
}>;

type RegistrationConfiguration = Readonly<{
  secret: string;
  outreachEmailDomain: string;
  signupDisabled: boolean;
}>;

export class BusinessRegistrationService {
  constructor(
    private readonly auth: Auth,
    private readonly onboardingRepository: OnboardingRepository,
    private readonly registrationRepository: RegistrationRepository,
    private readonly ocr: BusinessLicenseOcr | null,
    private readonly sms: SmsSender | null,
    private readonly companyRegistry: CompanyRegistryClient | null,
    private readonly configuration: RegistrationConfiguration
  ) {}

  async recognizeLicense(
    image: Uint8Array,
    mimeType: string
  ): Promise<
    ResponseDto.RecognizedBusinessLicenseDto | LicenseRecognitionErrors
  > {
    if (this.configuration.signupDisabled) {
      return LicenseRecognitionErrors.signupDisabled;
    }
    if (this.ocr === null) return LicenseRecognitionErrors.ocrUnavailable;
    try {
      const result = await this.ocr.recognize(image, mimeType);
      const registry = await this.lookupRegistry(result.fields.companyName);
      const registryStatus = resolveRegistryStatus(
        result.fields.unifiedSocialCreditCode,
        registry
      );
      const token = randomBytes(32).toString("base64url");
      const expiresAt = new Date(Date.now() + LICENSE_CHALLENGE_TTL_MS);
      await this.registrationRepository.createLicenseChallenge({
        id: Bun.randomUUIDv7(),
        tokenDigest: this.digest("license", token),
        documentSha256: createHash("sha256").update(image).digest("hex"),
        ocrProvider: result.provider,
        ocrModel: result.model,
        fields: result.fields,
        registryStatus,
        registrySnapshot:
          registry as unknown as Readonly<Record<string, unknown>> | null,
        expiresAt,
      });
      return {
        licenseToken: token,
        fields: result.fields,
        registryStatus,
        outreachEmailDomain: this.configuration.outreachEmailDomain,
        expiresAt: expiresAt.toISOString(),
      };
    } catch (error) {
      console.error(
        `[registration] license OCR failed: ${
          error instanceof Error ? error.message : String(error)
        }`
      );
      return LicenseRecognitionErrors.recognitionFailed;
    }
  }

  async requestPhoneVerification(
    dto: RequestDto.RequestPhoneVerificationDto
  ): Promise<ResponseDto.PhoneChallengeDto | PhoneVerificationErrors> {
    if (this.configuration.signupDisabled) {
      return PhoneVerificationErrors.signupDisabled;
    }
    if (this.sms === null) return PhoneVerificationErrors.smsUnavailable;
    const license = await this.registrationRepository.getLicenseByTokenDigest(
      this.digest("license", dto.licenseToken)
    );
    if (license === null) return PhoneVerificationErrors.invalidLicenseToken;
    const recent = await this.registrationRepository.getRecentPhoneChallenge(
      dto.phone
    );
    if (
      recent !== null &&
      Date.now() - recent.created_at.getTime() < PHONE_RESEND_COOLDOWN_MS
    ) {
      return PhoneVerificationErrors.resendTooSoon;
    }

    const challengeId = Bun.randomUUIDv7();
    const code = randomInt(0, 10 ** PHONE_CODE_LENGTH)
      .toString()
      .padStart(PHONE_CODE_LENGTH, "0");
    const expiresAt = new Date(Date.now() + PHONE_CODE_TTL_MS);
    try {
      await this.sms.sendVerificationCode(dto.phone, code);
    } catch (error) {
      console.error(
        `[registration] SMS send failed challenge=${challengeId}: ${
          error instanceof Error ? error.message : String(error)
        }`
      );
      return PhoneVerificationErrors.sendFailed;
    }
    await this.registrationRepository.createPhoneChallenge({
      id: challengeId,
      licenseChallengeId: license.id,
      phone: dto.phone,
      codeDigest: this.digest("phone-code", `${challengeId}:${dto.phone}:${code}`),
      expiresAt,
    });
    return { challengeId, expiresAt: expiresAt.toISOString() };
  }

  async verifyPhone(
    dto: RequestDto.VerifyPhoneDto
  ): Promise<ResponseDto.VerifiedPhoneDto | PhoneVerificationErrors> {
    if (this.configuration.signupDisabled) {
      return PhoneVerificationErrors.signupDisabled;
    }
    const verificationToken = randomBytes(32).toString("base64url");
    const tokenExpiresAt = new Date(
      Date.now() + PHONE_VERIFICATION_TOKEN_TTL_MS
    );
    const result = await this.verifyPhoneWithBoundPhone(
      dto.challengeId,
      dto.code,
      verificationToken,
      tokenExpiresAt
    );
    if (result === null) return PhoneVerificationErrors.invalidCode;
    if (!result.matched) {
      return result.attempts >= 5
        ? PhoneVerificationErrors.tooManyAttempts
        : PhoneVerificationErrors.invalidCode;
    }
    return {
      phoneVerificationToken: verificationToken,
      expiresAt: tokenExpiresAt.toISOString(),
    };
  }

  async signUp(
    dto: RequestDto.BusinessSignUpDto
  ): Promise<BusinessSignUpSuccess | BusinessSignUpErrors> {
    if (this.configuration.signupDisabled) {
      return BusinessSignUpErrors.signupDisabled;
    }
    const licenseTokenDigest = this.digest("license", dto.licenseToken);
    const phoneVerificationTokenDigest = this.digest(
      "phone-verification",
      dto.phoneVerificationToken
    );
    const proof = await this.registrationRepository.getRegistrationProof(
      licenseTokenDigest,
      phoneVerificationTokenDigest
    );
    if (proof === null) return BusinessSignUpErrors.invalidRegistrationProof;

    const email = `${dto.mailboxLocalPart}@${this.configuration.outreachEmailDomain}`;
    if (await this.onboardingRepository.existsUserByEmail(email)) {
      return BusinessSignUpErrors.mailboxTaken;
    }
    const userId = await this.tryCreateUser(email, dto.password, dto.contactName);
    if (userId === null) return BusinessSignUpErrors.signUpFailed;

    const organizationId = Bun.randomUUIDv7();
    const slug = onboardingUtils.buildOrgSlug(dto.company.name);
    try {
      await this.onboardingRepository.createOrganizationWithOwner({
        organizationId,
        name: dto.company.name,
        slug,
        userId,
        memberId: Bun.randomUUIDv7(),
      });
    } catch {
      await this.safeDeleteUser(userId);
      return BusinessSignUpErrors.organizationCreationFailed;
    }

    try {
      const finalized = await this.registrationRepository.finalizeRegistration({
        proof,
        licenseTokenDigest,
        phoneVerificationTokenDigest,
        organizationId,
        userId,
        loginEmail: email,
        companyName: dto.company.name,
        unifiedSocialCreditCode: dto.company.unifiedSocialCreditCode,
        legalRepresentative: dto.company.legalRepresentative,
        registeredAddress: dto.company.registeredAddress,
        businessScope: dto.company.businessScope,
        enterpriseVerificationStatus: resolveEnterpriseVerificationStatus(
          proof,
          dto.company.name,
          dto.company.unifiedSocialCreditCode
        ),
      });
      if (!finalized) {
        await this.safeDeleteOrganization(organizationId);
        await this.safeDeleteUser(userId);
        return BusinessSignUpErrors.invalidRegistrationProof;
      }
    } catch {
      await this.safeDeleteOrganization(organizationId);
      await this.safeDeleteUser(userId);
      return BusinessSignUpErrors.signUpFailed;
    }

    const setCookies = (await this.trySignIn(email, dto.password)) ?? [];
    return {
      setCookies,
      body: onboardingUtils.convertToSignedUpDto(
        {
          id: userId,
          email,
          firstName: dto.contactName,
          lastName: "",
          name: dto.contactName,
        },
        { id: organizationId, name: dto.company.name, slug }
      ),
    };
  }

  private async verifyPhoneWithBoundPhone(
    challengeId: string,
    code: string,
    verificationToken: string,
    tokenExpiresAt: Date
  ): Promise<Readonly<{ matched: boolean; attempts: number }> | null> {
    const challenge = await this.registrationRepository.getPhoneChallengeById(
      challengeId
    );
    if (challenge === null) return null;
    const suppliedCodeDigest = this.digest(
      "phone-code",
      `${challengeId}:${challenge.phone}:${code}`
    );
    return this.registrationRepository.verifyPhoneChallenge({
      id: challengeId,
      suppliedCodeDigest,
      verificationTokenDigest: this.digest(
        "phone-verification",
        verificationToken
      ),
      tokenExpiresAt,
    });
  }

  private async lookupRegistry(
    companyName: string
  ): Promise<RegisteredCompany | null> {
    if (this.companyRegistry === null) return null;
    return this.companyRegistry.verifyByName(companyName);
  }

  private digest(purpose: string, value: string): string {
    return createHmac("sha256", this.configuration.secret)
      .update(`${purpose}:${value}`)
      .digest("hex");
  }

  private async tryCreateUser(
    email: string,
    password: string,
    contactName: string
  ): Promise<string | null> {
    try {
      const result = await this.auth.api.signUpEmail({
        body: {
          email,
          password,
          name: contactName,
          firstName: contactName,
          lastName: "",
        },
      });
      return result.user.id;
    } catch (error) {
      if (error instanceof APIError) return null;
      console.error(
        `[registration] user creation failed: ${
          error instanceof Error ? error.message : String(error)
        }`
      );
      return null;
    }
  }

  private async trySignIn(
    email: string,
    password: string
  ): Promise<ReadonlyArray<string> | null> {
    try {
      const result = await this.auth.api.signInEmail({
        body: { email, password },
        returnHeaders: true,
      });
      return result.headers.getSetCookie();
    } catch {
      return null;
    }
  }

  private async safeDeleteUser(userId: string): Promise<void> {
    try {
      await this.onboardingRepository.deleteOneUser(userId);
    } catch {
      // Compensation is best effort; the original error is returned to the caller.
    }
  }

  private async safeDeleteOrganization(organizationId: string): Promise<void> {
    try {
      await this.onboardingRepository.deleteOneOrganization(organizationId);
    } catch {
      // Compensation is best effort; the original error is returned to the caller.
    }
  }
}

function normalizeCompanyValue(value: string): string {
  return value.replace(/[\s（）()]/g, "").toUpperCase();
}

function resolveRegistryStatus(
  ocrCreditCode: string,
  registry: RegisteredCompany | null
): RegistryStatus {
  if (registry === null) return "UNAVAILABLE";
  return normalizeCompanyValue(registry.creditCode) ===
    normalizeCompanyValue(ocrCreditCode)
    ? "MATCHED"
    : "REVIEW_REQUIRED";
}

function resolveEnterpriseVerificationStatus(
  proof: RegistrationProof,
  confirmedCompanyName: string,
  confirmedCreditCode: string
): EnterpriseVerificationStatus {
  const license = proof.licenseChallenge;
  if (license.registry_status === "REVIEW_REQUIRED") return "REVIEW_REQUIRED";

  const registry = license.registry_snapshot as Partial<RegisteredCompany> | null;
  if (
    license.registry_status === "MATCHED" &&
    registry !== null &&
    typeof registry.companyName === "string" &&
    typeof registry.creditCode === "string" &&
    normalizeCompanyValue(confirmedCompanyName) ===
      normalizeCompanyValue(registry.companyName) &&
    normalizeCompanyValue(confirmedCreditCode) ===
      normalizeCompanyValue(registry.creditCode)
  ) {
    return "REGISTRY_MATCHED";
  }

  if (
    normalizeCompanyValue(confirmedCompanyName) ===
      normalizeCompanyValue(license.extracted_fields.companyName) &&
    normalizeCompanyValue(confirmedCreditCode) ===
      normalizeCompanyValue(license.extracted_fields.unifiedSocialCreditCode)
  ) {
    return "OCR_EXTRACTED";
  }
  return "REVIEW_REQUIRED";
}
