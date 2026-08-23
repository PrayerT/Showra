import { createHash, createHmac } from "node:crypto";
import { deflateSync } from "node:zlib";

const CATALOG_SERVICE_TOKEN_SALT = "showra.catalog.portfolio.service.v1";
const CATALOG_SERVICE_AUDIENCE = "showra-catalog";
const CATALOG_SERVICE_ISSUER = "showra-growth";

const BASE62_ALPHABET =
  "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";

export type CatalogServiceScopes = "catalog.portfolio.read" | "catalog.growth-pages.write";

function base62Encode(value: number): string {
  if (value === 0) return "0";
  const sign = value < 0 ? "-" : "";
  let absolute = Math.abs(Math.trunc(value));
  let encoded = "";
  while (absolute > 0) {
    const remainder = absolute % 62;
    encoded = BASE62_ALPHABET[remainder] + encoded;
    absolute = Math.floor(absolute / 62);
  }
  return sign + encoded;
}

function base64Url(data: Uint8Array): string {
  return Buffer.from(data).toString("base64url");
}

export function issueCatalogServiceToken(input: Readonly<{
  signingKey: string;
  organizationId: string;
  scopes: ReadonlyArray<CatalogServiceScopes>;
  ttlSeconds?: number;
}>): string {
  const issuedAt = Math.floor(Date.now() / 1000);
  const ttlSeconds = input.ttlSeconds ?? 300;
  const payload: Record<string, unknown> = {
    version: "1.0",
    token_type: "catalog_service",
    iss: CATALOG_SERVICE_ISSUER,
    aud: CATALOG_SERVICE_AUDIENCE,
    sub: CATALOG_SERVICE_ISSUER,
    catalog_organization_id: input.organizationId,
    scopes: [...input.scopes].sort(),
    iat: issuedAt,
    exp: issuedAt + ttlSeconds,
    jti: Bun.randomUUIDv7(),
  };

  const json = JSON.stringify(payload);
  const jsonBytes = Buffer.from(json, "utf8");
  const compressed = deflateSync(jsonBytes);

  let data: Buffer = jsonBytes;
  let prefix = "";
  if (compressed.length < jsonBytes.length - 1) {
    data = compressed;
    prefix = ".";
  }

  const base64d = prefix + base64Url(data);
  const timestamp = base62Encode(issuedAt);
  const value = `${base64d}:${timestamp}`;

  const derivedKey = createHash("sha256")
    .update(Buffer.from(CATALOG_SERVICE_TOKEN_SALT + "signer" + input.signingKey, "utf8"))
    .digest();
  const signature = base64Url(createHmac("sha256", derivedKey).update(value, "utf8").digest());

  return `${value}:${signature}`;
}
