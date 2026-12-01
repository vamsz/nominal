import { UserManager, WebStorageStateStore } from "oidc-client-ts";

export const oidc = new UserManager({
  authority: import.meta.env.VITE_OIDC_AUTHORITY ?? `${window.location.origin}/realms/redline`, // Keycloak, same origin via nginx
  client_id: "redline-web",
  redirect_uri: window.location.origin + "/",
  post_logout_redirect_uri: window.location.origin + "/",
  response_type: "code",
  scope: "openid profile email",
  userStore: new WebStorageStateStore({ store: window.sessionStorage }),
  automaticSilentRenew: true,
});

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const user = await oidc.getUser();
  const res = await fetch("/api" + path, {
    ...init,
    headers: { ...(init.body instanceof FormData ? {} : { "content-type": "application/json" }), // multipart sets its own
      authorization: `Bearer ${user?.access_token}`, ...init.headers },
  });
  if (res.status === 401) {
    await oidc.signinRedirect();
  }
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail ?? res.statusText);
  return res.status === 204 ? (undefined as T) : res.json();
}
