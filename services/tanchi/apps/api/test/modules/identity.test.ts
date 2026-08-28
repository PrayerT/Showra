import { createHash, createHmac } from "node:crypto";
import { beforeEach, describe, expect, it } from "bun:test";
import { createAccount, request } from "../helpers/client.ts";
import { truncateAll } from "../helpers/db.ts";

const PATH = "/api/v1/internal/identity/verify";
const PASSWORD = "TestPassword12345";

function signedHeaders(body: string): HeadersInit {
  const timestamp = String(Math.floor(Date.now() / 1000));
  const nonce = Bun.randomUUIDv7();
  const bodyHash = createHash("sha256").update(body, "utf8").digest("hex");
  const key = process.env.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY;
  if (key === undefined) throw new Error("test identity signing key is missing");
  const signature = createHmac("sha256", key)
    .update(`${timestamp}.${nonce}.${bodyHash}`, "utf8")
    .digest("hex");
  return {
    "content-type": "application/json",
    "x-showra-identity-timestamp": timestamp,
    "x-showra-identity-nonce": nonce,
    "x-showra-identity-signature": `sha256=${signature}`,
  };
}

beforeEach(truncateAll);

describe("internal unified identity verification", () => {
  it("returns the stable user and organization projection for valid credentials", async () => {
    const account = await createAccount();
    const body = JSON.stringify({ email: account.email, password: PASSWORD });
    const response = await request(PATH, {
      method: "POST",
      headers: signedHeaders(body),
      body,
    });

    expect(response.status).toBe(200);
    const payload = (await response.json()) as Readonly<{
      provider: string;
      subject: string;
      email: string;
      organizations: ReadonlyArray<
        Readonly<{ id: string; name: string; slug: string; role: string }>
      >;
    }>;
    expect(payload.provider).toBe("tanchi");
    expect(payload.subject).toBe(account.userId);
    expect(payload.email).toBe(account.email);
    expect(payload.organizations).toContainEqual({
      id: account.organizationId,
      name: expect.any(String),
      slug: expect.any(String),
      role: "owner",
    });
  });

  it("fails closed for a missing signature or invalid credentials", async () => {
    const account = await createAccount();
    const body = JSON.stringify({ email: account.email, password: "WrongPassword12345" });

    expect(
      (
        await request(PATH, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body,
        })
      ).status
    ).toBe(401);
    expect(
      (
        await request(PATH, {
          method: "POST",
          headers: signedHeaders(body),
          body,
        })
      ).status
    ).toBe(401);
  });
});
