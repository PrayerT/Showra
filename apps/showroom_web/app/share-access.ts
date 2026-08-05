import "server-only";
import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";
const key = createHash("sha256")
  .update(process.env.SHOWRA_COOKIE_SECRET || "showra-development-cookie-secret")
  .digest();
export function encryptPassword(value: string) {
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", key, iv);
  const encrypted = Buffer.concat([cipher.update(value, "utf8"), cipher.final()]);
  return Buffer.concat([iv, cipher.getAuthTag(), encrypted]).toString("base64url");
}
export function decryptPassword(value?: string) {
  if (!value) return undefined;
  try {
    const payload = Buffer.from(value, "base64url");
    const decipher = createDecipheriv("aes-256-gcm", key, payload.subarray(0, 12));
    decipher.setAuthTag(payload.subarray(12, 28));
    return Buffer.concat([decipher.update(payload.subarray(28)), decipher.final()]).toString(
      "utf8",
    );
  } catch {
    return undefined;
  }
}
