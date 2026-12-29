// Permanent HTTPS entrypoint for the Hana Drops Telegram Mini App.
// Preserves Telegram #tgWebAppData hash fragments across tunnel rotations using
// a zero-glare trampoline on GET / and 302 redirects for direct paths.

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
      return Response.json(
        { ok: true, has_upstream: Boolean(upstream && TUNNEL_RE.test(upstream)) },
        { headers: { "Cache-Control": "no-store" } }
      );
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

    // For GET /, serve a tiny Comfort Dark trampoline that explicitly forwards
    // query strings and Telegram's #tgWebAppData hash fragment into the live tunnel.
    if (url.pathname === "/" && request.method === "GET") {
      const html = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>Hana Drops</title>
  <style>body{margin:0;background:#0E1318;color:#93A6B8;font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:100vh}</style>
</head>
<body>
  <p>Opening Hana Drops…</p>
  <script>
    const base = ${JSON.stringify(upstreamBase)};
    window.location.replace(base + "/" + window.location.search + window.location.hash);
  </script>
</body>
</html>`;
      return new Response(html, {
        status: 200,
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "Cache-Control": "no-store",
          "Referrer-Policy": "no-referrer",
        },
      });
    }

    const target = `${upstreamBase}${url.pathname}${url.search}`;
    return new Response(null, {
      status: 302,
      headers: {
        Location: target,
        "Cache-Control": "no-store",
      },
    });
  },
};
