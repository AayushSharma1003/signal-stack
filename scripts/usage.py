"""LLM usage report (for the cost statement): calls, failures and tokens per day, provider and model.

  python -m scripts.usage
"""
from collections import defaultdict

from signalstack.db import LLMCall, get_session, init_db


def main() -> None:
    init_db()
    agg = defaultdict(lambda: [0, 0, 0, 0])  # calls, failed, prompt tokens, completion tokens
    purposes = defaultdict(int)
    with get_session() as s:
        for c in s.query(LLMCall):
            key = (c.created_at.date().isoformat(), c.provider, c.model)
            a = agg[key]
            a[0] += 1
            a[1] += 0 if c.ok else 1
            a[2] += c.prompt_tokens or 0
            a[3] += c.completion_tokens or 0
            purposes[(c.purpose or "").split(":")[0]] += 1
    print(f"{'day':<11} {'provider':<8} {'model':<28} {'calls':>6} {'failed':>7} {'in tok':>9} {'out tok':>9}")
    for (day, prov, model), (n, f, pt, ct) in sorted(agg.items()):
        print(f"{day:<11} {prov:<8} {model[:28]:<28} {n:>6} {f:>7} {pt:>9} {ct:>9}")
    print("\nCalls by stage:", dict(sorted(purposes.items(), key=lambda x: -x[1])))
    print("Cost: $0 — all calls use free tiers (Groq free plan, Gemini API free tier).")


if __name__ == "__main__":
    main()
