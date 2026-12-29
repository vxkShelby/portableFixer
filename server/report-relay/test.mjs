// node server/report-relay/test.mjs
import assert from "node:assert/strict";
import worker, { limitKey } from "./worker.js";

const sent = [];
let filed = [];
let listStatus = 200;
globalThis.fetch = async (url, init) => {
  if (!init.method) return new Response(JSON.stringify(filed), { status: listStatus });
  sent.push({ url, init });
  return new Response("", { status: 201 });
};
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
const good = JSON.stringify({ version: "1.2.3", report: "r" });
const now = new Date().toISOString();
const old = new Date(Date.now() - 48 * 60 * 60 * 1000).toISOString();
filed = Array(50).fill({ created_at: now });
assert.equal((await post(good)).status, 429);
// Old issues that were only updated today do not use up the day.
filed = Array(50).fill({ created_at: old });
assert.equal((await post(good)).status, 201);
filed = [];
listStatus = 500;
assert.equal((await post(good)).status, 502);
assert.equal(sent.length, 2);
const calls = [];
let graphql = {};
globalThis.fetch = async (url, init) => {
  calls.push({ url, init });
  if (init.method) return new Response(JSON.stringify(graphql), { status: 200 });
  return new Response(JSON.stringify([
    { node_id: "OLD", created_at: "2020-01-01T00:00:00Z", title: "Error report (v1.2.3)" },
    { node_id: "NOTE", created_at: "2020-01-01T00:00:00Z", title: "my own note" },
    { node_id: "NEW", created_at: new Date().toISOString(), title: "Error report (v1.2.3)" },
  ]), { status: 200 });
};
await worker.scheduled({}, env);
assert.equal(calls.length, 2);
assert.match(JSON.parse(calls[1].init.body).query, /deleteIssue\(input: \{issueId: "OLD"\}\)/);
assert.doesNotMatch(calls[1].init.body, /NEW|NOTE/);
graphql = { errors: [{ message: "not authorized" }] };
await assert.rejects(worker.scheduled({}, env), /delete failed/);
console.log("ok");
