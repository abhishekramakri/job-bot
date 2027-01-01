# job-bot

Polls company ATS job boards and posts new, filtered postings to Discord via webhook.

Supports multiple independent **profiles** (e.g. one person's job search vs. another's), each with its own company list, filters, seen-job tracking, and Discord destination, all sharing the same polling engine.

## Profiles

Each profile lives in `profiles/<name>/` with three files:
- `companies.json` — target companies for this profile
- `filters.json` — title/region filtering rules for this profile
- `seen.json` — tracked job IDs so far (auto-managed, don't hand-edit)

Currently configured: `abhi` (software engineering, US-wide), `aparna` (hardware/FPGA/embedded/DSP, Seattle metro only).

Run a profile with `python poller.py <profile>`.

## Setup for a new profile

1. Create a Discord webhook: Server Settings → Integrations → Webhooks → New Webhook. Copy the URL.
2. In this repo on GitHub: Settings → Secrets and variables → Actions → New repository secret. Use a distinct name per profile (e.g. `DISCORD_WEBHOOK_URL_APARNA`).
3. Create `profiles/<name>/companies.json`, `filters.json`, and an empty `seen.json` (`{}`).
4. Add a job to `.github/workflows/poll.yml` for the new profile, modeled on the existing `poll-abhi` / `poll-aparna` jobs — it needs its own `Run poller` step (`python poller.py <name>`, with the right webhook secret) and its own `Commit updated seen.json` step (pointed at `profiles/<name>/seen.json`).
5. Push. The workflow runs every 15 minutes automatically, or trigger it manually from the Actions tab ("Run workflow").

## companies.json entry format

Each entry needs:
- `name`: display name
- `ats`: one of `greenhouse`, `lever`, `ashby`, `workday`, `phenom`, `phenom_v2`, `workable`, `bamboohr`, `teamtailor`, `apple`, `amazon`, `snap`
- ATS-specific fields — see existing entries in `profiles/*/companies.json` for the shape each type expects (e.g. `slug` for Greenhouse/Lever/Ashby/Workable/BambooHR, `host`/`tenant`/`site` for Workday, `host`/`domain` for Phenom).
- Optional `disabled: true` to keep a company configured but skip polling it (reversible — just remove the flag).
- Optional `query` or `queries: [...]` for ATS types that support server-side search scoping (Phenom, Apple, Amazon) — useful for narrowing a huge company's board instead of pulling everything.

Finding a company's ATS takes some detective work: check the careers page URL for a recognizable pattern (`boards.greenhouse.io/{slug}`, `jobs.lever.co/{slug}`, `jobs.ashbyhq.com/{slug}`, `*.myworkdayjobs.com`), or open browser devtools on the careers page and look at what XHR/fetch requests it makes.

## Tuning the filter

Edit a profile's `filters.json`:
- `exclude_regex`: titles matching this (case-insensitive) are skipped. Defaults to seniority/management terms (senior, staff, principal, lead, manager, director, etc.) plus leveled titles (`II`, `III`, `L4`, numeric levels).
- `include_keywords`: a title must contain at least one of these (case-insensitive substring match) to pass. Empty list means no title requirement.
- `region`: `"us"` (default) requires a US location; `"seattle"` requires a Seattle-metro city specifically (Seattle, Bellevue, Redmond, Kirkland, Tacoma, Everett, etc.) — bare "Remote" postings with no named city won't match either mode.

## Daily list picks (`lists.py`)

A second, separate feed: once a day, `lists.py` reads every open US entry-level role on the community new-grad lists ([SimplifyJobs](https://github.com/SimplifyJobs/New-Grad-Positions) and [Jobright](https://github.com/jobright-ai/2026-Software-Engineer-New-Grad)), has Claude judge each role against the profile's fit criteria, and posts a digest in three realms: creative and media, financial systems, politics and public interest. Posts come from the sender name "job-bot · list picks".

The digest always posts. It shows new picks with a reason, new maybes as one-liners (once), then every earlier pick that is still open. If a list didn't load or some roles couldn't be judged, it says so, and those roles are tried again on the next run. Employers Claude doesn't recognize are looked up on the web; any it still can't place are posted under "Couldn't place".

It runs from `.github/workflows/lists.yml`, started once a day during the 5 pm Pacific hour by the `start-list-picks` job in `poll.yml` (GitHub's own schedule is too unreliable here). To start it by hand, use "Run workflow" on it in the Actions tab. It uses the `profiles/abhi-lists/` profile:
- `fit_profile.md` — who this is for and what's worth applying to. Personal, so it is gitignored; CI reads the same text from the `LISTS_FIT_PROFILE` secret. After editing it, update the secret: `gh secret set LISTS_FIT_PROFILE < profiles/abhi-lists/fit_profile.md`. Without either, a short generic version in `lists.py` is used. Any change makes every role be judged again on the next run.
- `company_rules.json` — `skip` lists companies never shown, with the reason; `flags` adds a ⚠️ note to a company's roles.
- `filters.json` — same title filter shape as above (no `include_keywords`, so non-SWE titles get judged too), plus `max_age_days` (ignore postings older than this).
- `judged.json` — remembered verdicts, and when each pick was first posted (auto-managed). It only saves re-judging; what is open is read from the lists every run.

Secrets:
- `CLAUDE_CODE_OAUTH_TOKEN` — runs the judging through Claude Code on your Claude subscription (Pro, Max, Team or Enterprise) rather than API billing. Create it with `claude setup-token`; it lasts a year. Locally, `lists.py` uses whatever account the `claude` CLI is signed in to.
- `LISTS_FIT_PROFILE` — the fit criteria, as above.
- `DISCORD_WEBHOOK_URL_LISTS` (optional) — post to a different channel. Without it, posts go to the main `DISCORD_WEBHOOK_URL` channel.

Preview without posting or saving anything: `python lists.py abhi-lists --dry-run`.

## Local testing

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python poller.py <profile>
```

Without `DISCORD_WEBHOOK_URL` set, it prints what it would send instead of posting. `seen.json` is updated either way — delete entries from it (or clear the whole file to `{}`) if you want to re-trigger alerts for testing.
