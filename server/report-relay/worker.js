// Takes a PortableFix error report and files it as an issue in a private
// repository. The GitHub token lives here, never in the app.
const MAX_BYTES = 16 * 1024;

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
    // In a code block, so a report cannot mention users or link anywhere.
    const body = "```\n" + report.replaceAll("```", "'''") + "\n```";
    const made = await fetch(`https://api.github.com/repos/${env.REPO}/issues`, {
      method: "POST",
      headers: {
        authorization: `Bearer ${env.GITHUB_TOKEN}`,
        accept: "application/vnd.github+json",
        "user-agent": "portablefix-report-relay",
      },
      body: JSON.stringify({ title: `Error report (v${version})`, body }),
    });
    return new Response(made.ok ? "ok" : "not filed", { status: made.ok ? 201 : 502 });
  },
};
