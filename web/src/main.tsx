import "@fontsource-variable/geist";
import "@fontsource-variable/geist-mono";
import "./styles.css";
import { applyTheme } from "./lib";

applyTheme(); // before first paint: no light flash for dark users

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { api, oidc } from "./auth";

async function boot() {
  // Back from Keycloak with ?code=... → finish PKCE, record login in our audit log, clean URL.
  if (new URLSearchParams(location.search).has("code")) {
    await oidc.signinRedirectCallback();
    await api("/me/login", { method: "POST" });
    history.replaceState(null, "", "/");
  }
  const user = await oidc.getUser();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } });
  createRoot(document.getElementById("root")!).render(
    <QueryClientProvider client={qc}>
      <App signedIn={!!user && !user.expired} />
    </QueryClientProvider>,
  );
}

boot();
