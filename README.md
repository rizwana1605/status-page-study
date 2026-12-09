# Status Page Truthfulness Study: collection code

Measures how quickly and how completely cloud and SaaS providers report outages on their public status pages, compared with independent probes and public chatter. Everything runs on GitHub Actions. Python standard library only, so there is nothing to install.

## What you need

| Need | Detail |
| --- | --- |
| A personal GitHub account | Not an employer account. Free. |
| A public repository | Public repositories get free Actions minutes. |
| A contact email | Goes into the User-Agent so providers can reach you. Stored as a secret, never committed. Use a dedicated address. |
| A browser | That is all. You do not need Python on your laptop; the workflows run everything. |
| Optional | Git or GitHub Desktop for uploading the files, Python 3.11+ to run the tests locally. |

## Set up (about 30 minutes)

1. **Create the repository.** On GitHub: New repository, name `status-page-study`, Public. Upload every file from this folder, including the hidden `.github` folder. GitHub Desktop is the easiest way: add the folder, commit, publish.
2. **Add the contact secret.** Repository Settings, Secrets and variables, Actions, New repository secret. Name `STUDY_CONTACT`, value your dedicated email address.
3. **Check workflow permissions.** Settings, Actions, General, Workflow permissions: choose "Read and write permissions".
4. **Run the tests.** Actions tab, `tests`, Run workflow. It should finish green.
5. **Verify the providers.** Actions tab, `verify`, Run workflow. It tests every status feed and probe URL from GitHub's network and commits the result to `providers.json` and `reports/verify_report.md`. Open the report. Providers marked NO are skipped until you fix them.
6. **Read the terms of service** of every provider you keep. Remove any that forbid automated access. This step is yours; no script can do it.
7. **Fill `disclosure_policy`** for each provider in `providers.json` from the provider's own published statement: `all-incidents`, `major-only` or `unknown`.
8. **Start collecting.** Actions tab, `collect`, Run workflow once by hand. Check that a `data` branch appears with `probe/`, `status/`, `runs/` and `state/` folders. After that it runs by itself every 5 minutes.
9. **Run the 3-week pilot** on about 10 providers, freeze the disclosure and matching rules, then widen to all verified providers.

## What runs

| Workflow | When | What it does |
| --- | --- | --- |
| `collect` | every 5 minutes | probes each provider, reads each status feed, polls Hacker News every 15 minutes, pushes the new rows to the `data` branch |
| `daily` | 04:17 UTC | gzips finished days, writes `reports/health.md`, opens an issue if more than 10% of yesterday's runs are missing |
| `verify` | by hand | tests every provider and updates `providers.json` |
| `tests` | on every push | runs the 50 unit and end-to-end tests |

## Data layout (on the `data` branch)

| Folder | One line is | Key fields |
| --- | --- | --- |
| `probe/` | one HTTP probe | `p` provider, `i` URL index, `t` start time (epoch), `s` HTTP status, `ms` elapsed, `e` error class (dns, tls, timeout, refused, reset, other) |
| `status/` | one change to a status-page incident or feed item | `first_seen_at`, `update_first_seen`, `is_new`, `backfill`, `item` (the provider's own fields and update text) |
| `crowd/` | one Hacker News post that matched | `t`, `kind`; no text and no usernames |
| `runs/` | one collection run | actual start and end, counts, feed errors |
| `state/` | working memory for the collector | do not edit |

Finished days are gzipped to `.jsonl.gz`. `collectors.common.read_jsonl(root, kind)` reads both kinds.

## Measurement notes you will need in the paper

- **Use `first_seen_at`, not `created_at`, as the acknowledgement time.** Statuspage lets operators backdate `created_at`. Our own first observation can only be late by up to one polling interval, so the lag it gives is a conservative bound. Keep `created_at` for the backfilled history.
- **Backfilled rows** (`backfill: true`) come from the first poll and are historical. Do not use them for live-lag results.
- **Resolution is about 5 minutes.** GitHub can delay or drop scheduled runs. The real start time of every run is in `runs/`; report gaps as measurement uncertainty.
- **A 4xx probe answer counts as reachable.** Failure means a network error or HTTP 5xx. Define your disruption rule (for example two consecutive failed probes) during the pilot and do not change it afterwards.
- **Probe URLs are a validity risk.** A marketing page can stay up while the product is down. Prefer URLs that exercise the real service, and say so under threats to validity.
- **One vantage point.** GitHub's US network sees what it sees. A second vantage point (a small cloud VM running the same code) is the fix.

## Local use (optional)

```text
python -m unittest discover -s tests -t . -v                         # tests
set STUDY_CONTACT=you@example.org                                     # Windows (use export on Mac or Linux)
python -m collectors.run_all --data-dir data --include-unverified     # one collection round
python -m analysis.health_report --data-dir data                      # health report
```

## Adding a provider

Add an entry to `providers.json`. `status.type` is `statuspage` (any Atlassian Statuspage; use the page's base URL), `rss` (RSS or Atom feed URL) or `gcp`. Set `"verified": false`, run `verify`, and read the report. Other status systems (custom JSON, incident.io, Instatus) need a small parser in `collectors/status.py` with a test.

## If something goes wrong

| Symptom | Likely cause |
| --- | --- |
| `collect` shows the warning "not set up yet" | `STUDY_CONTACT` missing, or no provider is verified yet |
| Push fails with 403 | Settings, Actions, General, Workflow permissions must be "Read and write" |
| A provider drops out of `verify` | Its site blocks automated clients (403 or 429), or the feed URL changed |
| Runs stop after about 60 days | GitHub disables scheduled workflows in public repositories without activity; check the Actions tab weekly and re-enable if needed |
| Repository gets large | Run `daily` keeps files gzipped; if the `data` branch passes 1 GB, archive older months to Zenodo |
