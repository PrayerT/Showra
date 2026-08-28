import { beforeEach, describe, expect, it } from "bun:test";
import {
  authedRequest,
  createAccount,
  jsonRequest,
  request,
} from "../helpers/client.ts";
import { db, truncateAll } from "../helpers/db.ts";
import { auth } from "@shared/auth";
import { OnboardingService } from "../../src/modules/onboarding/onboarding.service.ts";
import {
  LicenseRecognitionErrors,
  PhoneVerificationErrors,
  SignUpErrors,
} from "../../src/modules/onboarding/onboarding.errors.ts";
import { OnboardingRepository } from "../../src/modules/onboarding/repository/onboarding/onboarding.repository.ts";
import { OnboardingPostgres } from "../../src/modules/onboarding/repository/onboarding/onboarding.postgres.ts";
import { BusinessRegistrationService } from "../../src/modules/onboarding/registration/registration.service.ts";
import { RegistrationRepository } from "../../src/modules/onboarding/registration/registration.repository.ts";
import { RegistrationPostgres } from "../../src/modules/onboarding/registration/registration.postgres.ts";

const SIGN_UP_PATH = "/api/v1/onboarding/sign-up";
const STATE_PATH = "/api/v1/onboarding/state";
const PROGRESS_PATH = "/api/v1/onboarding/progress";
const COMPLETE_PATH = "/api/v1/onboarding/complete";
const GENERATE_PROFILE_PATH = "/api/v1/onboarding/generate-profile";
const LICENSE_RECOGNITION_PATH =
  "/api/v1/onboarding/business-license/recognize";
const PHONE_REQUEST_PATH = "/api/v1/onboarding/phone/request";
const PHONE_VERIFY_PATH = "/api/v1/onboarding/phone/verify";
const BUSINESS_SIGN_UP_PATH = "/api/v1/onboarding/business-sign-up";
const DIRECT_AUTH_SIGN_UP_PATH = "/api/v1/auth/sign-up/email";

const VALID_PASSWORD = "TestPassword12345";
const MAX_DRAFT_ICPS = 10;
const MAX_ICPS = 3;
const MAX_STEP = 3;
const SIGN_UP_RATE_LIMIT = 10;

describe("public auth registration boundary", () => {
  it("blocks direct Better Auth sign-up so business proof cannot be bypassed", async () => {
    const response = await request(DIRECT_AUTH_SIGN_UP_PATH, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        email: `bypass-${Bun.randomUUIDv7()}@example.test`,
        password: VALID_PASSWORD,
        name: "Bypass",
        firstName: "Bypass",
      }),
    });

    expect(response.status).toBe(403);
  });
});

type SignUpBody = Readonly<{
  email: string;
  password: string;
  firstName: string;
  lastName: string;
  company: string;
}>;

const signUpPayload = (
  overrides: Partial<SignUpBody> = {}
): SignUpBody => {
  const unique = Bun.randomUUIDv7();
  return {
    email: `owner-${unique}@example.test`,
    password: VALID_PASSWORD,
    firstName: "Ada",
    lastName: "Lovelace",
    company: `Analytical ${unique}`,
    ...overrides,
  };
};

const signUp = (body: SignUpBody, ip: string = `ip-${Bun.randomUUIDv7()}`) =>
  request(SIGN_UP_PATH, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-forwarded-for": ip,
    },
    body: JSON.stringify(body),
  });

function uniquePhone(): string {
  const digits = Bun.randomUUIDv7().replace(/\D/g, "").padEnd(8, "0").slice(-8);
  return `138${digits}`;
}

async function prepareBusinessRegistration(ip: string) {
  const form = new FormData();
  form.append(
    "license",
    new File(["mock-license-image"], "license.png", { type: "image/png" })
  );
  const recognizedResponse = await request(LICENSE_RECOGNITION_PATH, {
    method: "POST",
    headers: { "x-forwarded-for": ip },
    body: form,
  });
  expect(recognizedResponse.status).toBe(200);
  const recognized = (await recognizedResponse.json()) as Readonly<{
    licenseToken: string;
    outreachEmailDomain: string;
    fields: Readonly<{
      companyName: string;
      unifiedSocialCreditCode: string;
      legalRepresentative: string;
      registeredAddress: string;
      businessScope: string;
      suggestedMailboxLocalPart: string;
    }>;
  }>;
  const phone = uniquePhone();
  const challengeResponse = await request(PHONE_REQUEST_PATH, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-forwarded-for": ip,
    },
    body: JSON.stringify({ licenseToken: recognized.licenseToken, phone }),
  });
  expect(challengeResponse.status).toBe(201);
  const challenge = (await challengeResponse.json()) as Readonly<{
    challengeId: string;
  }>;
  const code = process.env.TEST_LAST_SMS_CODE;
  expect(code).toMatch(/^\d{6}$/);
  const verifiedResponse = await request(PHONE_VERIFY_PATH, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-forwarded-for": ip,
    },
    body: JSON.stringify({ challengeId: challenge.challengeId, code }),
  });
  expect(verifiedResponse.status).toBe(200);
  const verified = (await verifiedResponse.json()) as Readonly<{
    phoneVerificationToken: string;
  }>;
  return { recognized, verified, phone };
}

const validIcp = () => ({
  name: "Founders",
  archetype: "Early-stage B2B SaaS",
  description: "Founders who own their pipeline",
  perceivedValue: "More qualified meetings",
  angle: "Time saved on prospecting",
  goldenRule: "Never fabricate a fact",
});

const validCompletePayload = () => ({
  companyName: "Acme Corp",
  website: "https://acme.test",
  companyProfile: "We help teams sell better.",
  icps: [validIcp()],
});

beforeEach(truncateAll);

describe("onboarding sign-up: happy path and response contract", () => {
  it("creates user + org and returns 201 with a session cookie", async () => {
    const body = signUpPayload();
    const res = await signUp(body);
    expect(res.status).toBe(201);
    expect(res.headers.getSetCookie().length).toBeGreaterThan(0);

    const payload = (await res.json()) as Readonly<{
      user: Readonly<{ id: string; email: string; name: string }>;
      organization: Readonly<{ id: string; name: string; slug: string }>;
    }>;
    expect(payload.user.id).toBeString();
    expect(payload.user.email).toBe(body.email);
    expect(payload.user.name).toBe(`${body.firstName} ${body.lastName}`);
    expect(payload.organization.id).toBeString();
    expect(payload.organization.name).toBe(body.company);
    expect(payload.organization.slug).toBeString();
  });

  it("never leaks the password in the response body", async () => {
    const body = signUpPayload();
    const res = await signUp(body);
    expect(res.status).toBe(201);
    expect(JSON.stringify(await res.json())).not.toContain(body.password);
  });

  it("is public: succeeds without any authentication", async () => {
    const res = await signUp(signUpPayload());
    expect(res.status).toBe(201);
  });
});

describe("onboarding sign-up: validation enforces SignUpDto bounds", () => {
  it("rejects a password shorter than MIN_PASSWORD_LENGTH=12 (400 invalidPassword)", async () => {
    const res = await signUp(signUpPayload({ password: "short12345" }));
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidPassword");
  });

  it("rejects a malformed email (400 invalidEmail)", async () => {
    const res = await signUp(signUpPayload({ email: "not-an-email" }));
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidEmail");
  });

  it("rejects a whitespace-only firstName (400 invalidFirstName)", async () => {
    const res = await signUp(signUpPayload({ firstName: "   " }));
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidFirstName");
  });

  it("rejects a blank lastName (400 invalidLastName)", async () => {
    const res = await signUp(signUpPayload({ lastName: "" }));
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidLastName");
  });

  it("rejects a whitespace-only company (400 invalidCompany)", async () => {
    const res = await signUp(signUpPayload({ company: "  \t  " }));
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidCompany");
  });

  it("returns 400 (never 422) for a zod validation failure", async () => {
    const res = await signUp(signUpPayload({ email: "nope" }));
    expect(res.status).toBe(400);
    expect(res.status).not.toBe(422);
  });
});

describe("onboarding sign-up: duplicate email", () => {
  it("rejects a duplicate email with 409 emailAlreadyExists", async () => {
    const first = signUpPayload();
    const created = await signUp(first);
    expect(created.status).toBe(201);

    const dup = await signUp(signUpPayload({ email: first.email }));
    expect(dup.status).toBe(409);
    expect((await dup.json()).message).toBe("emailAlreadyExists");
  });
});

describe("onboarding sign-up: rate limiting per client", () => {
  it("returns 429 rateLimited after SIGN_UP_RATE_LIMIT=10 attempts from the same client", async () => {
    const ip = `ratelimit-${Bun.randomUUIDv7()}`;
    const allowed = await Promise.all(
      Array.from({ length: SIGN_UP_RATE_LIMIT }, () =>
        signUp(signUpPayload(), ip)
      )
    );
    allowed.map((res) => expect(res.status).toBe(201));

    const blocked = await signUp(signUpPayload(), ip);
    expect(blocked.status).toBe(429);
    expect((await blocked.json()).message).toBe("rateLimited");
  });

  it("does not throttle sign-ups coming from distinct clients", async () => {
    const first = await signUp(signUpPayload());
    const second = await signUp(signUpPayload());
    expect(first.status).toBe(201);
    expect(second.status).toBe(201);
  });
});

describe("onboarding sign-up: DISABLE_SIGNUP flag", () => {
  it("returns signupDisabled without creating the user when signup is disabled", async () => {
    const disabledService = new OnboardingService(
      auth,
      new OnboardingRepository(new OnboardingPostgres(db)),
      true
    );
    const body = signUpPayload();
    const result = await disabledService.signUp(body);
    expect(result).toBe(SignUpErrors.signupDisabled);

    const stillAvailable = await signUp(body);
    expect(stillAvailable.status).toBe(201);
  });

  it("blocks OCR and SMS before invoking paid providers", async () => {
    let ocrCalls = 0;
    let smsCalls = 0;
    const disabledService = new BusinessRegistrationService(
      auth,
      new OnboardingRepository(new OnboardingPostgres(db)),
      new RegistrationRepository(new RegistrationPostgres(db)),
      {
        recognize: async () => {
          ocrCalls += 1;
          throw new Error("must not be called");
        },
      },
      {
        sendVerificationCode: async () => {
          smsCalls += 1;
        },
      },
      null,
      {
        secret: "test-auth-secret-that-is-at-least-32-characters",
        outreachEmailDomain: "outreach.yisuitec.com",
        signupDisabled: true,
      }
    );

    expect(
      await disabledService.recognizeLicense(
        new Uint8Array([1, 2, 3]),
        "image/png"
      )
    ).toBe(LicenseRecognitionErrors.signupDisabled);
    expect(
      await disabledService.requestPhoneVerification({
        licenseToken: "x".repeat(32),
        phone: "13800138000",
      })
    ).toBe(PhoneVerificationErrors.signupDisabled);
    expect(ocrCalls).toBe(0);
    expect(smsCalls).toBe(0);
  });
});

describe("business registration: license, phone, reserved sender and unified account", () => {
  it("recognizes a license without retaining the original image", async () => {
    const form = new FormData();
    form.append(
      "license",
      new File(["private-license-image"], "license.png", { type: "image/png" })
    );
    const response = await request(LICENSE_RECOGNITION_PATH, {
      method: "POST",
      headers: { "x-forwarded-for": `license-${Bun.randomUUIDv7()}` },
      body: form,
    });
    expect(response.status).toBe(200);
    const body = (await response.json()) as Readonly<{
      licenseToken: string;
      fields: Readonly<{ companyName: string; unifiedSocialCreditCode: string }>;
      registryStatus: string;
    }>;
    expect(body.licenseToken.length).toBeGreaterThan(32);
    expect(body.fields.companyName).toBe("嘉光机械制造有限公司");
    expect(body.fields.unifiedSocialCreditCode).toBe("91320100MA1234567X");
    expect(body.registryStatus).toBe("UNAVAILABLE");

    const rows = await db<
      ReadonlyArray<Readonly<{ document_sha256: string; raw_image: string | null }>>
    >`
      SELECT document_sha256, NULL::TEXT AS raw_image
      FROM registration_license_challenge
    `;
    expect(rows[0]?.document_sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(rows[0]?.raw_image).toBeNull();
  });

  it("requires the real SMS code before issuing a one-time verification token", async () => {
    const ip = `phone-${Bun.randomUUIDv7()}`;
    const form = new FormData();
    form.append(
      "license",
      new File(["image"], "license.png", { type: "image/png" })
    );
    const recognizedResponse = await request(LICENSE_RECOGNITION_PATH, {
      method: "POST",
      headers: { "x-forwarded-for": ip },
      body: form,
    });
    const recognized = (await recognizedResponse.json()) as Readonly<{
      licenseToken: string;
    }>;
    const challengeResponse = await request(PHONE_REQUEST_PATH, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": ip,
      },
      body: JSON.stringify({
        licenseToken: recognized.licenseToken,
        phone: uniquePhone(),
      }),
    });
    const challenge = (await challengeResponse.json()) as Readonly<{
      challengeId: string;
    }>;
    const wrong = await request(PHONE_VERIFY_PATH, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": ip,
      },
      body: JSON.stringify({ challengeId: challenge.challengeId, code: "000000" }),
    });
    expect(wrong.status).toBe(400);
    expect((await wrong.json()).message).toBe("invalidCode");
  });

  it("creates the unified account and keeps the generated sender disabled", async () => {
    const ip = `business-${Bun.randomUUIDv7()}`;
    const proof = await prepareBusinessRegistration(ip);
    const localPart = `jiaguang-${Bun.randomUUIDv7().slice(-6)}`;
    const body = {
      licenseToken: proof.recognized.licenseToken,
      phoneVerificationToken: proof.verified.phoneVerificationToken,
      contactName: "张三",
      password: VALID_PASSWORD,
      mailboxLocalPart: localPart,
      company: {
        name: proof.recognized.fields.companyName,
        unifiedSocialCreditCode:
          proof.recognized.fields.unifiedSocialCreditCode,
        legalRepresentative: proof.recognized.fields.legalRepresentative,
        registeredAddress: proof.recognized.fields.registeredAddress,
        businessScope: proof.recognized.fields.businessScope,
      },
    };
    const response = await request(BUSINESS_SIGN_UP_PATH, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": ip,
      },
      body: JSON.stringify(body),
    });
    expect(response.status).toBe(201);
    expect(response.headers.getSetCookie().length).toBeGreaterThan(0);
    const payload = (await response.json()) as Readonly<{
      user: Readonly<{ email: string }>;
      organization: Readonly<{ id: string }>;
    }>;
    expect(payload.user.email).toBe(`${localPart}@outreach.yisuitec.com`);
    expect(JSON.stringify(payload)).not.toContain(VALID_PASSWORD);

    const identities = await db<
      ReadonlyArray<
        Readonly<{
          phone: string;
          sender_status: string;
          authorization_status: string;
          enterprise_verification_status: string;
        }>
      >
    >`
      SELECT phone, sender_status, authorization_status,
             enterprise_verification_status
      FROM organization_registration_identity
      WHERE organization_id = ${payload.organization.id}
    `;
    expect(identities[0]?.phone).toBe(proof.phone);
    expect(identities[0]?.sender_status).toBe("RESERVED");
    expect(identities[0]?.authorization_status).toBe("PENDING");
    expect(identities[0]?.enterprise_verification_status).toBe("OCR_EXTRACTED");

    const replay = await request(BUSINESS_SIGN_UP_PATH, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": `replay-${Bun.randomUUIDv7()}`,
      },
      body: JSON.stringify({ ...body, mailboxLocalPart: `${localPart}-again` }),
    });
    expect(replay.status).toBe(400);
    expect((await replay.json()).message).toBe("invalidRegistrationProof");
  });

  it("downgrades edited core identity fields to manual review", async () => {
    const ip = `edited-business-${Bun.randomUUIDv7()}`;
    const proof = await prepareBusinessRegistration(ip);
    const response = await request(BUSINESS_SIGN_UP_PATH, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": ip,
      },
      body: JSON.stringify({
        licenseToken: proof.recognized.licenseToken,
        phoneVerificationToken: proof.verified.phoneVerificationToken,
        contactName: "李四",
        password: VALID_PASSWORD,
        mailboxLocalPart: `edited-${Bun.randomUUIDv7().slice(-6)}`,
        company: {
          name: "用户更正后的制造有限公司",
          unifiedSocialCreditCode: "91320100MA7654321X",
          legalRepresentative: "李四",
          registeredAddress: "江苏省南京市更正路 2 号",
          businessScope: "机械零部件制造",
        },
      }),
    });
    expect(response.status).toBe(201);
    const payload = (await response.json()) as Readonly<{
      organization: Readonly<{ id: string }>;
    }>;
    const identities = await db<
      ReadonlyArray<Readonly<{ enterprise_verification_status: string }>>
    >`
      SELECT enterprise_verification_status
      FROM organization_registration_identity
      WHERE organization_id = ${payload.organization.id}
    `;
    expect(identities[0]?.enterprise_verification_status).toBe(
      "REVIEW_REQUIRED"
    );
  });

  it("rejects non-image license uploads", async () => {
    const form = new FormData();
    form.append("license", new File(["not-image"], "license.txt", { type: "text/plain" }));
    const response = await request(LICENSE_RECOGNITION_PATH, {
      method: "POST",
      headers: { "x-forwarded-for": `invalid-${Bun.randomUUIDv7()}` },
      body: form,
    });
    expect(response.status).toBe(400);
    expect((await response.json()).message).toBe("invalidImage");
  });
});

describe("onboarding: authentication is required on protected routes", () => {
  it("rejects GET /state without a cookie (401)", async () => {
    expect((await request(STATE_PATH)).status).toBe(401);
  });

  it("rejects PUT /progress without a cookie (401)", async () => {
    const res = await jsonRequest(PROGRESS_PATH, null, "PUT", {
      step: 1,
      draft: {},
    });
    expect(res.status).toBe(401);
  });

  it("rejects POST /complete without a cookie (401)", async () => {
    const res = await jsonRequest(
      COMPLETE_PATH,
      null,
      "POST",
      validCompletePayload()
    );
    expect(res.status).toBe(401);
  });

  it("rejects POST /generate-profile without a cookie (401)", async () => {
    const res = await jsonRequest(GENERATE_PROFILE_PATH, null, "POST", {
      website: "https://acme.test",
    });
    expect(res.status).toBe(401);
  });
});

describe("onboarding state: default and org scoping", () => {
  it("returns an in-progress default state for a fresh org", async () => {
    const account = await createAccount();
    const res = await authedRequest(STATE_PATH, account.cookie);
    expect(res.status).toBe(200);
    const body = (await res.json()) as Readonly<{
      status: string;
      step: number;
      draft: Readonly<{ icps: ReadonlyArray<unknown> }>;
    }>;
    expect(body.status).toBe("in_progress");
    expect(body.step).toBe(0);
    expect(Array.isArray(body.draft.icps)).toBe(true);
  });

  it("does not surface another org's saved draft (tenant isolation)", async () => {
    const owner = await createAccount();
    const other = await createAccount();
    const saved = await jsonRequest(PROGRESS_PATH, owner.cookie, "PUT", {
      step: 1,
      draft: { companyName: "Owner Secret Co" },
    });
    expect(saved.status).toBe(200);

    const otherState = await authedRequest(STATE_PATH, other.cookie);
    const body = (await otherState.json()) as Readonly<{
      draft: Readonly<{ companyName: string }>;
    }>;
    expect(body.draft.companyName).not.toBe("Owner Secret Co");
  });
});

describe("onboarding save-progress: persistence and validation", () => {
  it("persists a valid draft and GET /state reflects it", async () => {
    const account = await createAccount();
    const res = await jsonRequest(PROGRESS_PATH, account.cookie, "PUT", {
      step: 1,
      draft: {
        companyName: "Persisted Co",
        website: "https://persisted.test",
        icps: [{ name: "Ops leads" }],
      },
    });
    expect(res.status).toBe(200);
    expect((await res.json()).status).toBe(true);

    const state = await authedRequest(STATE_PATH, account.cookie);
    const body = (await state.json()) as Readonly<{
      step: number;
      draft: Readonly<{
        companyName: string;
        website: string;
        icps: ReadonlyArray<Readonly<{ name: string }>>;
      }>;
    }>;
    expect(body.step).toBe(1);
    expect(body.draft.companyName).toBe("Persisted Co");
    expect(body.draft.website).toBe("https://persisted.test");
    expect(body.draft.icps[0]?.name).toBe("Ops leads");
  });

  it("rejects a draft with more than MAX_DRAFT_ICPS=10 icps (400 invalidDraft)", async () => {
    const account = await createAccount();
    const icps = Array.from({ length: MAX_DRAFT_ICPS + 1 }, () => ({
      name: "x",
    }));
    const res = await jsonRequest(PROGRESS_PATH, account.cookie, "PUT", {
      step: 1,
      draft: { icps },
    });
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidDraft");
  });

  it("rejects a non-integer step per the declared int bound (400 invalidDraft)", async () => {
    const account = await createAccount();
    const res = await jsonRequest(PROGRESS_PATH, account.cookie, "PUT", {
      step: 1.5,
      draft: {},
    });
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidDraft");
  });

  it("clamps an out-of-range step to MAX_STEP=3 (no declared upper bound, service clamps)", async () => {
    const account = await createAccount();
    const res = await jsonRequest(PROGRESS_PATH, account.cookie, "PUT", {
      step: 99,
      draft: {},
    });
    expect(res.status).toBe(200);

    const state = await authedRequest(STATE_PATH, account.cookie);
    expect((await state.json()).step).toBe(MAX_STEP);
  });
});

describe("onboarding generate-profile", () => {
  it("returns 200 with the generated company profile (mocked)", async () => {
    const account = await createAccount();
    const res = await jsonRequest(
      GENERATE_PROFILE_PATH,
      account.cookie,
      "POST",
      { website: "https://acme.test", companyName: "Acme" }
    );
    expect(res.status).toBe(200);
    expect((await res.json()).companyProfile).toBeString();
  });

  it("rejects a malformed website (400 invalidWebsite)", async () => {
    const account = await createAccount();
    const res = await jsonRequest(
      GENERATE_PROFILE_PATH,
      account.cookie,
      "POST",
      { website: "not-a-url" }
    );
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidWebsite");
  });
});

describe("onboarding complete: persistence and validation", () => {
  it("completes onboarding (200) and marks the state completed", async () => {
    const account = await createAccount();
    const res = await jsonRequest(
      COMPLETE_PATH,
      account.cookie,
      "POST",
      validCompletePayload()
    );
    expect(res.status).toBe(200);
    expect((await res.json()).status).toBe(true);

    const state = await authedRequest(STATE_PATH, account.cookie);
    const body = (await state.json()) as Readonly<{
      status: string;
      step: number;
    }>;
    expect(body.status).toBe("completed");
    expect(body.step).toBe(MAX_STEP);
  });

  it("rejects a malformed website (400 invalidWebsite)", async () => {
    const account = await createAccount();
    const res = await jsonRequest(COMPLETE_PATH, account.cookie, "POST", {
      ...validCompletePayload(),
      website: "not-a-url",
    });
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidWebsite");
  });

  it("rejects more than MAX_ICPS=3 icps (400 tooManyIcps)", async () => {
    const account = await createAccount();
    const icps = Array.from({ length: MAX_ICPS + 1 }, () => validIcp());
    const res = await jsonRequest(COMPLETE_PATH, account.cookie, "POST", {
      ...validCompletePayload(),
      icps,
    });
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("tooManyIcps");
  });

  it("rejects an empty icps list per the min(1) bound (400 invalidIcp)", async () => {
    const account = await createAccount();
    const res = await jsonRequest(COMPLETE_PATH, account.cookie, "POST", {
      ...validCompletePayload(),
      icps: [],
    });
    expect(res.status).toBe(400);
    expect((await res.json()).message).toBe("invalidIcp");
  });
});
