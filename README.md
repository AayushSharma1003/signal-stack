# Signal Stack: company intelligence and Monday Morning Brief engine

Signal Stack turns a company name and website into a monitored business:

1. **Research.** It researches the company and builds a profile. Verified facts and assumptions are kept separate.
2. **Interview.** It runs an adaptive 10-question founder interview.
3. **Discovery.** It discovers competitors and justified sources across Customers, Competitors, Market and Internal.
4. **Monitoring.** It crawls those sources on a schedule and keeps their history.
5. **Analysis.** It ranks the developments that matter to that company.
6. **Brief.** It writes a Monday Morning Brief in which every claim links to its evidence.

Nothing is configured per company. Competitors, sources, interview questions and intelligence categories all come from research, search results and the LLM at run time.

Edxso AI Engineer Intern, Assignment 1. Built by Aayush Sharma.

| | |
|---|---|
| Live app | https://signal-stack-edxso.streamlit.app/ |
| Demo video | [Watch on Google Drive](https://drive.google.com/file/d/16Rhk154P68gYv9PO34d7Xiasm7XKz8rc/view?usp=sharing) |
| Technical documentation | [docs/TECHNICAL_DOCUMENTATION.md](docs/TECHNICAL_DOCUMENTATION.md) |
| Cost statement | [docs/COST_STATEMENT.md](docs/COST_STATEMENT.md) |
| Test evidence | [docs/TEST_EVIDENCE.md](docs/TEST_EVIDENCE.md) · screenshots in [docs/screenshots/](docs/screenshots/) |
| Sample reports | [docs/sample_reports/](docs/sample_reports/) (MeetUniversity, Razorpay, Mamaearth) |

## What is demonstrated

The three companies come from different industries: education services, fintech and consumer goods.

| Company | Industry | Approved sources | Competitors | Records collected | Briefs |
|---|---|---|---|---|---|
| MeetUniversity | Study-abroad counselling (edtech) | 42 | 6 | 254 | 5 |
| Razorpay | Payments (fintech) | 30 | 7 | 250 | 2 |
| Mamaearth | D2C personal care (FMCG) | 49 (after the GCC context change) | 8 | 223 | 2 |

All the figures come from the live database. The Settings & Automation and Source Manager pages show them.

## Disclosures

- **The founder interviews are role-played.** No real founder was available, so I answered each interview from public information about the company, with an AI assistant's help. The questions themselves were generated live by the system for each company. The answers are stored as `founder_confirmed` / `founder_corrected` profile items, and nothing they say is presented as verified fact in a brief.
- **There is one piece of sample internal data.** `samples/SAMPLE_support_tickets.csv` is synthetic and generated with a fixed seed (see `samples/README.md`). It exists to show the internal-upload workflow. Every record it creates is stored with `is_sample_input = true`, its title starts with `[SAMPLE DATA]`, and it is never scored as verified.
- **Everything else is real:** every external record is a real page, feed item or search result, with its URL, publisher, published date, discovery date and snippet.

## Run it locally

Requirements: Python 3.11+, a free Groq API key and/or a free Gemini API key.

```bash
git clone https://github.com/AayushSharma1003/signal-stack && cd signal-stack
python -m venv .venv && .venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env                                  # macOS/Linux: cp .env.example .env
# put GROQ_API_KEY and GEMINI_API_KEY in .env (DATABASE_URL defaults to local SQLite)
streamlit run app.py
```

The app creates `signalstack.db` on first run. Everything below can be done from the dashboard. Each step also has a CLI command, which gives the same result.

### Reproduce the demo for any company (CLI)

```bash
python -m scripts.setup_company --name "Acme" --url https://acme.com   # research + profile + interview
python -m scripts.build_stack   --name "Acme"                          # discover competitors + sources
python -m scripts.curate        --name "Acme" --reject 12 15 --approve-rest   # review / approve sources
python -m scripts.run --weekly  --name "Acme"                          # crawl -> analyse -> brief
python -m scripts.run --audit   --name "Acme"                          # monthly source-health audit
python -m scripts.run --context --name "Acme" --note "What changed in the business"
python -m scripts.ingest --name "Acme" --file samples/SAMPLE_support_tickets.csv   # internal upload
python -m scripts.run --jobs                                           # job history incl. failures
python -m scripts.usage                                                # LLM calls / tokens per provider
```

Briefs are written to `reports/` as Markdown and HTML. They can also be downloaded from the Monday Brief page.

## Dashboard pages

| Page | What it does |
|---|---|
| 1. Company Setup | Enter a name and URL, run the research, and see a workflow status summary |
| 2. Company Profile | Verified, assumption and founder-confirmed facts with their evidence. Edit, add or remove facts, and trigger a business-context change |
| 3. AI Interview | Chat-style adaptive interview with follow-ups, skip and edit-answer |
| 4. Signal Stack | Competitor profiles (approve or reject) and sources by category, each with its reason for inclusion |
| 5. Source Manager | Approve, reject or remove sources. Add a URL, news or search source. View health and check history, duplicates and internal uploads. Run the monthly audit and apply its removals |
| 6. Intelligence Feed | Ranked signals with filters, separate fact and analysis fields, evidence links, and the raw records |
| 7. Monday Brief | Brief history, Markdown/HTML download, an action tracker, and manual brief or weekly-run buttons |
| 8. Settings & Automation | Brief day, time and time zone, monitoring and audit frequency, job log (failures highlighted), crawl runs and LLM usage |

## Deploying (free tiers only)

**1. Database (Supabase, free):**
- Create a project.
- Go to Connect → **Session pooler** and copy the URI. Use the pooler, not the direct connection: the direct host is IPv6-only, and Streamlit Cloud and GitHub Actions can't reach it.
- Copy the local data across. This step is optional, since a new deployment can start empty:
  ```bash
  python -m scripts.migrate_db --target "postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres"
  ```

**2. App (Streamlit Community Cloud, free):**
- Choose New app → this repo → `app.py`, with Python 3.11.
- Under Advanced settings → Secrets, add:
  ```toml
  DATABASE_URL = "postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres"
  GROQ_API_KEY = "..."
  GEMINI_API_KEY = "..."
  LLM_PROVIDERS = "groq,gemini"
  ```

**3. Scheduler (GitHub Actions, free):**
- Add the repository secrets `DATABASE_URL`, `GROQ_API_KEY` and `GEMINI_API_KEY`.
- `.github/workflows/scheduler.yml` runs every hour. Each company's own settings decide whether its weekly brief or monthly audit is due, and every job is logged in the `job_runs` table that the dashboard reads.
- To trigger it manually, go to Actions → *Signal Stack scheduler* → Run workflow and choose `due`, `weekly` or `audit`.

The app, the scheduler and the CLI all share one database through `DATABASE_URL`. The scheduler and the dashboard see the same data.

## Repository layout

```
app.py                      Streamlit dashboard (8 pages)
signalstack/
  config.py                 settings from .env / Streamlit secrets
  db.py                     schema (SQLAlchemy): companies, profile, interview, competitors, sources,
                            crawl runs, source checks, snapshots, records, signals, briefs, actions,
                            audits, job runs, LLM call log
  llm.py                    Groq + Gemini via OpenAI-compatible SDK: fallback chain, retry, cache, call log
  search.py / fetch.py      free search (DuckDuckGo, Google News RSS); polite fetcher (robots.txt, rate limit)
  research.py               website + web research -> profile (fact verified only if its quote is found)
  interview.py              adaptive 10-question interview
  discovery.py              search plan -> competitors -> candidate sources -> test run -> justification
  crawler.py                rss / news / search / page-change monitoring, dedup, health
  analysis.py               triage -> synthesis -> validation -> scoring -> reviewer
  ranking.py                deterministic scoring and verification status
  brief.py                  10-section Monday Morning Brief with source appendix
  audit.py                  monthly source health + business-context reassessment
  ingest.py                 internal uploads (CSV / Excel / PDF / text)
  pipeline.py               weekly job, audit job, context change, scheduler (JobRun logging)
scripts/                    CLI entry points (see above), migrate_db.py
.github/workflows/          hourly scheduler
samples/                    synthetic internal data (labelled)
docs/                       technical documentation, cost statement, test evidence, sample reports
```

## Crawling policy

- robots.txt is respected.
- Requests to the same domain are at least 2 seconds apart, and the crawler identifies itself with its own user agent.
- It never logs in, and never bypasses a paywall or a CAPTCHA.
- Reddit and Quora are never fetched. Customer discussions there are monitored through search-engine results (title, snippet and link), and the brief labels them that way.
