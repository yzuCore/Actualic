const assets = new Set(["/verify.css", "/brand/tokens.css", "/brand/assets/actualic-mark-256.png", "/favicon.ico"]);
const page = /^\/v\/[A-Za-z0-9_-]{20,64}$/;
const song = /^\/song\/[A-Za-z0-9_-]{43}$/;
const anySender = {
  "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST",
  "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "86400", "Cache-Control": "no-store",
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const get = request.method === "GET" || request.method === "HEAD";
    const post = request.method === "POST";
    const path = url.pathname;
    if (song.test(path) && request.method === "OPTIONS") return new Response(null, {status: 204, headers: anySender});
    if (song.test(path) && post) return passSong(request, env, url);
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

async function passSong(request, env, url) {
  let status = 503;
  if (Number(request.headers.get("Content-Length") || 0) > 65536) {
    status = 413;
  } else {
    try {
      const answer = await env.DASHBOARD.fetch(new Request(`http://${url.host}${url.pathname}`, {
        method: "POST", body: request.body, redirect: "manual",
        headers: {"X-Actualic-Edge-Key": env.VERIFY_EDGE_KEY, "Content-Type": "application/json"},
      }));
      status = answer.status;
    } catch {
    }
  }
  return new Response(null, {status, headers: anySender});
}
