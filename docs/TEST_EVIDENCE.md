# Test evidence

All figures come from the project database and command output on 2–3 December 2026. The screenshots are in `docs/screenshots/`.

## Minimum working output

| Requirement | Result | Where to see it |
|---|---|---|
| MeetUniversity fully configured | Research → interview → stack → 2 crawl runs → 5 briefs → audit | All dashboard pages; `docs/sample_reports/` |
| Two more companies | **Razorpay** (fintech) and **Mamaearth** (D2C personal care), each from research to brief | Same |
| 10-question adaptive interview | MeetUniversity 10 + 4 follow-ups; Razorpay 10; Mamaearth 10 + 2 follow-ups. The questions differ by company (see the technical documentation, §2) | AI Interview page · `01_interview.png` |
| Four Signal Stack categories | Approved sources by category (competitors / customers / market / internal): MeetUniversity 14 / 5 / 18 / 5 · Razorpay 12 / 2 / 11 / 5 · Mamaearth 9 / 7 / 29 / 4 (after the GCC context change) | Signal Stack page · `02_signal_stack.png` |
| ≥ 20 approved sources for MeetUniversity | **42** (12 news watches, 16 change-monitored pages, 5 RSS feeds, 4 community searches, 5 internal) | Source Manager · `03_source_manager.png` |
| 5–10 competitor profiles | MeetUniversity 6 (Yocket, Edwise, IDP, Leverage Edu, Y-Axis, Global Reach) · Razorpay 7 (Stripe, PayPal, Cashfree, PayU, Juspay, PhonePe, CCAvenue) · Mamaearth 8 (Minimalist, Dot & Key, The Derma Co, Plum, Himalaya, Johnson's Baby, SUGAR, Foxtale) | Signal Stack page |
| ≥ 30 real intelligence records | **725 records**: 694 collected items, 2 page changes, 28 page baselines, 1 labelled sample upload. 178 were judged relevant | Intelligence Feed → Raw records · `04_feed.png` |
| Evidence and links for every development | Every signal cites record ids. Every brief citation [n] resolves in the Source Appendix to the publisher, URL, published and discovered dates, snippet and verification status | Monday Brief · `05_brief.png` |
| One complete brief per company | MeetUniversity #7, Razorpay #8, Mamaearth #9 (latest) | `docs/sample_reports/` · `05b_appendix.png` |
| Working weekly scheduler | GitHub Actions hourly cron runs `scripts.run --due`, using each company's own brief day, time and time zone. Every job is logged | Actions tab · Settings & Automation · `06_jobs.png`, `07_actions_run.png` |
| Monthly source-health audit | Audits #1 (MeetUniversity), #3 (Razorpay, induced failure), #2 / #4 / #5 (Mamaearth context change), #6 / #7 (run by the scheduler for Razorpay and Mamaearth) | Source Manager → Audit · `08_audit.png`, `10_scheduled_audit.png` |
| Source addition and removal | Approve, reject or remove in the dashboard; add a URL, news or search source; apply audit removals (`--apply-audit N`) | Source Manager |
| Historical crawl and brief records | 7 crawl runs, 194 source checks (156 ok, 26 not modified, 12 errors), 9 briefs with history | Settings & Automation, Monday Brief history |

## Crawl runs

| Run | Company | Sources | OK | Errors | Items found | New | Duplicates | Near-duplicates | Seconds |
|---|---|---|---|---|---|---|---|---|---|
| 1 | MeetUniversity | 37 | 34 | 3 | 194 | 192 | 2 | 7 | 84 |
| 2 | Razorpay | 25 | 23 | 2 | 157 | 155 | 2 | 7 | 36 |
| 3 | Mamaearth | 32 | 31 | 1 | 157 | 155 | 2 | 8 | 134 |
| 4 | Mamaearth (community sources) | 6 | 6 | 0 | 42 | 28 | 14 | 1 | 142 |
| 5 | MeetUniversity (weekly) | 37 | 34 | 3 | 195 | 62 | 133 | 4 | 69 |
| 6 | Razorpay (weekly) | 25 | 23 | 2 | 172 | 95 | 77 | 12 | 90 |
| 7 | Mamaearth (weekly) | 32 | 31 | 1 | 193 | 37 | 156 | 1 | 176 |

In the second round of runs, most items were recognised as already collected (133, 77 and 156 duplicates). Two competitor pages changed and were stored as diffs. The real failures are visible and feed the audit:
- irishimmigration.ie returns 403;
- studyau.au and stellagent.ai feeds return 404;
- bnm.gov.my and echa.europa.eu return 403.

## Job log (Settings & Automation page, times in IST)

```
#10 2026-12-03 17:43 Mamaearth       monthly_audit  scheduled success  audit #7
#9  2026-12-03 17:38 Razorpay        monthly_audit  scheduled success  audit #6
#8  2026-12-03 13:41 Mamaearth       context_change manual    success  audit #5
#7  2026-12-03 12:38 Mamaearth       context_change manual    success  audit #4
#6  2026-12-03 12:37 Razorpay        monthly_audit  manual    failed   discovery: LLMError: All LLM providers failed
#5  2026-12-03 12:12 Mamaearth       context_change manual    partial  discovery: LLMError: All LLM providers failed
#4  2026-12-03 12:02 MeetUniversity  monthly_audit  manual    success  audit #1
#3  2026-12-03 11:35 Mamaearth       weekly_brief   manual    success
#2  2026-12-03 11:26 Razorpay        weekly_brief   manual    success
#1  2026-12-03 11:19 MeetUniversity  weekly_brief   manual    success
```

- **#9 and #10 were started by the scheduler.** GitHub Actions run #1 (`07_actions_run.png`, 13 min 10 s) called `scripts.run --due`. Each company's settings showed its monthly audit was due, so the audits ran and were logged with the trigger `scheduled`.
- **The scheduled Mamaearth audit (#7)** re-ran discovery from the profile. It proposed 22 more candidates, including a competitor that wasn't tracked yet (Pilgrim), plus UK, EU, Singapore and Malaysia cosmetics regulators. They are waiting for approval (`10_scheduled_audit.png`).
- **#6 was a deliberate failure test.** It ran with invalid API keys set in the shell only, and every provider returned 401 or 400. The job, the audit and the dashboard sidebar all report `failed`.
- **#5 was a real partial run.** The Gemini daily quota had run out, so discovery failed while reassessment still completed. The context change was then run twice more. In #7, discovery completed but ignored the change and proposed only India sources. In #8, after the discovery fix, it proposed GCC sources.

## Analysis quality checks (reviewer pass, from run output)

- **Dropped:**
  - "Ireland short-stay visa waiver": it covers tourists, not students.
  - "Y-Axis promotes Denmark work permit": it targets workers, not student visas.
  - "German cartel authority opens case against PayPal": not Razorpay's market.
  - "Potential end of free UPI era": speculative discussion, not a policy change.
- **Revised down:**
  - The internal support-ticket signal, because it rests on sample data.
  - "Customers question clinical proof": a single unverified forum post.
- **Catch-up review:** the Razorpay re-analysis reviewed 1 signal before the rate limit hit. The next weekly run reviewed 12, which were 8 new plus 4 left over.
- **Evidence grading** (Razorpay brief #8):
  - "PayU posts adjusted EBITDA profit": *corroborated*, from 3 independent publishers.
  - "Delay in UPI MDR rollout": *corroborated*, from 9 publishers.
  - "PayU narrows operating loss": *single source*.

## Business-context change (Mamaearth)

The note entered was: "Colour cosmetics is being deprioritised. From Q1 2027 the GCC (UAE and Saudi Arabia) becomes our priority export market, with Arabic-labelled face care and baby care ranges."

The audit responded in three ways:
- **Flagged an off-profile source:** SUGAR Cosmetics news ("colour cosmetics deprioritised; makeup competitor less relevant").
- **Updated the reasons** for 15 kept sources.
- **Listed coverage gaps:** GCC regulators (ESMA, MOHAP, GSO), Arabic-label rules, GCC competitors, Middle East export logistics, GCC consumer sentiment and regional retailers.

Re-discovery was given the change note and these gaps (audit #5, `09_context_change.png`). Discovery evaluated 22 GCC-focused candidates. It proposed 15 and rejected 7 with reasons, and the founder approved all 15:
- **6 news watches:** UAE MOHAP cosmetics regulation, Saudi FDA cosmetics and baby-care standards, GCC Standardization Organization rules, Carrefour UAE beauty retail, Danube Saudi personal care, and UAE consumer sentiment on skincare.
- **9 official pages:** MOHAP legislation, the SFDA cosmetic list, SFDA guidelines (via the Saudi Press Agency), Dubai Municipality technical guidelines (2 pages), the UAE cabinet decision on cosmetics (MoIAT), MoIAT conformity certificates, SFDA notification requirements, and trade.gov's Saudi labelling rules.
- **Rejected by discovery, with reasons (7):** too-general pages and feeds (the MOHAP home page, the Dubai Municipality updates feed, a European consultancy feed) and 4 thin Quora and Reddit searches. The founder also rejected a suggested internal "CRM lost leads" upload, which doesn't fit a D2C brand.

None of the Indian regulator sources the stack already had were re-proposed. In the first attempt, before discovery was given the focus, all 13 proposals were India-focused and 5 of them duplicated existing sources.

The founder then applied the audit's removals: SUGAR Cosmetics as off-profile, and the inventiva feed for low relevance. Both keep their history. Mamaearth went from 36 to 49 approved sources, with market sources going from 16 to 29.

The first crawl of the new pages also showed the health checks working on real failures. trade.gov and MoIAT gave baselines. Three government pages render only with JavaScript and were flagged `needs_js`, which the next audit will recommend replacing.

Known issue, now fixed: the audit #5 report listed only 6 of the new candidates. Its "new" list was filtered by source id, and SQLite reuses the ids of proposals that re-discovery replaces. The list is now filtered by creation time.

## Postgres deployment test

- The local SQLite data (3 companies, 725 records, 49 signals, 9 briefs) was migrated with `scripts/migrate_db.py` into a PostgreSQL 16 instance.
- All 8 dashboard pages rendered for all 3 companies against Postgres: **24 of 24**, using `streamlit.testing.v1.AppTest`.
- CLI read and write paths were tested on Postgres: `--jobs`, `--due --dry-run` and `ingest`.
