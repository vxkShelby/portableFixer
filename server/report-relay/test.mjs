// node server/report-relay/test.mjs
import assert from "node:assert/strict";
import worker, { limitKey } from "./worker.js";

const sent = [];
globalThis.fetch = async (url, init) => (sent.push({ url, init }), new Response("", { status: 201 }));
const yes = { limit: async () => ({ success: true }) };
const env = { REPO: "owner/private", GITHUB_TOKEN: "t", LIMIT: yes, TOTAL: yes };
const post = (body, extra = env, type = "application/json") =>
  worker.fetch(new Request("https://x/", { method: "POST", body, headers: { "content-type": type } }), extra);

assert.equal((await post(JSON.stringify({ version: "1.2.3", report: "boom ``` @someone" }))).status, 201);
assert.equal(sent[0].url, "https://api.github.com/repos/owner/private/issues");
assert.equal(JSON.parse(sent[0].init.body).body, "```\nboom ''' @someone\n```");
assert.equal((await post("not json")).status, 400);
assert.equal((await post(JSON.stringify({ version: "1.2.3", report: " " }))).status, 400);
assert.equal((await post(JSON.stringify({ version: "x", report: "r" }))).status, 400);
assert.equal((await post(JSON.stringify({ version: "1.2.3", report: "r".repeat(20000) }))).status, 413);
assert.equal((await post("{}", { ...env, LIMIT: undefined })).status, 429);
assert.equal((await post("{}", { ...env, TOTAL: undefined })).status, 429);
const full = { ...env, TOTAL: { limit: async () => ({ success: false }) } };
assert.equal((await post(JSON.stringify({ version: "1.2.3", report: "r" }), full)).status, 429);
let counted = 0;
const counting = { ...env, TOTAL: { limit: async () => (counted++, { success: true }) } };
assert.equal((await post("not json", counting)).status, 400);
assert.equal(counted, 0);
assert.equal(limitKey("2001:db8:1:2:aaaa:bbbb:cccc:dddd"), limitKey("2001:0db8:0001:0002::1"));
assert.notEqual(limitKey("2001:db8:1:2::1"), limitKey("2001:db8:1:3::1"));
assert.equal(limitKey("192.0.2.7"), "192.0.2.7");
assert.equal((await worker.fetch(new Request("https://x/"), env)).status, 405);
assert.equal((await post("{}", env, "text/plain")).status, 415);
assert.equal(sent.length, 1);
console.log("ok");
