import assert from "node:assert/strict";
import worker from "./worker.mjs";

const site = "https://setup.example";
const sent = [];
const env = {SETUP_EDGE_KEY: "k".repeat(43), DASHBOARD: {fetch: async (request) => { sent.push(request); return new Response("ok"); }}};
const ask = (path, options) => worker.fetch(new Request(site + path, options), env);

for (const path of ["/login", "/api/servers", "/v/abc", "/callback", "/setup", "/setup/open", "/setup/other", "/setup//app"]) {
  assert.equal((await ask(path)).status, 404, path);
}
assert.equal((await ask("/", {method: "POST", body: "{}"})).status, 404);
assert.equal(sent.length, 0);

const private_ = {Authorization: "Bearer abc", Cookie: "a=b", "CF-Connecting-IP": "192.0.2.1", "X-Actualic-Edge-Key": "guess", "Content-Type": "application/json"};
assert.equal((await ask("/setup/preview?x=1", {method: "POST", body: "{\"a\":1}", headers: private_})).status, 200);
const [request] = sent;
assert.equal(request.url, "http://setup.example/setup/preview");
assert.equal(await request.text(), "{\"a\":1}");
assert.deepEqual([...request.headers.keys()].sort(), ["authorization", "content-type", "x-actualic-edge-key"]);
assert.equal(request.headers.get("X-Actualic-Edge-Key"), env.SETUP_EDGE_KEY);

const large = {method: "POST", body: "x", headers: {"Content-Length": "9000"}};
assert.equal((await ask("/setup/apply", large)).status, 413);
const away = await worker.fetch(new Request(site + "/"), {...env, DASHBOARD: {fetch: async () => { throw new Error("away"); }}});
assert.equal(away.status, 503);
console.log("setup worker: all checks passed");
