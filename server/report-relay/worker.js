// Takes a PortableFix error report and files it as an issue in a private
// repository. The GitHub token lives here, never in the app.
const MAX_BYTES = 16 * 1024;

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("POST only", { status: 405 });
    const ip = request.headers.get("cf-connecting-ip") ?? "unknown";
    // No limiter bound = no anonymous writes: refuse rather than accept everything.
    if (!env.LIMIT || !(await env.LIMIT.limit({ key: ip })).success) return new Response("try later", { status: 429 });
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
