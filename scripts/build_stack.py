"""Step 5 in the terminal: discover competitors + sources, review, approve.

  python -m scripts.build_stack --name "MeetUniversity"
  python -m scripts.build_stack --name "MeetUniversity" --show      (just print the current stack)
"""
import argparse

from signalstack.db import Company, Competitor, Source, get_session, init_db
from signalstack.discovery import approve, discover


def show(cid: int) -> None:
    with get_session() as s:
        comps = s.query(Competitor).filter(Competitor.company_id == cid).all()
        srcs = s.query(Source).filter(Source.company_id == cid).order_by(Source.category, Source.status).all()
    print("\nCOMPETITORS")
    for c in comps:
        print(f"  [{c.status}] {c.name} ({c.kind}) {c.website or ''}\n      why: {c.why_relevant}")
    for cat in ("customers", "competitors", "market", "internal"):
        rows = [x for x in srcs if x.category == cat]
        print(f"\n{cat.upper()}  ({sum(1 for x in rows if x.status == 'approved')} approved, "
              f"{sum(1 for x in rows if x.status == 'proposed')} proposed, {sum(1 for x in rows if x.status == 'rejected')} rejected)")
        for x in rows:
            print(f"  #{x.id} [{x.status}] {x.name}\n      {x.url}\n      reason: {x.reason}\n"
                  f"      specificity={x.specificity} recency={x.recency} credibility={x.credibility} ({x.credibility_tier})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()
    init_db()
    with get_session() as s:
        c = s.query(Company).filter(Company.name == args.name).first()
        if not c:
            raise SystemExit("Company not found. Run scripts.setup_company first.")
        cid = c.id
    if not args.show:
        discover(cid)
    show(cid)
    if not args.show:
        if input("\nApprove all proposed sources? [Y/n] ").strip().lower() in ("", "y", "yes"):
            print(f"Approved {approve(cid)} sources.")


if __name__ == "__main__":
    main()
