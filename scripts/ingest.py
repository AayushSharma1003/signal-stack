"""Upload internal data (CSV / Excel / PDF / text) as internal records.

  python -m scripts.ingest --name "Mamaearth" --file samples/SAMPLE_support_tickets.csv
  python -m scripts.ingest --name "Mamaearth" --file data.csv --source 143 --real   (real data, not sample)
"""
import argparse
from pathlib import Path

from signalstack.db import Company, get_session, init_db
from signalstack.ingest import ingest_file


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--source", type=int, help="internal upload source id to attach the file to")
    ap.add_argument("--real", action="store_true", help="mark as real company data (default: labelled sample)")
    args = ap.parse_args()
    init_db()
    with get_session() as s:
        c = s.query(Company).filter(Company.name == args.name).first()
        if not c:
            raise SystemExit("Company not found.")
        cid = c.id
    p = Path(args.file)
    print(ingest_file(cid, p.name, p.read_bytes(), source_id=args.source, sample=not args.real))


if __name__ == "__main__":
    main()
