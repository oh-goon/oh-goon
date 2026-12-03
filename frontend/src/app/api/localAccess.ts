import { bindLocalAccessToken, requestLocalSession } from "@/app/api/httpTransport";

const LOCAL_ACCESS_FRAGMENT = "access=";
const LOCAL_ACCESS_SESSION_KEY = "oh-goon.local-access";
export type LocalAccessResult =
  | { readonly status: "ready" }
  | { readonly status: "required" };

export async function ensureLocalAccess(): Promise<LocalAccessResult> {
  const launchToken = launchAccessToken();
  if (launchToken !== null) clearLaunchAccessToken();
  const token = launchToken ?? storedAccessToken();
  bindLocalAccessToken(null);
  if (!token || !(await requestLocalSession(token))) {
    storeAccessToken(null);
    return { status: "required" };
  }
  bindLocalAccessToken(token);
  storeAccessToken(token);
  return { status: "ready" };
}

function storedAccessToken(): string | null {
  try {
    return window.sessionStorage.getItem(LOCAL_ACCESS_SESSION_KEY);
  } catch {
    return null;
  }
}

function storeAccessToken(token: string | null): void {
  try {
    if (token === null) window.sessionStorage.removeItem(LOCAL_ACCESS_SESSION_KEY);
    else window.sessionStorage.setItem(LOCAL_ACCESS_SESSION_KEY, token);
  } catch {
    // The verified token still authorizes requests for the current page.
  }
}

function launchAccessToken(): string | null {
  const fragment = window.location.hash.slice(1);
  if (!fragment.startsWith(LOCAL_ACCESS_FRAGMENT)) return null;
  return fragment.slice(LOCAL_ACCESS_FRAGMENT.length);
}

function clearLaunchAccessToken(): void {
  window.history.replaceState(
    window.history.state,
    "",
    `${window.location.pathname}${window.location.search}`,
  );
}
