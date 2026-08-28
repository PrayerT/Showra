import { z } from "zod";

const AUTH_SECRET_MIN_LENGTH = 32;
const ENCRYPTION_KEY_MIN_LENGTH = 44;
const PLACEHOLDER_SECRET = /change-me/i;
const notPlaceholder = (value: string): boolean =>
  !PLACEHOLDER_SECRET.test(value);
const optionalNonEmpty = z.preprocess(
  (value) => (typeof value === "string" && value.trim() === "" ? undefined : value),
  z.string().min(1).optional()
);

const envSchema = z.object({
  NODE_ENV: z
    .enum(["development", "production", "test"])
    .default("development"),
  PORT: z.coerce.number().default(3000),
  DATABASE_URL: z.url(),
  APP_URL: z.url().default("http://localhost:5173"),
  AUTH_SECRET: z
    .string()
    .min(AUTH_SECRET_MIN_LENGTH)
    .refine(notPlaceholder, {
      message: "AUTH_SECRET must not be a placeholder value",
    }),
  AUTH_BASE_URL: z.url().default("http://localhost:3000"),
  ENCRYPTION_KEY: z
    .string()
    .min(ENCRYPTION_KEY_MIN_LENGTH)
    .refine(notPlaceholder, {
      message: "ENCRYPTION_KEY must not be a placeholder value",
    }),

  LLM_PROVIDER: z.enum(["cli", "api"]).default("cli"),
  CLAUDE_CLI_BIN: z.string().min(1).default("claude"),
  CLAUDE_CLI_TIMEOUT_MS: z.coerce.number().int().positive().default(600_000),
  ANTHROPIC_API_KEY: z.string().optional(),
  ANTHROPIC_BASE_URL: z.string().optional(),
  DASHSCOPE_API_KEY: z.string().optional(),
  BUSINESS_LICENSE_OCR_MODEL: z.string().min(1).default("qwen3-vl-flash"),
  OUTREACH_EMAIL_DOMAIN: z
    .string()
    .trim()
    .toLowerCase()
    .regex(/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/)
    .default("outreach.yisuitec.com"),
  ALLOW_LEGACY_EMAIL_SIGNUP: z.enum(["true", "false"]).default("false"),
  ALIBABA_CLOUD_ACCESS_KEY_ID: optionalNonEmpty,
  ALIBABA_CLOUD_ACCESS_KEY_SECRET: optionalNonEmpty,
  ALIYUN_SMS_SIGN_NAME: optionalNonEmpty,
  ALIYUN_SMS_TEMPLATE_CODE: optionalNonEmpty,
  SHOWRA_CATALOG_API_BASE_URL: z
    .string()
    .min(1)
    .default("http://localhost:8000/api/v1"),
  SHOWRA_CATALOG_SERVICE_SIGNING_KEY: z.string().optional(),
  SHOWRA_CATALOG_ORGANIZATION_ID: z.string().optional(),
  SHOWRA_PUBLIC_ORIGIN: z.string().min(1).default("https://showra.yisuitec.com"),
  SHOWRA_CATALOG_PRODUCT_SNAPSHOT_IDS: z.string().optional(),
  EXTRA_TRUSTED_ORIGINS: z.string().default(""),
  COOKIE_DOMAIN: z.string().default(""),
  SHOWRA_IDENTITY_SERVICE_SIGNING_KEY: z.string().min(32).optional(),

  REDIS_URL: z.string().min(1).default("redis://localhost:6379"),
  TRUSTED_PROXY_COUNT: z.coerce.number().int().min(0).default(0),
  HUNTER_API_KEY: z.string().optional(),
  GONGSHANG_APPCODE: z.string().optional(),

  RUN_WORKERS: z.enum(["true", "false"]).default("true"),

  BILLING_ENABLED: z.enum(["true", "false"]).default("false"),
  STRIPE_SECRET_KEY: z.string().optional(),
  STRIPE_WEBHOOK_SECRET: z.string().optional(),
  STRIPE_SOLO_PRICE_ID: z.string().optional(),

  POSTHOG_API_KEY: z.string().optional(),
  POSTHOG_HOST: z.url().default("https://eu.i.posthog.com"),

  REQUIRE_EMAIL_VERIFICATION: z.enum(["true", "false"]).default("false"),
  DISABLE_SIGNUP: z.enum(["true", "false"]).default("false"),
  MAIL_FROM_EMAIL: z
    .string()
    .min(1)
    .default("Tanchi <no-reply@tanchi.io>"),
  RESEND_API_KEY: z.string().optional(),
  RESEND_FROM_EMAIL: z.string().min(1).optional(),
  MAIL_SMTP_HOST: z.string().optional(),
  MAIL_SMTP_PORT: z.coerce.number().int().positive().default(587),
  MAIL_SMTP_USER: z.string().optional(),
  MAIL_SMTP_PASS: z.string().optional(),
  MAIL_SMTP_SECURE: z.enum(["true", "false"]).default("false"),
});

export type Env = z.infer<typeof envSchema>;

export const ENV_KEYS: ReadonlyArray<string> = Object.keys(envSchema.shape);

export const env: Env = envSchema.parse(process.env);

export const extraTrustedOrigins: ReadonlyArray<string> =
  env.EXTRA_TRUSTED_ORIGINS.split(",")
    .map((origin) => origin.trim())
    .filter((origin) => origin !== "");

export const isDevelopment = env.NODE_ENV === "development";
export const isBillingEnabled = env.BILLING_ENABLED === "true";
export const isMailerConfigured =
  env.MAIL_SMTP_HOST !== undefined || env.RESEND_API_KEY !== undefined;
export const isEmailVerificationRequired =
  env.REQUIRE_EMAIL_VERIFICATION === "true";
export const isSmsConfigured = [
  env.ALIBABA_CLOUD_ACCESS_KEY_ID,
  env.ALIBABA_CLOUD_ACCESS_KEY_SECRET,
  env.ALIYUN_SMS_SIGN_NAME,
  env.ALIYUN_SMS_TEMPLATE_CODE,
].every((value) => value !== undefined);

const hasPartialSmsConfiguration = [
  env.ALIBABA_CLOUD_ACCESS_KEY_ID,
  env.ALIBABA_CLOUD_ACCESS_KEY_SECRET,
  env.ALIYUN_SMS_SIGN_NAME,
  env.ALIYUN_SMS_TEMPLATE_CODE,
].some((value) => value !== undefined);

if (hasPartialSmsConfiguration && !isSmsConfigured) {
  throw new Error(
    "SMS verification needs ALIBABA_CLOUD_ACCESS_KEY_ID, ALIBABA_CLOUD_ACCESS_KEY_SECRET, ALIYUN_SMS_SIGN_NAME and ALIYUN_SMS_TEMPLATE_CODE"
  );
}

if (isEmailVerificationRequired && !isMailerConfigured) {
  throw new Error(
    "REQUIRE_EMAIL_VERIFICATION=true needs a mailer to send the verification link: set MAIL_SMTP_HOST or RESEND_API_KEY, or set REQUIRE_EMAIL_VERIFICATION=false"
  );
}

const MISSING_STRIPE_VARS = [
  ["STRIPE_SECRET_KEY", env.STRIPE_SECRET_KEY],
  ["STRIPE_WEBHOOK_SECRET", env.STRIPE_WEBHOOK_SECRET],
  ["STRIPE_SOLO_PRICE_ID", env.STRIPE_SOLO_PRICE_ID],
] as const;

if (isBillingEnabled) {
  const missing = MISSING_STRIPE_VARS.filter(
    ([, value]) => value === undefined || value === ""
  ).map(([name]) => name);
  if (missing.length > 0) {
    throw new Error(
      `BILLING_ENABLED=true requires ${missing.join(", ")} to be set`
    );
  }
}
