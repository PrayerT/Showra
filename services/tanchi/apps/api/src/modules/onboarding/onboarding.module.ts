import { auth } from "@shared/auth";
import { db } from "../../db.ts";
import { env } from "../../env.ts";
import { OnboardingPostgres } from "./repository/onboarding/onboarding.postgres.ts";
import { OnboardingRepository } from "./repository/onboarding/onboarding.repository.ts";
import { OnboardingService } from "./onboarding.service.ts";
import { createOnboardingRouter } from "./onboarding.controller.ts";
import { createBusinessLicenseOcr } from "@shared/business-license-ocr";
import { createSmsSender } from "@shared/sms";
import { createCompanyRegistryClient } from "@shared/company-registry";
import { RegistrationPostgres } from "./registration/registration.postgres.ts";
import { RegistrationRepository } from "./registration/registration.repository.ts";
import { BusinessRegistrationService } from "./registration/registration.service.ts";

const onboardingRepository = new OnboardingRepository(
  new OnboardingPostgres(db)
);

const onboardingService = new OnboardingService(
  auth,
  onboardingRepository,
  env.DISABLE_SIGNUP === "true" || env.ALLOW_LEGACY_EMAIL_SIGNUP !== "true"
);

const registrationRepository = new RegistrationRepository(
  new RegistrationPostgres(db)
);
const businessRegistrationService = new BusinessRegistrationService(
  auth,
  onboardingRepository,
  registrationRepository,
  createBusinessLicenseOcr(
    env.DASHSCOPE_API_KEY,
    env.BUSINESS_LICENSE_OCR_MODEL
  ),
  createSmsSender({
    accessKeyId: env.ALIBABA_CLOUD_ACCESS_KEY_ID,
    accessKeySecret: env.ALIBABA_CLOUD_ACCESS_KEY_SECRET,
    signName: env.ALIYUN_SMS_SIGN_NAME,
    templateCode: env.ALIYUN_SMS_TEMPLATE_CODE,
  }),
  createCompanyRegistryClient(env.GONGSHANG_APPCODE),
  {
    secret: env.AUTH_SECRET,
    outreachEmailDomain: env.OUTREACH_EMAIL_DOMAIN,
    signupDisabled: env.DISABLE_SIGNUP === "true",
  }
);

export const onboardingRouter = createOnboardingRouter(
  onboardingService,
  businessRegistrationService
);
