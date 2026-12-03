# Cost statement

**Total cost: $0.** No paid API, paid scraping service or paid AI service is used. Every component is open source or on a genuinely free tier, and none of them needs a credit card.

| Component | What it is used for | Tier | Cost |
|---|---|---|---|
| Groq API: `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b` | Research extraction, interview, discovery, triage, synthesis, reviewer, brief | Free plan | $0 |
| Google Gemini API: Flash / Flash-Lite | Fallback LLM when Groq is rate-limited | Free tier | $0 |
| DuckDuckGo search (`ddgs` library) | Web and news search for discovery and monitoring | Free, no key | $0 |
| Google News RSS | News watches (fallback) | Free public feed | $0 |
| trafilatura, feedparser, pandas, pypdf, openpyxl, requests | Page text extraction, feeds, uploads | Open source | $0 |
| SQLite (local) / Supabase Postgres (deployed) | Database | Open source / Supabase free plan | $0 |
| Streamlit + Streamlit Community Cloud | Dashboard and hosting | Open source / free hosting | $0 |
| GitHub + GitHub Actions | Code hosting and the hourly scheduler | Free (public repository) | $0 |

## Measured LLM usage (`python -m scripts.usage`)

The figures cover building and running three companies end to end on 2–3 December 2026. That includes research, interviews, discovery, three analysis resets, three weekly runs, audits and context changes.

| Provider | Calls | Succeeded | Failed (mostly 429, then fell through to the next model) | Input tokens | Output tokens |
|---|---|---|---|---|---|
| Groq | 525 | 241 | 284 | 762,954 | 214,384 |
| Gemini | 106 | 10 | 96 | 80,868 | 6,244 |
| **Total** | **631** | **251** | **380** | **843,822** | **220,628** |

Calls by stage: analysis 322, discovery 144, interview 118, brief 23, audit 20, research 4.

The high failure count is by design. When a model returns a rate-limit error, the call is logged as failed and retried on the next model in the chain. The job itself still succeeds. Only the jobs logged as `failed` or `partial` in the job log were affected.

At list prices, the tokens that went through Groq would have cost about $0.28: 762,954 input tokens at $0.15 per million is about $0.11, and 214,384 output tokens at $0.75 per million is about $0.16. That is gpt-oss-120b pricing, applied to all the Groq models used here as an approximation. Nothing was paid.

## Free-tier limits and how they affect the system

| Service | Limit (free tier) | Effect | Mitigation |
|---|---|---|---|
| Groq | Per model: 30 requests/min, 1,000 requests/day, **8,000 tokens/min**, **200,000 tokens/day**. Limits apply per organisation | 8K tokens/min is the real bottleneck: one large synthesis prompt can use most of a minute's budget. Several full analyses in one day hit the daily cap | Batching (triage in batches of 30, reviewer in batches of 8), a response cache, `retry-after` handling, and fallthrough across 3 Groq models plus Gemini |
| Gemini | Per project, depending on the model. The free tier has low requests/day caps that reset at midnight Pacific (13:30 IST). The current values are shown in AI Studio | Only 10 of 106 Gemini calls succeeded. In practice it is a backup, not a second full budget | Used only as a fallback. If every provider fails, the job is logged as `partial` or `failed` and its work is caught up on the next run |
| DuckDuckGo (`ddgs`) | Unofficial, unpublished rate limits | Sometimes returns empty results or throttles | Google News RSS fallback; community searches widen to the past year when the past month is empty; empty results are recorded, not silently passed |
| Google News RSS | Public feed, no SLA | Results are recent headlines only, with limited snippets | Used as one of several source types; analysis counts independent publishers |
| Supabase | Free plan: 500 MB database, and projects pause after a week of inactivity | The demo database is about 3 MB. An idle project must be resumed in the dashboard | The hourly scheduler keeps the project active |
| Streamlit Community Cloud | Limited resources, and the app sleeps when unused | The first load after sleeping takes a few seconds | Nothing is kept in memory; all state is in Postgres |
| GitHub Actions | Free and unlimited minutes for public repositories. Scheduled runs can be delayed at busy times and are disabled after 60 days without repository activity | A brief may arrive a few minutes after its set time | Hourly ticks with "is it due?" logic, so a delayed tick still sends the brief |

**Practical capacity on free tiers:** about one full new-company setup (research, interview and discovery) plus a few weekly runs per day. Steady-state monitoring of several companies fits easily, since each weekly run only analyses that week's new records.
