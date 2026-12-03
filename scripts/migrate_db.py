"""Copy the local SQLite database into the deployed Postgres database (Supabase).

  python -m scripts.migrate_db --target "postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres"

- Creates every table in the target (same schema as signalstack/db.py), then copies all rows table by table
  in foreign-key order, keeping ids so every Signal -> Record -> Source link stays intact.
- Refuses to run if the target already has companies, unless --wipe is given.
- Resets Postgres id sequences afterwards so new rows don't collide with copied ids.
- Uses unbounded VARCHAR on Postgres (SQLite never enforced the declared lengths).
- Strips NUL characters (Postgres rejects them in text; some crawled pages contain them).
"""
import argparse
import sys

from sqlalchemy import create_engine, func, insert, select, text

from signalstack.db import Base, Company, normalize_db_url, relax_string_lengths

CHUNK = 500


def _clean(v):
    if isinstance(v, str):
        return v.replace("\x00", "")
    if isinstance(v, list):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    return v


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="sqlite:///signalstack.db")
    ap.add_argument("--target", required=True, help="Postgres URL (use the Supabase *session pooler* URL)")
    ap.add_argument("--wipe", action="store_true", help="drop and recreate all tables in the target first")
    args = ap.parse_args()
    if not args.target.startswith("postgres"):
        sys.exit("--target must be a postgresql:// URL")

    src = create_engine(args.source)
    dst = create_engine(normalize_db_url(args.target), pool_pre_ping=True)

    relax_string_lengths()   # Postgres enforces VARCHAR(n); SQLite never did
    if args.wipe:
        Base.metadata.drop_all(dst)
    Base.metadata.create_all(dst)
    with dst.connect() as conn:
        n = conn.execute(select(func.count()).select_from(Company.__table__)).scalar()
    if n:
        sys.exit(f"Target already has {n} companies. Re-run with --wipe to replace everything.")

    with src.connect() as s_conn, dst.begin() as d_conn:
        src_cols = {}
        for table in Base.metadata.sorted_tables:
            have = {r[1] for r in s_conn.execute(text(f"PRAGMA table_info({table.name})"))}
            src_cols[table.name] = [c for c in table.columns if c.name in have]
        for table in Base.metadata.sorted_tables:
            cols = src_cols[table.name]
            if not cols:
                print(f"{table.name:<16} (missing in source, skipped)")
                continue
            order = [table.c.id] if "id" in table.c else []
            rows = s_conn.execute(select(*cols).order_by(*order)).mappings().all()
            for i in range(0, len(rows), CHUNK):
                batch = [{k: _clean(v) for k, v in r.items()} for r in rows[i:i + CHUNK]]
                d_conn.execute(insert(table), batch)
            print(f"{table.name:<16} {len(rows):>6} rows")
        for table in Base.metadata.sorted_tables:
            if "id" in table.c:
                d_conn.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table.name}), 0) + 1, false)"))
    print("Done. Point DATABASE_URL at the target in Streamlit secrets and GitHub Actions secrets.")


if __name__ == "__main__":
    main()
