const names = ["24 hours", "7 days", "30 days"];
const services = ["dashboard", "verification", "discord"];
const count = (value, most) => Number.isInteger(value) && value >= 0 && value <= most;
const list = (value, length) => Array.isArray(value) && value.length === length;

// The extra figures on the status page. Anything unexpected drops all of them and keeps the main status.
const extras = (detail, updated) => {
  if (!detail || typeof detail !== "object") return null;
  const {started, maintenance, release, days, speed, interruptions} = detail;
  const moment = value => count(value, updated + 300);
  if ((started !== null && !moment(started)) || typeof maintenance !== "boolean" ||
      (release !== null && !(typeof release === "string" && /^\d{4}(\.\d{1,3}){3}$/.test(release))) ||
      !list(days, 30) || days.some(day => !list(day, 2) || !count(day[1], 288) || !count(day[0], day[1])) ||
      !list(speed, 24) || speed.some(value => value !== null && !count(value, 10000)) ||
      !Array.isArray(interruptions) || interruptions.length > 5 ||
      interruptions.some(item => !item || !moment(item.start) ||
        (item.end !== null && !(moment(item.end) && item.end > item.start))) ||
      !list(detail.services, services.length) || detail.services.some((item, i) => !item || item.id !== services[i] ||
        !["up", "degraded", "down", "unknown"].includes(item.state) || !count(item.total, 8640) ||
        !count(item.up, item.total))) return null;
  return {
    started, maintenance, release, days, speed,
    interruptions: interruptions.map(({start, end}) => ({start, end})),
    services: detail.services.map(({id, state, up, total}) => ({id, state, up, total})),
  };
};

const clean = value => {
  if (!value || !Number.isInteger(value.updated) || Date.now() / 1000 - value.updated > 900 || value.updated > Date.now() / 1000 + 30 ||
      !["up", "down", "unknown"].includes(value.current) || (value.latency !== null &&
        (!Number.isInteger(value.latency) || value.latency < 0 || value.latency > 10000)) ||
      !Array.isArray(value.windows) || value.windows.length !== 3 ||
      !Array.isArray(value.notices) || value.notices.length > 10 ||
      value.notices.some(item => typeof item !== "string" || item.length > 240)) return null;
  const windows = value.windows.map((row, i) => {
    if (!row || row.label !== names[i] || !Number.isInteger(row.up) || !Number.isInteger(row.total) ||
        row.up < 0 || row.up > row.total || row.total > [288, 2016, 8640][i] ||
        !Array.isArray(row.buckets) || row.buckets.length !== 12 ||
        row.buckets.some(item => !["up", "down", "unknown"].includes(item))) return null;
    return {label: row.label, up: row.up, total: row.total, buckets: row.buckets};
  });
  if (windows.includes(null)) return null;
  const detail = extras(value.detail, value.updated);
  return {
    updated: value.updated, current: value.current, latency: value.latency, windows, notices: value.notices,
    ...(detail && {detail})
  };
};

async function equal(left, right) {
  if (!left || !right) return false;
  const hash = value => crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  const [a,b] = await Promise.all([hash(left),hash(right)]);
  const one = new Uint8Array(a), two = new Uint8Array(b);
  return one.reduce((difference, byte, i) => difference | (byte ^ two[i]), 0) === 0;
}

export default {
  async fetch(request, env) {
    const {pathname} = new URL(request.url);
    if (pathname === "/pulse.json" && request.method === "GET") {
      const json = await env.PULSE.get("production-snapshot");
      const headers = {
        "Content-Type": "application/json",
        "Cache-Control": json ? "public, max-age=30" : "no-store",
        "Access-Control-Allow-Origin": "https://actualic.net",
        "X-Content-Type-Options": "nosniff",
      };
      return new Response(json || '{"error":"Waiting for the first production check"}',
                          {status: json ? 200 : 503, headers});
    }
    if (pathname === "/publish" && request.method === "PUT") {
      if (!(await equal(request.headers.get("Authorization"), "Bearer " + (env.PRODUCTION_TOKEN || ""))) || !env.PRODUCTION_TOKEN)
        return new Response(null, {status:401});
      const length = Number(request.headers.get("Content-Length"));
      if (!(length > 0 && length <= 8192)) return new Response(null, {status:413});
      const reader = request.body?.getReader();
      if (!reader) return new Response(null, {status:400});
      const bytes = new Uint8Array(8192);
      let size = 0;
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        if (size + value.length > bytes.length) {
          await reader.cancel();
          return new Response(null, {status:413});
        }
        bytes.set(value, size);
        size += value.length;
      }
      const body = new TextDecoder().decode(bytes.subarray(0, size));
      let value;
      try { value = clean(JSON.parse(body)); } catch (_) { value = null; }
      if (!value) return new Response(null, {status:400});
      await env.PULSE.put("production-snapshot", JSON.stringify(value));
      return new Response(null, {status:204});
    }
    return new Response("Not found", {status: 404});
  }
};
