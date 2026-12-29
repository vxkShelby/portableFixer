# Error report relay

Files the reports of the app's "Send report" button as issues in a private
repository, so a user needs no GitHub account and the app carries no token.

The button is hidden while `REPORT_RELAY_URL` in `portablefix/diagnostics.py`
is empty.

## Set up (once, by the repository owner)

1. Create a private repository, for example `portablefix-reports`, and put its
   name into `REPO` in `wrangler.toml`.
2. Create a fine-grained GitHub token for that repository only, with the single
   permission **Issues: read and write**.
3. In this folder: `npx wrangler login`, then `npx wrangler deploy`.
4. `npx wrangler secret put GITHUB_TOKEN` and paste the token.
5. Put the deployed `https://...workers.dev` address into `REPORT_RELAY_URL`.

Check: `node test.mjs` (no network).

## What is stored

Only what the user sees in the box's details before pressing the button: app
and Windows version, source file names with line numbers and the masked error
message. Anyone can post to the address. The limits are 5 per minute per IPv4 address or
IPv6 /64 and 8 per minute in total; Cloudflare counts them per location, so they
slow abuse down rather than stop it. About 50 reports at most are filed in 24
hours, counted from the issues already there.

To switch the relay off, remove the `[[ratelimits]]` blocks from
`wrangler.toml` and deploy: every report is then refused and old ones are still
deleted. Deleting the token stops the deleting too.

Once a day the Worker deletes the reports older than 90 days. Deleting needs the
token's owner to be an admin of the reports repository. An expired token stops
it, so renew the token before it runs out: the privacy policy promises 90 days.
