const files = new Set(["/", "/setup.css", "/setup.js", "/setup-eye.js", "/brand/tokens.css", "/favicon.ico"]);
const reads = new Set(["/setup/app", "/setup/status"]);
const changes = new Set(["/setup/open", "/setup/preview", "/setup/apply"]);
const LARGEST = 8192;
const plain = (text, status) => new Response(text, {status, headers: {"Cache-Control": "no-store"}});

export default {
  async fetch(request, env) {
    const {host, pathname: path} = new URL(request.url);
    const get = request.method === "GET" || request.method === "HEAD";
    const post = request.method === "POST";
    if (!(get && (files.has(path) || reads.has(path)) || post && changes.has(path))) return plain("Not found", 404);
    if (post && Number(request.headers.get("Content-Length") || 0) > LARGEST) return plain("Too large", 413);
    const headers = new Headers({"X-Actualic-Edge-Key": env.SETUP_EDGE_KEY || ""});
    for (const name of ["Authorization", "Content-Type"]) {
      const value = request.headers.get(name);
      if (value) headers.set(name, value);
    }
    try {
      return await env.DASHBOARD.fetch(new Request(`http://${host}${path}`, {
        method: request.method, headers, body: post ? await request.arrayBuffer() : null, redirect: "manual",
      }));
    } catch {
      return plain("I can't reach the bot. Try again in a moment.", 503);
    }
  },
};
