# Code signing policy

**Status: not signed yet.** `PortableFix.exe` and `PortableFix-Setup.exe`
are not Authenticode-signed today. The project is applying to the
[SignPath Foundation](https://signpath.org) for a free open source code
signing certificate. This page is the policy those signed releases will
follow; until a release says otherwise, it is unsigned (see "If Windows or
an antivirus blocks PortableFix" in the README for how to verify a
download).

Once approved, releases will carry this attribution:

> Free code signing provided by [SignPath.io](https://about.signpath.io/),
> certificate by [SignPath Foundation](https://signpath.org/).

## What gets signed

- Only binaries built from this repository's own source
  (https://github.com/vxkShelby/portableFixer): `App\PortableFix.exe`,
  `App\pfx.exe` and the installer `PortableFix-Setup.exe`.
- Only builds made by the GitHub Actions release workflow
  (`.github/workflows/release.yml`) from a commit on this repository. No
  binary built on a developer machine is submitted for signing. The
  workflow already publishes a signed build provenance attestation for the
  zip, the installer and `App\pfx.exe` (`gh attestation verify <file> --repo
  vxkShelby/portableFixer`), so anyone can check which workflow run and
  commit produced a file.
- Third-party files shipped in `Vendor\` (LibreHardwareMonitor and the
  .NET support DLLs) are shipped as published by their projects and are
  not re-signed by PortableFix. See `Vendor\THIRD_PARTY_NOTICES.md`.
- Build scripts and workflow files count as source and get the same review
  as code.

## Team roles

| Role | Members |
|---|---|
| Committers and reviewers | [vxkShelby](https://github.com/vxkShelby) |
| Approvers | [vxkShelby](https://github.com/vxkShelby) |

- **Committers** may change the source without further review.
- **Reviewers** review every change from anyone who is not a committer
  (pull requests from outside contributors) before it is merged.
- **Approvers** approve each signing request by hand; no release is signed
  automatically.

All members use multi-factor authentication for GitHub and SignPath.

## Privacy policy

This program will not transfer any information to other networked systems
unless specifically requested by the user or the person installing or
operating it.

Details, so the statement can be checked:

- PortableFix has no telemetry and sends no reports or logs on its own.
  Reports and logs stay in the PortableFix folder (or in
  `%TEMP%\PortableFix`). The one thing it can send is the error report of
  the "Startup failed" box, and only when the user presses "Send report to
  the author" there: the app version, the Windows version, the error message
  with folder paths and personal data masked as far as they are recognised,
  and source file names with line numbers. The box's details hold this text.
  "Report on GitHub" there is a different way: it opens github.com with the
  same text in a pre-filled public issue, which GitHub receives when the page
  opens and which the 90 days below do not cover.
  "Send report to the author" goes to a relay on
  Cloudflare Workers (`server/report-relay`), which files it as an
  issue in a private GitHub repository of the author; the relay uses the
  sender's IP address only to limit the request rate and keeps no request
  logs. Cloudflare and GitHub process the data in the USA among other places.
  The purpose is fixing the reported fault; reports are deleted after 90
  days. The author is the GitHub user `vxkShelby`. To ask what is held, to
  have a report deleted sooner or to object, open an issue in
  `vxkShelby/portableFixer` - it is public, so write no personal data there.
  You can also complain to your data protection authority.
- By default the running app reaches the network on its own only to check
  connectivity and versions: a ping to 8.8.8.8, a VPN check, a check of
  GitHub Releases (`api.github.com`, repository vxkShelby/portableFixer)
  for a newer PortableFix version, and a `winget` check for outdated
  software. These send no user data beyond what any HTTP request or ping
  carries (IP address, user agent). **Quiet mode** (a toggle above the
  system info panel) turns all of them off; the manual buttons then reach
  the network only when clicked.
- Actions that download something (updates, the PawnIO driver, `winget`
  installs, the speed test against `speed.cloudflare.com`) run only when
  the technician starts them. The "report a problem" flow in Settings only
  opens a prefilled GitHub issue page in the browser; nothing is sent until the
  user submits it there.
- Third-party services contacted this way (GitHub, Cloudflare, Microsoft
  winget sources, the PawnIO release page) have their own privacy
  policies.

## System changes and uninstall

Every changing action is listed with its risk level and runs in DRY-RUN
mode first by default. In the app window, when changes are switched on, any
action above the SAFE level first opens a review or confirmation screen and
runs only after confirmation; the review screen names its risk, the restore
point and whether it can be undone. The command line shows no screen: a
`--live` run refuses any action above SAFE unless `--accept-risk` on that
command allows its level.
The installer has a normal uninstaller (Apps &
Features); the portable version is removed by deleting its folder.
