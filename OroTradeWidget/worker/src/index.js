const URL_KEY = "active-quick-tunnel";
const encoder = new TextEncoder();

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

async function matchesBearer(request, expectedToken) {
  const authorization = request.headers.get("Authorization") || "";
  if (!expectedToken || !authorization.startsWith("Bearer ")) return false;

  const supplied = authorization.slice(7);
  const [left, right] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(supplied)),
    crypto.subtle.digest("SHA-256", encoder.encode(expectedToken)),
  ]);
  const a = new Uint8Array(left);
  const b = new Uint8Array(right);
  let difference = 0;
  for (let index = 0; index < a.length; index += 1) {
    difference |= a[index] ^ b[index];
  }
  return difference === 0;
}

function normalizeQuickTunnel(value) {
  try {
    const url = new URL(value);
    if (
      url.protocol !== "https:"
      || !url.hostname.toLowerCase().endsWith(".trycloudflare.com")
      || url.username
      || url.password
      || url.pathname !== "/"
      || url.search
      || url.hash
    ) {
      return null;
    }
    return url.origin;
  } catch {
    return null;
  }
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);

    if (pathname === "/api/register" && request.method === "POST") {
      if (!await matchesBearer(request, env.BRIDGE_PUBLISH_TOKEN)) {
        return jsonResponse({ ok: false, error: "No autorizado" }, 401);
      }
      if (!env.BRIDGE_STATE) {
        return jsonResponse({ ok: false, error: "Falta enlazar BRIDGE_STATE" }, 503);
      }

      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ ok: false, error: "JSON inválido" }, 400);
      }
      const tunnelUrl = normalizeQuickTunnel(body?.url);
      if (!tunnelUrl) {
        return jsonResponse({ ok: false, error: "URL temporal de Cloudflare inválida" }, 400);
      }

      await env.BRIDGE_STATE.put(URL_KEY, tunnelUrl, { expirationTtl: 86400 });
      return jsonResponse({ ok: true });
    }

    if (pathname === "/api/live-url" && request.method === "GET") {
      if (!await matchesBearer(request, env.MOBILE_API_TOKEN)) {
        return jsonResponse({ ok: false, error: "No autorizado" }, 401);
      }
      if (!env.BRIDGE_STATE) {
        return jsonResponse({ ok: false, error: "Falta enlazar BRIDGE_STATE" }, 503);
      }

      const tunnelUrl = normalizeQuickTunnel(
        await env.BRIDGE_STATE.get(URL_KEY) || "",
      );
      if (!tunnelUrl) {
        return jsonResponse({ ok: false, error: "El PC aún no ha publicado un enlace activo" }, 503);
      }

      return jsonResponse({
        url: `${tunnelUrl.replace(/^https:/, "wss:")}/api/live`,
      });
    }

    if (
      (pathname === "/api/status" || pathname === "/api/history")
      && request.method === "GET"
    ) {
      if (!await matchesBearer(request, env.MOBILE_API_TOKEN)) {
        return jsonResponse({ ok: false, error: "No autorizado" }, 401);
      }
      if (!env.BRIDGE_STATE) {
        return jsonResponse({ ok: false, error: "Falta enlazar BRIDGE_STATE" }, 503);
      }
      const tunnelUrl = normalizeQuickTunnel(
        await env.BRIDGE_STATE.get(URL_KEY) || "",
      );
      if (!tunnelUrl) {
        return jsonResponse({ ok: false, error: "El PC aún no ha publicado un enlace activo" }, 503);
      }

      let upstream;
      try {
        upstream = await fetch(`${tunnelUrl}${pathname}${new URL(request.url).search}`, {
          headers: {
            "Authorization": request.headers.get("Authorization"),
            "Accept": "application/json",
            "Cache-Control": "no-cache",
          },
          redirect: "manual",
        });
      } catch {
        return jsonResponse({ ok: false, error: "El túnel del PC no responde" }, 502);
      }

      const headers = new Headers({
        "Content-Type": upstream.headers.get("Content-Type") || "application/json; charset=utf-8",
        "Cache-Control": "no-store",
      });
      return new Response(upstream.body, { status: upstream.status, headers });
    }

    return jsonResponse({ ok: false, error: "Ruta no encontrada" }, 404);
  },
};
