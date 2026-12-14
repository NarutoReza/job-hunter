# Job Hunter

Fetches remote and India jobs every 12 hours, scores each one against your profile, and sends a ranked digest to Telegram and/or email.

## What each job shows

```
1. Full Stack Engineer at Acme
   Match 82% [########--] | Shortlist chance ~31%
   Skills hit: react, node, typescript, postgres, aws
   Watch out: asks 5+ years of experience
   Remote (Worldwide) | Remotive | 6h ago
   https://...
```

- **Match %** = skills overlap (50) + role fit (20) + location fit (15) + experience fit (15).
- **Shortlist chance** is a rough heuristic: match % scaled down for competition (worldwide remote roles draw many applicants), years-of-experience gaps, and nudged up for early-stage startups. It is not a real probability.
- Jobs are grouped into Strong (70%+), Good (55-69%) and Stretch (45-54%).

## Setup (10 minutes)

1. Create a new **private** GitHub repo and push this folder to it as the repo root.
2. Get Telegram alerts (easiest):
   - Message `@BotFather` on Telegram, send `/newbot`, copy the token.
   - Message your new bot once, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy the `chat.id`.
3. In the repo go to **Settings > Secrets and variables > Actions** and add:
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   - Optional email instead or as well: `SMTP_HOST` (e.g. `smtp.gmail.com`), `SMTP_PORT` (`465`), `SMTP_USER`, `SMTP_PASS` (a Gmail app password), `EMAIL_TO`
4. Go to **Actions > Job search > Run workflow** to test it. After that it runs at 07:00 and 19:00 IST.

Run locally: `pip install -r requirements.txt && python job_hunter.py` (prints the digest if no Telegram/email is set).

## Sources

Remotive, RemoteOK, Jobicy, Himalayas, Arbeitnow, We Work Remotely. LinkedIn, Indeed, Naukri, Wellfound and Google Jobs block scraping, so each digest ends with ready-made "last 24 hours" search links for them.

## Tuning

Edit `config.json`: `min_match` (raise to see fewer, better jobs), `my_years_experience`, `skills` weights, `title_exclude` (remove `senior` if you want to see stretch roles), `max_results`.

`seen.json` stops repeat alerts. `jobs_log.csv` keeps every job ever sent.

## Live tracker page (refreshes every 12 hours)

Every run also rebuilds `docs/index.html`: a colour-coded tracker with **Not applied / Applied / Rejected** buttons for every current match.

1. Repo **Settings > Pages > Build and deployment**: Source = *Deploy from a branch*, Branch = `main`, Folder = `/docs`.
2. Your tracker lives at `https://<your-username>.github.io/<repo-name>/`.
3. **Automatic refresh:** the 07:00 and 19:00 IST runs update the listings.
4. **Refresh whenever you want:** open the page and press **Refresh now** (it opens the workflow on GitHub, then press *Run workflow*), wait about a minute, then press **Reload**.
5. **Saving:** every tick is saved in your browser straight away and survives each refresh, because statuses are tied to the job, not its position. To move statuses to another device press **Sync**, copy the text, and Import it there.

Note: GitHub Pages is free only for public repositories (private ones need a paid plan). A public repo shows the job list publicly, but your statuses never leave your browser. Jobs that stop appearing in the feeds drop off the page after 7 days (`site_keep_days` in `config.json`).

## India on-site / hybrid jobs and recruiter contacts

- **Work mode:** every job is tagged Remote, Hybrid or On-site. Hybrid and on-site jobs are kept only when the office is in India (`india_terms` in `config.json`). Edit `work_modes` to drop a mode.
- **On-site coverage needs Adzuna** (free): create an account at developer.adzuna.com, then add repo secrets `ADZUNA_APP_ID` and `ADZUNA_APP_KEY`. Without them only the remote boards run. Each digest also ends with per-city search links (Kolkata, Bengaluru, Hyderabad, Pune and more) for LinkedIn, Indeed and Naukri.
- **Recruiter email:** shown only when the posting itself publishes a contact address. Otherwise the card links to a LinkedIn and a Google search for that company's recruiters. Emails are not guessed.
- **Relocation:** on-site or hybrid jobs outside your home region are flagged "relocation needed" (`home_cities`).
- The tracker page has filters for Remote, Hybrid, On-site and "Has recruiter email".
