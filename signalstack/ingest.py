"""Internal data uploads -> internal records (Signal Stack category "internal").

Accepts CSV, Excel, PDF and plain text. Tables are summarised deterministically with pandas (row counts,
date range, top values of categorical columns, numeric ranges, month-by-month counts), so every number
the analysis later quotes is traceable to the uploaded file. Documents are split into text chunks.

Sample/demo uploads are stored with is_sample_input=True and every record title starts with
"[SAMPLE DATA]", so the analysis and the brief can never present them as real company data.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from .db import Record, Source, get_session
from .textutil import clip, content_hash, normalize_url

Log = Callable[[str], None]
MAX_CHUNKS = 12
CHUNK_CHARS = 1800
MAX_TABLE_TEXT = 20000
SAMPLE_PREFIX = "[SAMPLE DATA] "


def _read_table(name: str, data: bytes) -> pd.DataFrame:
    if name.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(data))
    for enc in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return pd.read_csv(io.BytesIO(data), encoding=enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("Could not decode the CSV file.")


def _read_text(name: str, data: bytes) -> str:
    if name.lower().endswith(".pdf"):
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    return data.decode("utf-8", errors="replace")


def _date_column(df: pd.DataFrame) -> Optional[str]:
    for col in df.columns:
        if re.search(r"date|time|created|month|day", str(col), re.I):
            parsed = pd.to_datetime(df[col], errors="coerce", utc=True)
            if parsed.notna().mean() >= 0.8:
                df[col] = parsed
                return col
    return None


def summarise_table(df: pd.DataFrame) -> tuple[str, Optional[datetime]]:
    """Plain-text, fully deterministic summary of a table. Returns (summary, latest date in the data)."""
    df = df.dropna(how="all")
    lines = [f"Rows: {len(df)}. Columns: {', '.join(map(str, df.columns))}."]
    dcol = _date_column(df)
    latest = None
    if dcol:
        dmin, dmax = df[dcol].min(), df[dcol].max()
        latest = dmax.to_pydatetime() if pd.notna(dmax) else None
        lines.append(f"Date range ({dcol}): {dmin.date()} to {dmax.date()}.")
        per_month = df.groupby(df[dcol].dt.strftime("%Y-%m")).size()
        lines.append("Rows per month: " + ", ".join(f"{k}: {v}" for k, v in per_month.items()) + ".")
    for col in df.columns:
        if col == dcol:
            continue
        series = df[col].dropna()
        if series.empty:
            continue
        if pd.api.types.is_numeric_dtype(series):
            lines.append(f"{col}: mean {series.mean():.2f}, min {series.min():g}, max {series.max():g}.")
            if dcol and series.nunique() > 1:
                by_m = df.groupby(df[dcol].dt.strftime("%Y-%m"))[col].mean()
                lines.append(f"{col} mean per month: " + ", ".join(f"{k}: {v:.2f}" for k, v in by_m.items()) + ".")
        elif series.nunique() <= 25:
            top = series.astype(str).value_counts().head(8)
            lines.append(f"{col} (top values): " + ", ".join(f"{k} {v}" for k, v in top.items()) + ".")
            if dcol:
                last_m = df[dcol].dt.strftime("%Y-%m").max()
                recent = df[df[dcol].dt.strftime("%Y-%m") == last_m][col].astype(str).value_counts().head(3)
                lines.append(f"{col} in {last_m}: " + ", ".join(f"{k} {v}" for k, v in recent.items()) + ".")
    return "\n".join(lines), latest


def _chunks(text: str) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if len(cur) + len(p) > CHUNK_CHARS and cur:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out[:MAX_CHUNKS]


def _upload_source(company_id: int, filename: str, source_id: Optional[int]) -> int:
    with get_session() as s:
        if source_id:
            src = s.get(Source, source_id)
            if src and src.company_id == company_id and src.category == "internal":
                if src.status != "approved":
                    src.status, src.approved_at = "approved", datetime.now(timezone.utc)
                return src.id
        url = f"upload:{filename}"
        src = s.query(Source).filter(Source.company_id == company_id, Source.url == url).first()
        if src is None:
            src = Source(company_id=company_id, category="internal", name=f"Upload: {filename}", url=url,
                         source_type="upload", reason="Internal data uploaded by the founder.", specificity=1.0,
                         credibility=0.9, credibility_tier="internal (first-party data)", status="approved",
                         approved_at=datetime.now(timezone.utc), discovered_via="manual upload")
            s.add(src)
            s.flush()
        return src.id


def ingest_file(company_id: int, filename: str, data: bytes, source_id: Optional[int] = None,
                sample: bool = True, log: Log = print) -> dict:
    """Store an uploaded file as internal records. Returns {'source_id', 'new_records', 'duplicates'}."""
    filename = Path(filename).name
    sid = _upload_source(company_id, filename, source_id)
    prefix = SAMPLE_PREFIX if sample else ""
    now = datetime.now(timezone.utc)
    items: list[tuple[str, str, str, Optional[datetime]]] = []  # (title, snippet, content, published)

    if filename.lower().endswith((".csv", ".xlsx", ".xls")):
        df = _read_table(filename, data)
        summary, latest = summarise_table(df.copy())
        table_txt = df.head(200).to_csv(index=False)[:MAX_TABLE_TEXT]
        items.append((f"{prefix}{filename}: summary of {len(df)} rows", clip(summary, 1500),
                      f"{summary}\n\nFIRST ROWS:\n{table_txt}", latest))
    elif filename.lower().endswith((".pdf", ".txt", ".md")):
        text = _read_text(filename, data)
        parts = _chunks(text)
        if not parts:
            raise ValueError("No readable text in the file (scanned PDFs are not supported).")
        for i, part in enumerate(parts, 1):
            items.append((f"{prefix}{filename} (part {i}/{len(parts)})", clip(part, 600), part, None))
    else:
        raise ValueError("Unsupported file type. Use CSV, XLSX, PDF, TXT or MD.")

    new = dups = 0
    with get_session() as s:
        for i, (title, snippet, content, published) in enumerate(items, 1):
            url = f"https://internal.upload/{company_id}/{filename}#part{i}"
            chash = content_hash(content)
            url_norm = normalize_url(url) + f"#part{i}"
            if s.query(Record).filter(Record.company_id == company_id, Record.content_hash == chash).first():
                dups += 1
                continue
            s.add(Record(company_id=company_id, source_id=sid, category="internal", url=url, url_norm=url_norm,
                         title=title[:1000], publisher="Internal upload" + (" (sample)" if sample else ""),
                         snippet=snippet, content=content, content_hash=chash, published_at=published,
                         discovered_at=now, is_sample_input=sample, kind="upload"))
            new += 1
        src = s.get(Source, sid)
        src.last_checked_at, src.health = now, "ok"
        if new:
            src.last_new_item_at = now
    log(f"{filename}: {new} new internal record(s), {dups} duplicate(s) skipped"
        + (" — labelled as SAMPLE DATA" if sample else ""))
    return {"source_id": sid, "new_records": new, "duplicates": dups}
