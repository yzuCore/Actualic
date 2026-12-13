import assert from "node:assert/strict";
import test from "node:test";
import worker from "./worker.mjs";

const origin = "https://actualic.net";
const base = "https://pulse.example.test";
const snapshot = (current = "up") => ({
  updated: Math.floor(Date.now() / 1000),
  current,
  latency: current === "up" ? 50 : null,
  windows: ["24 hours", "7 days", "30 days"].map(label => ({
    label, up: 0, total: 0, buckets: Array(12).fill("unknown"),
  })),
  notices: [],
});

const publish = (data, token = "production-fixture") => {
  const body = JSON.stringify(data);
  return new Request(base + "/publish", {
    method: "PUT", body,
    headers: {Authorization: "Bearer " + token, "Content-Length": Buffer.byteLength(body)},
  });
};
const setup = () => {
  const kv = new Map([["snapshot", JSON.stringify({beta: true})]]);
  return {kv, env: {
    PRODUCTION_TOKEN: "production-fixture",
    PULSE: {get: key => kv.get(key), put: (key, data) => kv.set(key, data)},
  }};
};

test("production status reads and writes only its own snapshot", async () => {
  const {env, kv} = setup();
  const request = new Request(base + "/pulse.json", {headers: {Origin: origin}});
  const waiting = await worker.fetch(request, env);
  assert.equal(waiting.status, 503);
  assert.equal(waiting.headers.get("Access-Control-Allow-Origin"), origin);
  assert.equal((await worker.fetch(publish(snapshot("unknown")), env)).status, 204);
  const live = await worker.fetch(request, env);
  assert.equal(live.status, 200);
  assert.equal(live.headers.get("Access-Control-Allow-Origin"), origin);
  assert.equal((await live.json()).current, "unknown");
  assert.deepEqual(JSON.parse(kv.get("snapshot")), {beta: true});
});

test("unauthorised, stale and oversized snapshots leave production untouched", async () => {
  const {env, kv} = setup();
  assert.equal((await worker.fetch(publish(snapshot(), "beta-fixture"), env)).status, 401);
  assert.equal((await worker.fetch(publish({...snapshot(), updated: 1}), env)).status, 400);
  assert.equal((await worker.fetch(publish({...snapshot(), extra: "x".repeat(9000)}), env)).status, 413);
  assert.equal(kv.has("production-snapshot"), false);
});
