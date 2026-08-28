import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import { Hono } from "hono";
import { APIError } from "better-auth/api";
import { z } from "zod";
import { auth } from "@shared/auth";
import { db } from "../../db.ts";
import { env, isEmailVerificationRequired } from "../../env.ts";

const SIGNATURE_MAX_AGE_SECONDS = 60;
const VERIFY_PATH = "/api/v1/internal/identity/verify";

const verifyRequestSchema = z.object({
  email: z.email().max(254),
  password: z.string().min(1).max(128),
});

type OrganizationRow = Readonly<{
  id: string;
  name: string;
  slug: string;
  role: string;
}>;

function signatureMessage(timestamp: string, nonce: string, body: string): string {
  const bodyHash = createHash("sha256").update(body, "utf8").digest("hex");
  return `${timestamp}.${nonce}.${bodyHash}`;
}

function validServiceSignature(headers: Headers, body: string): boolean {
  const key = env.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY;
  if (key === undefined) return false;

  const timestamp = headers.get("x-showra-identity-timestamp") ?? "";
  const nonce = headers.get("x-showra-identity-nonce") ?? "";
  const supplied = (headers.get("x-showra-identity-signature") ?? "").replace(
    /^sha256=/,
    ""
  );
  const parsedTimestamp = Number(timestamp);
  const now = Math.floor(Date.now() / 1000);
  if (
    !Number.isInteger(parsedTimestamp) ||
    Math.abs(now - parsedTimestamp) > SIGNATURE_MAX_AGE_SECONDS ||
    !/^[0-9a-fA-F-]{20,80}$/.test(nonce) ||
    !/^[0-9a-f]{64}$/.test(supplied)
  ) {
    return false;
  }

  const expected = createHmac("sha256", key)
    .update(signatureMessage(timestamp, nonce, body), "utf8")
    .digest();
  const actual = Buffer.from(supplied, "hex");
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

async function temporarySession(email: string, password: string) {
  const result = await auth.api.signInEmail({
    body: { email, password },
    returnHeaders: true,
  });
  const cookie = result.headers
    .getSetCookie()
    .map((entry) => entry.split(";", 1)[0])
    .filter((entry): entry is string => entry !== undefined)
    .join("; ");
  if (cookie === "") return null;
  const headers = new Headers({ cookie });
  const session = await auth.api.getSession({ headers });
  return { headers, session };
}

export const identityRouter = new Hono().post("/verify", async (context) => {
  const rawBody = await context.req.text();
  if (!validServiceSignature(context.req.raw.headers, rawBody)) {
    return context.json({ message: "identityServiceUnauthorized" }, 401);
  }

  const parsed = verifyRequestSchema.safeParse(
    (() => {
      try {
        return JSON.parse(rawBody) as unknown;
      } catch {
        return null;
      }
    })()
  );
  if (!parsed.success) {
    return context.json({ message: "invalidIdentityRequest" }, 400);
  }

  let temporary: Awaited<ReturnType<typeof temporarySession>> = null;
  try {
    temporary = await temporarySession(parsed.data.email, parsed.data.password);
    if (temporary?.session === null || temporary === null) {
      return context.json({ message: "invalidCredentials" }, 401);
    }
    const { user } = temporary.session;
    if (isEmailVerificationRequired && user.emailVerified !== true) {
      return context.json({ message: "emailNotVerified" }, 403);
    }
    const organizations = await db<ReadonlyArray<OrganizationRow>>`
      SELECT o.id, o.name, o.slug, m.role
      FROM member m
      JOIN organization o ON o.id = m.organization_id
      WHERE m.user_id = ${user.id}
      ORDER BY m.created_at ASC
    `;
    return context.json({
      provider: "tanchi",
      subject: user.id,
      email: user.email,
      name: user.name,
      firstName: user.firstName,
      lastName: user.lastName,
      emailVerified: user.emailVerified,
      organizations,
    });
  } catch (error) {
    if (error instanceof APIError) {
      return context.json({ message: "invalidCredentials" }, 401);
    }
    console.error(
      `[identity] verify failed: ${error instanceof Error ? error.message : String(error)}`
    );
    return context.json({ message: "identityServiceUnavailable" }, 503);
  } finally {
    if (temporary !== null) {
      try {
        await auth.api.signOut({ headers: temporary.headers });
      } catch (error) {
        console.error(
          `[identity] temporary session cleanup failed: ${
            error instanceof Error ? error.message : String(error)
          }`
        );
      }
    }
  }
});

export const identityVerifyPath = VERIFY_PATH;
