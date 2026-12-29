// Permanent HTTPS reverse proxy for the Hana Drops Telegram Mini App.
// Forwards requests to the live cloudflared quick-tunnel URL stored in HANA_KV.

const UPSTREAM_KEY = "upstream_url";
const TUNNEL_RE = /^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/;

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/proxy-health") {
      const upstream = await env.HANA_KV.get(UPSTREAM_KEY);
      return Response.json({ ok: true, has_upstream: Boolean(upstream) });
    }

    if (url.pathname === "/__tunnel/register" && request.method === "POST") {
      const auth = request.headers.get("Authorization") || "";
      const expected = env.TUNNEL_REG_SECRET ? `Bearer ${env.TUNNEL_REG_SECRET}` : "";
      if (!expected || !timingSafeEqual(auth, expected)) {
        return new Response("Forbidden", { status: 403 });
      }
      let body;
      try {
        body = await request.json();
      } catch {
        return new Response("Invalid JSON", { status: 400 });
      }
      const nextUrl = String(body.upstream_url || "").trim().replace(/\/+$/, "");
      if (!TUNNEL_RE.test(nextUrl)) {
        return new Response("Invalid tunnel URL", { status: 400 });
      }
      await env.HANA_KV.put(UPSTREAM_KEY, nextUrl);
      return Response.json({ ok: true, registered: true });
    }

    const upstreamBase = await env.HANA_KV.get(UPSTREAM_KEY);
    if (!upstreamBase || !TUNNEL_RE.test(upstreamBase)) {
      return new Response(
        JSON.stringify({ status: "starting", message: "Hana Drops backend is reconnecting." }),
        { status: 503, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
      );
    }

    const target = `${upstreamBase}${url.pathname}${url.search}`;
    const fwdHeaders = new Headers(request.headers);
    fwdHeaders.delete("host");
    fwdHeaders.delete("cf-connecting-ip");
    fwdHeaders.set("X-Forwarded-Proto", "https");

    const init = {
      method: request.method,
      headers: fwdHeaders,
      redirect: "manual",
    };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = request.body;
    }

    try {
      const resp = await fetch(target, init);
      const outHeaders = new Headers(resp.headers);
      if (url.pathname.startsWith("/api/")) {
        outHeaders.set("Cache-Control", "no-store");
      }
      return new Response(resp.body, { status: resp.status, headers: outHeaders });
    } catch {
      return new Response(
        JSON.stringify({ status: "unavailable", message: "Hana Drops tunnel is temporarily unreachable." }),
        { status: 502, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } }
      );
    }
  },
};
