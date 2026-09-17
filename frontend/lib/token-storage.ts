export const ACCESS_TOKEN_KEY = "aicoding.access_token";
/** Fired on `window` whenever tokens are cleared in this tab — e.g. by the
 * API client after a failed refresh — so the auth state can follow. */
export const TOKENS_CLEARED_EVENT = "aicoding:tokens-cleared";
const REFRESH_TOKEN_KEY = "aicoding.refresh_token";

function isBrowser(): boolean {
  return typeof window !== "undefined";
}

export function getAccessToken(): string | null {
  return isBrowser() ? window.localStorage.getItem(ACCESS_TOKEN_KEY) : null;
}

export function getRefreshToken(): string | null {
  return isBrowser() ? window.localStorage.getItem(REFRESH_TOKEN_KEY) : null;
}

export function setTokens(accessToken: string, refreshToken: string): void {
  if (!isBrowser()) return;
  window.localStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
  window.localStorage.setItem(REFRESH_TOKEN_KEY, refreshToken);
}

export function clearTokens(): void {
  if (!isBrowser()) return;
  window.localStorage.removeItem(ACCESS_TOKEN_KEY);
  window.localStorage.removeItem(REFRESH_TOKEN_KEY);
  window.dispatchEvent(new Event(TOKENS_CLEARED_EVENT));
}
