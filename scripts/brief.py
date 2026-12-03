"""Generate the Monday Morning Brief from the current ranked signals.

  python -m scripts.brief --name "MeetUniversity"
  python -m scripts.brief --name "MeetUniversity" --all     (include signals already reported in earlier briefs)
"""
import argparse

from signalstack.brief import generate_brief
from signalstack.db import Brief, Company, get_session, init_db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--all", action="store_true", help="re-report signals from earlier briefs (for testing)")
    args = ap.parse_args()
    init_db()
    with get_session() as s:
        c = s.query(Company).filter(Company.name == args.name).first()
        if not c:
            raise SystemExit("Company not found.")
        cid = c.id
        if args.all:  # forget which signals earlier briefs used, so they can be reported again
            for b in s.query(Brief).filter(Brief.company_id == cid):
                b.content_json = {**(b.content_json or {}), "signal_ids": []}
    bid = generate_brief(cid)
    with get_session() as s:
        print("\n" + s.get(Brief, bid).content_md[:3000] + "\n...\n(full report in the reports/ folder)")


if __name__ == "__main__":
    main()
