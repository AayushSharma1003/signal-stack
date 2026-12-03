# Signal Stack: technical documentation

## 1. Architecture

```
 Company name + URL
        │
        ▼
 research.py ──► profile (verified / assumption) ──► interview.py (10 adaptive Qs) ──► founder-confirmed profile
                                                                                            │
        ┌───────────────────────────────────────────────────────────────────────────────────┘
        ▼
 discovery.py  plan queries → competitors (named in snippets) → candidate sources → test run → justify → proposed
        │                                                              founder approves in Source Manager
        ▼
 crawler.py    rss | news_query | search_query | page-change | upload  → records (+ dedup, health, history)
        ▼
 analysis.py   triage → synthesis → validation → ranking.py (deterministic) → reviewer pass
        ▼
 brief.py      10-section Monday Morning Brief, numbered citations → Source Appendix
        ▲
 pipeline.py   weekly job / monthly audit / context change, every run logged in job_runs
        ▲
 GitHub Actions hourly cron ──► scripts/run.py --due        Streamlit dashboard (app.py) ──► same DB
```

- **Stack:** Python 3.11, SQLAlchemy (SQLite locally, Supabase Postgres when deployed), Streamlit, GitHub Actions, trafilatura, feedparser, ddgs and Google News RSS.
- **LLMs:** Groq (`gpt-oss-120b`, `gpt-oss-20b`, `qwen3.8-27b`) and Gemini Flash / Flash-Lite, called through one OpenAI-compatible client.
- **Database:** 15 tables. Every brief claim can be traced through `signal` → `record` → `source`, down to the URL, the published and discovered dates, and the snippet.

**Design rules**

1. **Nothing is hard-coded per company or industry.** Competitors, sources, questions and categories are produced at run time from the profile, search results and the LLM.
2. **The LLM judges only what needs judgement.** That means relevance, impact, urgency and the interpretation. Proof comes from code: verification status, evidence strength, source reliability, recency and novelty.
3. **Facts and interpretation are stored in separate fields.** They are rendered separately in the brief, labelled FACT and WHY IT MATTERS.

## 2. Company understanding

**Research (`research.py`).** The research step reads the company website: the home page and the linked about, product, pricing and blog pages. It also runs a few web and news searches. The LLM extracts profile items, and each one must cite a document and a quote.

- An item is stored as **verified** only if that quote is actually found in the document it cites.
- Every other item is stored as an **assumption**.
- The step also records the knowledge gaps that public research could not answer.

**Interview (`interview.py`).** Ten topic areas act as a coverage checklist, not a questionnaire. They are: revenue streams, priority segments, customer problems, differentiation, competitors, market changes, risks, growth priorities, internal data and decisions.

- Each question is written by the LLM, one at a time, from the profile, the open gaps, the shakiest assumptions and the previous answers. It must address a topic not yet covered.
- That makes the questions specific to the company:
  - MeetUniversity was asked how revenue splits between university commissions and student-paid visa support.
  - Razorpay was asked which merchant segments drive revenue, and about RBI's UPI pricing.
  - Mamaearth was asked which hero products need a price alert, and about BIS/CDSCO baby-care rules.
- Up to 4 follow-ups are allowed, at most one per main question, when an answer is vague or opens a new thread.
- The founder can skip a question or edit an answer later. Editing an answer replaces the profile items derived from it.

## 3. Source discovery (`discovery.py`)

1. **Search plan.** The LLM reads the profile and interview and writes the queries:
   - competitor queries;
   - customer queries, written in customer language, with at least three aimed at `site:reddit.com` or `site:quora.com`;
   - queries for official regulators and government bodies, one per market;
   - market queries;
   - 10 ongoing news watches.
2. **Competitors.** Search snippets are numbered. The LLM may only return organisations that are **named in a snippet or in the profile**, and it must cite the snippet ids. Code then checks that the name really appears in the cited text. Each competitor is stored with its kind (direct, indirect or substitute), what it offers, and why it matters to this company.
3. **Candidates.** The candidates are:
   - a news watch and a website change-watch (plus any RSS feed the site advertises) for each competitor;
   - community search queries;
   - official pages and feeds;
   - market news watches;
   - feeds discovered on result domains.
4. **Test run.** Every candidate is run once before it is judged. This **measures** recency (how many results in the last 30 days, and the latest date) instead of guessing it.
5. **Justification.** The LLM gives each candidate a decision (include or exclude), a specificity score from 0 to 1, and a one-sentence reason naming the segment, geography, competitor or risk it covers. Credibility comes from deterministic domain rules:

   | Source type | Credibility |
   |---|---|
   | Official or government | 0.95 |
   | Academic | 0.85 |
   | The company's own channel | 0.85 |
   | Press | 0.6 |
   | Review sites | 0.55 |
   | Forums | 0.45 |
   | Social media | 0.35 |

6. **Approval.** Candidates are saved as `proposed`, and rejected ones keep their reason. The founder approves them in the Source Manager and can also add a URL, news query or search query by hand.
7. **Internal sources.** The LLM suggests 3–5 internal uploads, such as CRM exports or support tickets, based on the profile.

**Re-discovery.** Discovery runs again during the monthly audit and after a business-context change.

- Discovery is given the change note and the audit's coverage gaps. Its plan has to target them, and it is told which sources already exist.
- A candidate is skipped if it duplicates an existing source: the same page, the same official site in the same category, or a news or search query whose word overlap with an existing one is at least 0.6.
- Result for Mamaearth: when the GCC became its priority export market, the audit proposed GCC regulator and market sources instead of re-proposing the Indian sources it already had.

## 4. Crawling and monitoring (`crawler.py`, `fetch.py`)

| Type | How it is collected |
|---|---|
| `rss` | Feed entries: title, link, summary, date |
| `news_query` | DuckDuckGo News, falling back to Google News RSS, for one watch query |
| `search_query` | Web search results for community queries. If the past month is empty it falls back to the past year and records a note. Reddit and Quora are linked, never fetched |
| `page` | Snapshot of the page text (trafilatura). The first crawl stores a baseline; later crawls store a diff record when the page changes |
| `upload` | CSV, Excel, PDF or text files. Tables get a deterministic pandas summary (rows per month, top values); documents are split into chunks |

- **Politeness:**
  - robots.txt is respected;
  - requests to one domain are at least 2 seconds apart;
  - requests time out after 15 seconds;
  - the crawler identifies itself with its own user agent;
  - it never logs in or bypasses a paywall or CAPTCHA.
- **Deduplication:**
  - an exact duplicate (same normalised URL or content hash) is skipped;
  - a near-duplicate (the same story from another publisher) is stored but linked with `duplicate_of_id`, so analysis can count independent publishers.
- **History and health:**
  - every check is a `SourceCheck` row (status, HTTP code, item counts, error);
  - every run is a `CrawlRun` with its statistics;
  - one failing source never stops a run;
  - each source's health (ok, dead, blocked, needs_js, inactive) is updated as it goes.

## 5. AI analysis (`analysis.py`)

1. **Triage.** The fast model reads new records in batches of 30 and marks each one relevant or not to this company, with a score and a reason. Irrelevant records stay in the database and are counted in the brief. They also feed the audit's relevance statistics. Junk pages such as search-result pages or listicles are filtered here.
2. **Synthesis.** The main model groups relevant records by category and by competitor and turns them into signals. One signal can cite several records, which is corroboration. Each signal has:
   - **facts:** title, what happened, event date;
   - **interpretation:** why it matters, business area, signal type (opportunity, threat or neutral), and a recommended action that names the team.

   The prompts require two checks:
   - a **"who does it actually cover"** check: a tourist-visa waiver is not a student-visa signal;
   - **proportionate actions**: a single forum post does not justify launching a product line.
3. **Validation (deterministic).** Code checks the following:
   - **Record ids:** every cited record id must exist.
   - **Figures:** every number or percentage in the fact statement must appear in the evidence text. If not, the signal gets a figure flag and its evidence score is reduced by 0.25.
   - **Uploads:** sample uploads can never count as verified.
4. **Reviewer pass.** A separate, sceptical LLM pass reviews each new or not-yet-reviewed signal in batches of 8.
   - **Verdicts:** it keeps, revises or drops each signal, and gives a reason that the run prints.
   - **Revisions:** it can change impact, urgency, the action and the "why it matters" text.
   - **Caps:** code then re-applies the caps. Community-only (unverified) evidence is capped at 0.5 urgency and 0.75 impact.
   - **Score:** the score and its explanation are rebuilt from the revised values.

   Examples of drops:
   - "Ireland short-stay visa waiver": it covers tourists, not students.
   - "Denmark work permit": not a student route.
   - "German cartel case against PayPal": not Razorpay's market.
5. **Merging.** A new signal is merged into an earlier one when their titles are near-identical or at least half of their evidence records overlap.
6. **Reliability.** Each LLM step retries twice, 20 seconds apart, and logs the provider errors. If a batch fails, its signals are picked up by the next run's catch-up review. In the Razorpay re-analysis, the reviewer covered 1 signal; the next weekly run reviewed 12, which were 8 new plus 4 left over.

## 6. Ranking (`ranking.py`)

`score = 0.25·relevance + 0.20·impact + 0.15·urgency + 0.15·evidence_strength + 0.10·source_reliability + 0.10·recency + 0.05·novelty`

| Component | Source | Rule |
|---|---|---|
| relevance, impact, urgency | LLM, with a reason for each | Revised by the reviewer; capped when the evidence is unverified |
| verification status | code | `verified_primary`: an official, academic, first-party or internal source. `corroborated`: 2 or more independent publishers (aggregator copies such as "X on MSN" count once). `single_source`. `unverified`: community claims only |
| evidence_strength | code | 0.95, 0.80 (+0.05 per extra publisher, at most 0.90), 0.55 and 0.30 for the four statuses; −0.25 for figures not found in the evidence |
| source_reliability | code | Credibility of the best source, from the domain rules in §3 |
| recency | code | Half-life of 14 days on the newest *dated* evidence. Undated evidence scores 0.4 and never counts as fresh |
| novelty | code | 1 minus the highest title-token similarity to signals already reported; 0.1 if the records were reused |

Every signal stores a **WHY RANKED** line, for example: "Driven by strategic relevance 1.00, business impact 0.75, evidence 0.85. Evidence: reported by 3 independent publishers…". The model's reasons for each score are kept with it. AI confidence is never used as proof.

## 7. Monday Morning Brief (`brief.py`)

The brief has 10 sections:

1. Executive Summary
2. Customer Signals
3. Competitor Intelligence (including which competitors were quiet)
4. Market Intelligence
5. Internal Business Intelligence
6. Opportunities
7. Risks & Threats
8. Recommended Actions for This Week
9. What We Should Watch
10. Source Appendix

- **Sections 2–4** are rendered directly from stored signals: the fact with its numbered citations, then the labelled analysis. The model writes nothing new there.
- **Sections 1 and 6–9** are written by the model. It must cite signal ids, and every figure it writes is checked against the facts of the signals it cites.
- **Fallback:** if the model call fails, a deterministic version is built from the ranked signals, so a scheduled brief is always delivered.
- **Empty categories** say so explicitly instead of padding.
- **Source Appendix:** every citation [n] resolves there to the publisher, link, published date, discovered date, snippet and verification status.
- **Actions:** the brief's actions go into an action tracker (status, owner, notes).
- **Export:** briefs are exported as Markdown and HTML.

## 8. Scheduling and source health

- **Scheduler.** `.github/workflows/scheduler.yml` runs every hour at minute 17 and calls `scripts/run.py --due`. For each monitored company, `pipeline.run_due` reads that company's own settings: brief day, time and time zone, monitoring frequency (weekly or daily) and audit frequency. It runs whatever is due:
  - the **weekly job**: crawl, then analyse, then brief;
  - the **monthly audit**.

  Each job writes a `JobRun` row with status `success`, `partial` or `failed`, its error text and its statistics. The dashboard sidebar flags the latest failure. A crashed tick also fails the Actions run. Jobs can be started manually from the dashboard, the CLI or `workflow_dispatch`.
- **Audit (`audit.py`):**
  1. **Health checks (deterministic):**
     - `dead`: 404, 410, or 3 failures in a row;
     - `blocked`: robots.txt disallows it, or HTTP 403;
     - `needs_js`: the page has no readable text without JavaScript;
     - `inactive`: no new items in 30 days;
     - `duplicate`: at least 50% of its items duplicate another source;
     - low or declining relevance: under 15% of its judged items were relevant.

     For low relevance, the action depends on the source:
     - a news or search query gets *refine* (narrow the query);
     - a source crawled only once gets *review*;
     - an official regulator feed gets *review*, since a low hit rate is normal for a regulator;
     - anything else gets *remove*.
  2. **Reassessment (LLM):** every approved source is checked against the current profile and any change note. Each one gets keep or remove, an updated reason, and up to 6 coverage gaps.
  3. **Re-discovery:** focused on the gaps (§3).
- **Applying an audit.** Nothing is removed automatically. The founder applies the recommendations from the Source Manager. Removed sources keep their history.
- **Audit status.** An audit that could not reassess or discover anything is marked `failed`. If only part of it failed, it is `partial`.

## 9. Reliability and limits

- **LLM layer.**
  - Providers are tried in order, across several Groq and Gemini models. A rate limit (429) moves to the next model, honouring `retry-after`.
  - Responses are cached by prompt hash, and JSON is repaired before parsing.
  - Every call is logged with its purpose, tokens, latency and error (`llm_calls`), and `scripts/usage.py` reports them.
- **Failure handling, tested on purpose.**
  - With invalid API keys, the audit logs `failed` with the 401 errors.
  - With a quota-exhausted provider, the context change logs `partial`.
- **Data safety on Postgres.** String columns are unbounded (SQLite never enforced VARCHAR lengths) and NUL characters are stripped on migration. The full dashboard was tested against Postgres: 24 of 24 page renders passed (8 pages × 3 companies).
- **Known limitations:**
  - Customer evidence is mostly undated Reddit and Quora threads (found via search). It ranks as unverified and lower.
  - Brand names that are common words (Minimalist, Plum, Global Reach) make news queries noisy. The audit flags these for *refine*.
  - Competitor discovery can miss shared ownership. Analysis later found that The Derma Co is a sister brand of Mamaearth.
  - Two signals about the same development, created in different runs and from different publishers, can still both survive. One UK financial-requirement pair remained.
  - Free-tier quotas limit how many companies can be analysed per day (see COST_STATEMENT.md).
  - The interviews in the demo were role-played (see the README).
