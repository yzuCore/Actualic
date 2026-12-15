// verify.actualic.net → the bot's verification pages. Deliberately forwards no visitor IP
// (unlike the dashboard Worker) and logs nothing.
const assets = new Set(["/verify.css", "/brand/tokens.css", "/brand/assets/actualic-mark-256.png", "/favicon.ico"]);
const page = /^\/v\/[A-Za-z0-9_-]{20,64}$/;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const get = request.method === "GET" || request.method === "HEAD";
    const post = request.method === "POST";
    const path = url.pathname;
    const allowed = get && (assets.has(path) || page.test(path) || path === "/oauth") || post && page.test(path);
    if (!allowed) return new Response("Not found", {status: 404, headers: {"Cache-Control": "no-store"}});
    const headers = new Headers();
    headers.set("X-Actualic-Edge-Key", env.VERIFY_EDGE_KEY);
    for (const header of ["Cookie", "Content-Type", "Origin"]) {
      const value = request.headers.get(header);
      if (value) headers.set(header, value);
    }
    if (post && Number(request.headers.get("Content-Length") || 0) > 8192) {
      return new Response("Too large", {status: 413});
    }
    try {
      // The private connection to the bot is HTTP only; Cloudflare's tunnel encrypts it.
      return await env.DASHBOARD.fetch(new Request(`http://${url.host}${path}${url.search}`, {
        method: request.method, headers, body: post ? request.body : null, redirect: "manual",
      }));
    } catch {
      return new Response("Verification is unavailable. Try again shortly.", {
        status: 503, headers: {"Cache-Control": "no-store"},
      });
    }
  },
};
