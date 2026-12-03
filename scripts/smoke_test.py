"""Run: python -m scripts.smoke_test
Checks DB, search, fetch (robots + extraction) and the LLM in one go.
"""
import sys

from signalstack.db import Company, get_session, init_db
from signalstack.fetch import fetch
from signalstack.llm import LLMError, complete_json
from signalstack.search import news_search, web_search


def main() -> int:
    ok = True
    init_db()
    with get_session() as s:
        if not s.query(Company).filter_by(name="__smoke__").first():
            s.add(Company(name="__smoke__", url="https://example.com"))
    print("[ok] database")

    web = web_search("MeetUniversity study abroad", max_results=5)
    print(f"[{'ok' if web else 'FAIL'}] web search: {len(web)} results")
    for r in web[:3]:
        print("     ", r.title[:70], "|", r.url)
    from signalstack.search import LAST_ERRORS
    for e in LAST_ERRORS:
        print("      tried", e)
    ok &= bool(web)

    news = news_search("study abroad student visa India", max_results=5)
    print(f"[{'ok' if news else 'FAIL'}] news search: {len(news)} results")
    for r in news[:3]:
        print("     ", r.published, "|", r.title[:70])
    ok &= bool(news)

    page = fetch("https://www.meetuniversity.com")
    status = "ok" if page.ok else ("BLOCKED (robots)" if page.blocked_by_robots else "FAIL")
    print(f"[{status}] fetch homepage: HTTP {page.status}, {len(page.text or '')} chars extracted")
    ok &= page.ok

    try:
        out = complete_json('Return {"status": "ok", "model_says": "<one short sentence>"}', purpose="smoke", fast=True)
        print("[ok] llm:", out)
    except LLMError as exc:
        print("[FAIL] llm:", exc)
        ok = False

    print("\nALL GOOD" if ok else "\nSome checks failed. Fix those before moving on.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
