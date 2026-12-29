// Takes a PortableFix error report and files it as an issue in a private
// repository. The GitHub token lives here, never in the app.
const MAX_BYTES = 16 * 1024;
const DAILY_CAP = 50;
const KEEP_DAYS = 90;

const githubHeaders = (env) => ({
  authorization: `Bearer ${env.GITHUB_TOKEN}`,
  accept: "application/vnd.github+json",
  "user-agent": "portablefix-report-relay",
});

// One IPv6 client holds a whole /64: limit by that, not by the address.
export function limitKey(ip) {
  if (!ip.includes(":")) return ip;
  const [head, tail] = ip.split("::");
  const left = head ? head.split(":") : [];
  const right = tail ? tail.split(":") : [];
  const groups = tail === undefined ? left : [...left, ...Array(Math.max(8 - left.length - right.length, 0)).fill("0"), ...right];
  return groups.slice(0, 4).map((g) => parseInt(g, 16).toString(16)).join(":");
}

export default {
  // Once a day (wrangler.toml): delete the reports older than KEEP_DAYS, never
  // another issue. One
  // page of the oldest holds more than a day's cap, in two requests.
  async scheduled(event, env) {
    const headers = githubHeaders(env);
    const list = await fetch(`https://api.github.com/repos/${env.REPO}/issues?state=all&sort=created&direction=asc&per_page=100`, { headers });
    if (!list.ok) throw new Error(`list failed: ${list.status}`);
    const before = new Date(Date.now() - KEEP_DAYS * 24 * 60 * 60 * 1000).toISOString();
    const old = (await list.json()).filter((issue) => issue.created_at < before && !issue.pull_request && issue.title.startsWith("Error report (v"));
    if (!old.length) return;
    const deletes = old.map((issue, i) => `d${i}: deleteIssue(input: {issueId: ${JSON.stringify(issue.node_id)}}) { clientMutationId }`);
    const done = await fetch("https://api.github.com/graphql", {
      method: "POST",
      headers,
      body: JSON.stringify({ query: `mutation { ${deletes.join(" ")} }` }),
    });
    const { errors } = done.ok ? await done.json() : { errors: done.status };
    if (errors) throw new Error(`delete failed: ${JSON.stringify(errors).slice(0, 200)}`);
  },

  async fetch(request, env) {
    if (request.method !== "POST") return new Response("POST only", { status: 405 });
    // A web page cannot send this type here without a preflight, which fails: its
    // visitors cannot be made to post reports.
    if (!request.headers.get("content-type")?.startsWith("application/json")) {
      return new Response("JSON only", { status: 415 });
    }
    const ip = request.headers.get("cf-connecting-ip") ?? "unknown";
    // No limiter bound = no anonymous writes: refuse rather than accept everything.
    if (!env.LIMIT || !env.TOTAL) return new Response("try later", { status: 429 });
    if (!(await env.LIMIT.limit({ key: limitKey(ip) })).success) return new Response("try later", { status: 429 });
    if (Number(request.headers.get("content-length") ?? 0) > MAX_BYTES) return new Response("too big", { status: 413 });
    const text = await request.text();
    if (text.length > MAX_BYTES) return new Response("too big", { status: 413 });
    let data;
    try {
      data = JSON.parse(text);
    } catch {
      return new Response("bad request", { status: 400 });
    }
    const { version, report } = data ?? {};
    if (typeof version !== "string" || !/^\d+\.\d+\.\d+$/.test(version) || typeof report !== "string" || !report.trim()) {
      return new Response("bad request", { status: 400 });
    }
    // Caps all clients together, whatever addresses they use. Counted only for
    // a report about to be filed: junk must not use up everyone's quota.
    if (!(await env.TOTAL.limit({ key: "all" })).success) return new Response("try later", { status: 429 });
    const issues = `https://api.github.com/repos/${env.REPO}/issues`;
    const headers = githubHeaders(env);
    // The per-minute limits still allow hundreds an hour, so the day is capped
    // too, counted from what is already filed. `since` filters by update time,
    // hence the second look at created_at. Cannot count: refuse.
    const since = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
    const recent = await fetch(`${issues}?state=all&per_page=100&since=${since}`, { headers });
    if (!recent.ok) return new Response("not filed", { status: 502 });
    const filed = (await recent.json()).filter((issue) => issue.created_at >= since);
    if (filed.length >= DAILY_CAP) return new Response("try later", { status: 429 });
    // In a code block, so a report cannot mention users or link anywhere.
    const body = "```\n" + report.replaceAll("```", "'''") + "\n```";
    const made = await fetch(issues, {
      method: "POST",
      headers,
      body: JSON.stringify({ title: `Error report (v${version})`, body }),
    });
    return new Response(made.ok ? "ok" : "not filed", { status: made.ok ? 201 : 502 });
  },
};
