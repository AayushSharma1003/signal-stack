"""Run the monitoring crawler from the terminal.

  python -m scripts.crawl --name "MeetUniversity"
  python -m scripts.crawl --name "MeetUniversity" --sources 12 31      (only these source ids)
  python -m scripts.crawl --name "MeetUniversity" --records 20         (show the latest collected records)
"""
import argparse

from signalstack.crawler import crawl
from signalstack.db import Company, Record, Source, get_session, init_db


def show_records(cid: int, n: int) -> None:
    with get_session() as s:
        total = s.query(Record).filter(Record.company_id == cid).count()
        rows = (s.query(Record, Source.name).join(Source, Source.id == Record.source_id)
                .filter(Record.company_id == cid).order_by(Record.id.desc()).limit(n).all())
    print(f"\n{total} records stored. Latest {len(rows)}:")
    for r, sname in rows:
        date = r.published_at.date().isoformat() if r.published_at else "undated"
        dup = f" (same story as #{r.duplicate_of_id})" if r.duplicate_of_id else ""
        print(f"  #{r.id} [{r.category}/{r.kind}] {date} {r.publisher or ''}: {r.title[:100]}{dup}\n"
              f"      {r.url[:140]}\n      via: {sname[:80]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--sources", nargs="*", type=int)
    ap.add_argument("--records", type=int, default=0, help="only print the latest N records")
    args = ap.parse_args()
    init_db()
    with get_session() as s:
        c = s.query(Company).filter(Company.name == args.name).first()
        if not c:
            raise SystemExit("Company not found.")
        cid = c.id
    if args.records:
        show_records(cid, args.records)
        return
    crawl(cid, trigger="manual", source_ids=args.sources)
    show_records(cid, 15)


if __name__ == "__main__":
    main()
