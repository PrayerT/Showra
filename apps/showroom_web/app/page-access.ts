"use client";

type StoredPageGrant = {
  access_token: string;
  expires_at: number;
};

const grantKey = (shareToken: string) => `showra_page_access:${shareToken}`;

export function loadPageGrant(shareToken: string) {
  try {
    const value = JSON.parse(
      sessionStorage.getItem(grantKey(shareToken)) || "null",
    ) as StoredPageGrant | null;
    if (!value?.access_token || value.expires_at <= Date.now()) {
      sessionStorage.removeItem(grantKey(shareToken));
      return null;
    }
    return value;
  } catch {
    sessionStorage.removeItem(grantKey(shareToken));
    return null;
  }
}

export function savePageGrant(shareToken: string, accessToken: string, expiresInSeconds: number) {
  const expiresAt = Date.now() + Math.max(1, expiresInSeconds) * 1000;
  sessionStorage.setItem(
    grantKey(shareToken),
    JSON.stringify({ access_token: accessToken, expires_at: expiresAt } satisfies StoredPageGrant),
  );
  return expiresAt;
}

export function clearPageGrant(shareToken: string) {
  sessionStorage.removeItem(grantKey(shareToken));
}
