import { Hono } from "hono";
import { captureEvent } from "@shared/analytics";
import { zValidator } from "@hono/zod-validator";
import { sendError } from "@shared/errors";
import { requireAuth, type AuthVariables } from "@shared/middleware/requireAuth.ts";
import { rateLimit } from "@shared/ratelimit";
import { zodValidationHook } from "@shared/middleware/zodValidationHook.ts";
import {
  GENERATE_PROFILE_RATE_LIMIT,
  GENERATE_PROFILE_RATE_LIMIT_WINDOW_SECONDS,
  LICENSE_IMAGE_MAX_BYTES,
  LICENSE_RECOGNITION_RATE_LIMIT,
  PHONE_VERIFICATION_RATE_LIMIT,
  REGISTRATION_RATE_LIMIT_WINDOW_SECONDS,
  SIGN_UP_RATE_LIMIT,
  SIGN_UP_RATE_LIMIT_WINDOW_SECONDS,
} from "./onboarding.constants.ts";
import type { OnboardingService } from "./onboarding.service.ts";
import type { BusinessRegistrationService } from "./registration/registration.service.ts";
import * as RequestDto from "./dto/request/index.ts";
import {
  CompleteOnboardingErrors,
  GenerateProfileErrors,
  BusinessSignUpErrors,
  LicenseRecognitionErrors,
  OnboardingStateErrors,
  SaveOnboardingProgressErrors,
  SignUpErrors,
  PhoneVerificationErrors,
} from "./onboarding.errors.ts";

type SessionOrganization = Readonly<{
  activeOrganizationId?: string | null;
}>;

const ALLOWED_LICENSE_MIME_TYPES = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/heic",
  "image/heif",
]);

export function createOnboardingRouter(
  onboardingService: OnboardingService,
  businessRegistrationService: BusinessRegistrationService
) {
  return new Hono<{ Variables: AuthVariables }>()
    .post(
      "/business-license/recognize",
      rateLimit({
        name: "business-license-recognize",
        limit: LICENSE_RECOGNITION_RATE_LIMIT,
        windowSeconds: REGISTRATION_RATE_LIMIT_WINDOW_SECONDS,
        keyBy: "ip",
        failClosed: true,
      }),
      async (context) => {
        const form = await context.req.formData();
        const file = form.get("license");
        if (
          !(file instanceof File) ||
          file.size <= 0 ||
          file.size > LICENSE_IMAGE_MAX_BYTES ||
          !ALLOWED_LICENSE_MIME_TYPES.has(file.type)
        ) {
          return sendError(context, 400, LicenseRecognitionErrors.invalidImage);
        }
        const result = await businessRegistrationService.recognizeLicense(
          new Uint8Array(await file.arrayBuffer()),
          file.type
        );
        switch (result) {
          case LicenseRecognitionErrors.signupDisabled:
            return sendError(context, 403, result);
          case LicenseRecognitionErrors.invalidImage:
            return sendError(context, 400, result);
          case LicenseRecognitionErrors.ocrUnavailable:
          case LicenseRecognitionErrors.recognitionFailed:
            return sendError(context, 503, result);
        }
        return context.json(result);
      }
    )
    .post(
      "/phone/request",
      rateLimit({
        name: "registration-phone-request",
        limit: PHONE_VERIFICATION_RATE_LIMIT,
        windowSeconds: REGISTRATION_RATE_LIMIT_WINDOW_SECONDS,
        keyBy: "ip",
        failClosed: true,
      }),
      zValidator(
        "json",
        RequestDto.RequestPhoneVerificationDto,
        zodValidationHook
      ),
      async (context) => {
        const result = await businessRegistrationService.requestPhoneVerification(
          context.req.valid("json")
        );
        switch (result) {
          case PhoneVerificationErrors.signupDisabled:
            return sendError(context, 403, result);
          case PhoneVerificationErrors.invalidPhone:
          case PhoneVerificationErrors.invalidLicenseToken:
          case PhoneVerificationErrors.resendTooSoon:
            return sendError(context, 400, result);
          case PhoneVerificationErrors.smsUnavailable:
          case PhoneVerificationErrors.sendFailed:
            return sendError(context, 503, result);
          case PhoneVerificationErrors.invalidCode:
          case PhoneVerificationErrors.tooManyAttempts:
            return sendError(context, 400, result);
        }
        return context.json(result, 201);
      }
    )
    .post(
      "/phone/verify",
      rateLimit({
        name: "registration-phone-verify",
        limit: PHONE_VERIFICATION_RATE_LIMIT,
        windowSeconds: REGISTRATION_RATE_LIMIT_WINDOW_SECONDS,
        keyBy: "ip",
        failClosed: true,
      }),
      zValidator("json", RequestDto.VerifyPhoneDto, zodValidationHook),
      async (context) => {
        const result = await businessRegistrationService.verifyPhone(
          context.req.valid("json")
        );
        switch (result) {
          case PhoneVerificationErrors.signupDisabled:
            return sendError(context, 403, result);
          case PhoneVerificationErrors.invalidCode:
          case PhoneVerificationErrors.tooManyAttempts:
            return sendError(context, 400, result);
          case PhoneVerificationErrors.invalidPhone:
          case PhoneVerificationErrors.invalidLicenseToken:
          case PhoneVerificationErrors.smsUnavailable:
          case PhoneVerificationErrors.resendTooSoon:
          case PhoneVerificationErrors.sendFailed:
            return sendError(context, 400, result);
        }
        return context.json(result);
      }
    )
    .post(
      "/business-sign-up",
      rateLimit({
        name: "business-sign-up",
        limit: SIGN_UP_RATE_LIMIT,
        windowSeconds: SIGN_UP_RATE_LIMIT_WINDOW_SECONDS,
        keyBy: "ip",
        failClosed: true,
      }),
      zValidator("json", RequestDto.BusinessSignUpDto, zodValidationHook),
      async (context) => {
        const result = await businessRegistrationService.signUp(
          context.req.valid("json")
        );
        switch (result) {
          case BusinessSignUpErrors.invalidRegistrationProof:
          case BusinessSignUpErrors.invalidPassword:
          case BusinessSignUpErrors.invalidContactName:
          case BusinessSignUpErrors.invalidCompany:
          case BusinessSignUpErrors.invalidCreditCode:
          case BusinessSignUpErrors.invalidMailbox:
            return sendError(context, 400, result);
          case BusinessSignUpErrors.mailboxTaken:
            return sendError(context, 409, result);
          case BusinessSignUpErrors.signupDisabled:
            return sendError(context, 403, result);
          case BusinessSignUpErrors.signUpFailed:
          case BusinessSignUpErrors.organizationCreationFailed:
            return sendError(context, 500, result);
        }
        for (const cookie of result.setCookies) {
          context.header("Set-Cookie", cookie, { append: true });
        }
        return context.json(result.body, 201);
      }
    )
    .post(
      "/sign-up",
      rateLimit({
        name: "signUp",
        limit: SIGN_UP_RATE_LIMIT,
        windowSeconds: SIGN_UP_RATE_LIMIT_WINDOW_SECONDS,
        keyBy: "ip",
      }),
      zValidator("json", RequestDto.SignUpDto, zodValidationHook),
      async (context) => {
        const dto = context.req.valid("json");
        const result = await onboardingService.signUp(dto);

        switch (result) {
          case SignUpErrors.invalidEmail:
          case SignUpErrors.invalidPassword:
          case SignUpErrors.invalidFirstName:
          case SignUpErrors.invalidLastName:
          case SignUpErrors.invalidCompany:
          case SignUpErrors.signUpFailed:
            return sendError(context, 400, result);
          case SignUpErrors.emailAlreadyExists:
            return sendError(context, 409, result);
          case SignUpErrors.signupDisabled:
            return sendError(context, 403, result);
          case SignUpErrors.organizationCreationFailed:
            return sendError(context, 500, result);
        }

        for (const cookie of result.setCookies) {
          context.header("Set-Cookie", cookie, { append: true });
        }
        return context.json(result.body, 201);
      }
    )
    .get("/state", requireAuth(), async (context) => {
      const session = context.get("session") as SessionOrganization;
      const result = await onboardingService.getState(
        session.activeOrganizationId
      );

      switch (result) {
        case OnboardingStateErrors.noActiveOrganization:
          return sendError(context, 409, result);
      }

      return context.json(result);
    })
    .put(
      "/progress",
      requireAuth(),
      zValidator(
        "json",
        RequestDto.SaveOnboardingProgressDto,
        zodValidationHook
      ),
      async (context) => {
        const dto = context.req.valid("json");
        const session = context.get("session") as SessionOrganization;
        const result = await onboardingService.saveProgress(
          dto,
          session.activeOrganizationId
        );

        switch (result) {
          case SaveOnboardingProgressErrors.noActiveOrganization:
            return sendError(context, 409, result);
          case SaveOnboardingProgressErrors.invalidDraft:
            return sendError(context, 400, result);
        }

        captureEvent({
          distinctId: context.get("user").id,
          event: "onboarding_step_saved",
          properties: { step: dto.step },
        });
        return context.json(result);
      }
    )
    .post(
      "/complete",
      requireAuth(),
      zValidator("json", RequestDto.CompleteOnboardingDto, zodValidationHook),
      async (context) => {
        const dto = context.req.valid("json");
        const session = context.get("session") as SessionOrganization;
        const result = await onboardingService.completeOnboarding(
          dto,
          session.activeOrganizationId,
          context.req.raw.headers
        );

        switch (result) {
          case CompleteOnboardingErrors.invalidCompanyName:
          case CompleteOnboardingErrors.invalidWebsite:
          case CompleteOnboardingErrors.invalidResource:
          case CompleteOnboardingErrors.invalidIcp:
          case CompleteOnboardingErrors.tooManyIcps:
            return sendError(context, 400, result);
          case CompleteOnboardingErrors.noActiveOrganization:
            return sendError(context, 409, result);
          case CompleteOnboardingErrors.onboardingFailed:
            return sendError(context, 500, result);
        }

        captureEvent({
          distinctId: context.get("user").id,
          event: "onboarding_completed",
          properties: { icpCount: dto.icps.length },
        });
        return context.json(result);
      }
    )
    .post(
      "/generate-profile",
      requireAuth(),
      rateLimit({
        name: "onboarding-generate-profile",
        limit: GENERATE_PROFILE_RATE_LIMIT,
        windowSeconds: GENERATE_PROFILE_RATE_LIMIT_WINDOW_SECONDS,
      }),
      zValidator("json", RequestDto.GenerateProfileDto, zodValidationHook),
      async (context) => {
        const dto = context.req.valid("json");
        const result = await onboardingService.generateProfile(dto);

        switch (result) {
          case GenerateProfileErrors.invalidWebsite:
            return sendError(context, 400, result);
          case GenerateProfileErrors.generationFailed:
            return sendError(context, 500, result);
        }

        return context.json(result);
      }
    );
}
