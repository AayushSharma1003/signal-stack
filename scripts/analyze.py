"""Run analysis + ranking, then print the ranked signals.

  python -m scripts.analyze --name "MeetUniversity"
  python -m scripts.analyze --name "MeetUniversity" --show 15        (just print the top N signals)
  python -m scripts.analyze --name "MeetUniversity" --reset          (re-analyse everything from scratch)
"""
import argparse

from signalstack.analysis import analyse, reset
from signalstack.db import Company, Record, Signal, get_session, init_db


def show(cid: int, n: int) -> None:
    with get_session() as s:
        total = s.query(Record).filter(Record.company_id == cid).count()
        relevant = s.query(Record).filter(Record.company_id == cid, Record.passed_filter.is_(True)).count()
        sigs = s.query(Signal).filter(Signal.company_id == cid).order_by(Signal.score.desc()).limit(n).all()
        recs = {r.id: r for r in s.query(Record).filter(Record.company_id == cid)}
    print(f"\n{total} records collected, {relevant} judged relevant. Top {len(sigs)} signals:\n")
    for i, x in enumerate(sigs, 1):
        print(f"{i}. [{x.score:.2f}] {x.title}  ({x.signal_type}, {x.business_area}, {x.category})")
        print(f"   FACT: {x.what_happened}")
        print(f"   WHY IT MATTERS (analysis): {x.why_it_matters}")
        print(f"   ACTION: {x.recommended_action}")
        print(f"   relevance {x.relevance:.2f} | impact {x.impact:.2f} | urgency {x.urgency:.2f} | "
              f"reliability {x.source_reliability:.2f} | evidence {x.evidence_strength:.2f} ({x.verification_status}) | "
              f"recency {x.recency:.2f} | novelty {x.novelty:.2f}")
        print(f"   WHY RANKED: {x.rank_reason[:300]}")
        for rid in [x.record_id] + (x.corroborating_record_ids or []):
            r = recs.get(rid)
            if r:
                print(f"   evidence R{rid}: {r.publisher or ''} — {r.url[:120]}")
        print()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--show", type=int, default=0)
    ap.add_argument("--reset", action="store_true", help="drop signals + triage verdicts and re-analyse all records")
    args = ap.parse_args()
    init_db()
    with get_session() as s:
        c = s.query(Company).filter(Company.name == args.name).first()
        if not c:
            raise SystemExit("Company not found.")
        cid = c.id
    if args.reset:
        reset(cid)
        print("Reset: signals and triage verdicts cleared (records kept).")
    if not args.show:
        analyse(cid)
    show(cid, args.show or 12)


if __name__ == "__main__":
    main()
