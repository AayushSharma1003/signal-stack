"""Review step in the terminal: reject specific proposed sources, approve the rest, add manual sources.

  python -m scripts.curate --name "MeetUniversity" --reject 2 3 10 --approve-rest
  python -m scripts.curate --name "MeetUniversity" --add market "https://..." "Name" "Why it matters"
"""
import argparse

from signalstack.db import Company, Source, get_session, init_db
from signalstack.discovery import add_source, approve, set_status


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--reject", nargs="*", type=int, default=[])
    ap.add_argument("--approve-rest", action="store_true")
    ap.add_argument("--add", nargs=4, metavar=("CATEGORY", "URL", "NAME", "REASON"))
    args = ap.parse_args()
    init_db()
    with get_session() as s:
        c = s.query(Company).filter(Company.name == args.name).first()
        if not c:
            raise SystemExit("Company not found.")
        cid = c.id
        valid = {x.id for x in s.query(Source).filter(Source.company_id == cid)}
    for sid in args.reject:
        if sid in valid:
            set_status(sid, "rejected")
            print(f"Rejected #{sid}")
        else:
            print(f"#{sid} is not a source of {args.name}; skipped")
    if args.approve_rest:
        print(f"Approved {approve(cid)} sources.")
    if args.add:
        cat, url, name, reason = args.add
        print(f"Added #{add_source(cid, cat, url, name, reason)} ({cat}) {url}")
    with get_session() as s:
        rows = s.query(Source).filter(Source.company_id == cid, Source.status == "approved").all()
    by = {}
    for r in rows:
        by[r.category] = by.get(r.category, 0) + 1
    print(f"Approved now: {len(rows)} total {by}")


if __name__ == "__main__":
    main()
