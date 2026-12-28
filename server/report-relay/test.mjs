// node server/report-relay/test.mjs
import assert from "node:assert/strict";
import worker from "./worker.js";

const sent = [];
globalThis.fetch = async (url, init) => (sent.push({ url, init }), new Response("", { status: 201 }));
const env = { REPO: "owner/private", GITHUB_TOKEN: "t", LIMIT: { limit: async () => ({ success: true }) } };
const post = (body, extra = env) => worker.fetch(new Request("https://x/", { method: "POST", body }), extra);

assert.equal((await post(JSON.stringify({ version: "1.2.3", report: "boom ``` @someone" }))).status, 201);
assert.equal(sent[0].url, "https://api.github.com/repos/owner/private/issues");
assert.equal(JSON.parse(sent[0].init.body).body, "```\nboom ''' @someone\n```");
assert.equal((await post("not json")).status, 400);
assert.equal((await post(JSON.stringify({ version: "1.2.3", report: " " }))).status, 400);
assert.equal((await post(JSON.stringify({ version: "x", report: "r" }))).status, 400);
assert.equal((await post(JSON.stringify({ version: "1.2.3", report: "r".repeat(20000) }))).status, 413);
assert.equal((await post("{}", { ...env, LIMIT: undefined })).status, 429);
assert.equal((await worker.fetch(new Request("https://x/"), env)).status, 405);
assert.equal(sent.length, 1);
console.log("ok");
