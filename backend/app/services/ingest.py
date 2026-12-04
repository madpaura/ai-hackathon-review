"""XLSX/CSV import with header auto-mapping, validation and upsert by Project ID."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Attachment, Idea, ImportBatch, User
from ..state import transition
from . import fields, reference

# Import targets come from the entry form (services.fields): mapping key -> (label, aliases). Aliases are
# normalised (lowercase alnum); a trailing '*' means prefix match. Built-in questions keep their column name as key.
Spec = dict[str, tuple[str, list[str]]]


def import_spec(db: Session | None) -> Spec:
    return fields.import_fields(db)


def required_keys(db: Session | None) -> list[str]:
    return [f.key for f in fields.active(db) if f.required]


def _primary_key(db: Session | None) -> str | None:
    p = fields.primary(fields.active(db))
    return p.key if p else None


_FILE_REF = re.compile(r"^(https?://\S+|.+\.[A-Za-z0-9]{2,5})$")


def norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


def read_table(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm", ".xls"):
        df = pd.read_excel(path, dtype=str, keep_default_na=False)
    elif suffix in (".csv", ".txt"):
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding_errors="replace")
    else:
        raise ValueError(f"Unsupported file type {suffix}; use .xlsx or .csv")
    df.columns = [str(c).strip() for c in df.columns]
    df = df.loc[:, [c for c in df.columns if not c.lower().startswith("unnamed")]]
    return df[df.apply(lambda r: any(str(v).strip() for v in r), axis=1)].reset_index(drop=True)


def suggest_mapping(headers: list[str], spec: Spec | None = None) -> dict[str, str | None]:
    """Return {field: header or None}. Exact alias first, then prefix aliases."""
    spec = spec if spec is not None else import_spec(None)
    mapping: dict[str, str | None] = {f: None for f in spec}
    used: set[str] = set()
    normed = {h: norm(h) for h in headers}
    for exact_pass in (True, False):
        for field, (_, aliases) in spec.items():
            if mapping[field]:
                continue
            for h, n in normed.items():
                if h in used:
                    continue
                for a in aliases:
                    hit = (n == a.rstrip("*")) if exact_pass else (a.endswith("*") and n.startswith(a[:-1]))
                    if hit:
                        mapping[field] = h
                        used.add(h)
                        break
                if mapping[field]:
                    break
    return mapping


def split_attachments(cell: str) -> list[str]:
    """Split on ; | newline. Split on commas only if every piece looks like a file/URL."""
    out: list[str] = []
    for part in re.split(r"[;\n\r|]+", cell or ""):
        part = part.strip().strip('"').strip("'")
        if not part:
            continue
        pieces = [x.strip() for x in part.split(",") if x.strip()]
        if len(pieces) > 1 and all(_FILE_REF.match(x) for x in pieces):
            out.extend(pieces)
        else:
            out.append(part)
    return list(dict.fromkeys(out))


def guess_kind(name: str, phase: int = 1) -> str:
    ext = Path(name.split("?")[0]).suffix.lower()
    if ext in (".ppt", ".pptx", ".key", ".odp"):
        return "ppt"
    if ext in (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"):
        return "video"
    if ext in (".vtt", ".srt") or "transcript" in name.lower():
        return "transcript"
    if ext in (".zip", ".tar", ".gz", ".tgz") or name.endswith(".git"):
        return "code"
    return "doc"


def _auto_project_id(row: dict, primary: str | None = "problem_statement") -> str:
    basis = f"{row.get('employee_id', '')}|{row.get('employee_name', '')}|{row.get(primary or '', '')[:200]}"
    return "AUTO-" + hashlib.sha1(basis.encode()).hexdigest()[:8].upper()


def existing_ids(db: Session) -> set[str]:
    return set(db.scalars(select(Idea.project_id)))


def preview(db: Session, path: Path, existing: set[str] | None = None) -> dict:
    df = read_table(path)
    headers = list(df.columns)
    spec = import_spec(db)
    mapping = suggest_mapping(headers, spec)
    return {
        "rows": len(df),
        "headers": headers,
        "mapping": mapping,
        "fields": {k: v[0] for k, v in spec.items()},
        "required": required_keys(db),
        "primary": _primary_key(db),
        "unmapped_headers": [h for h in headers if h not in mapping.values()],
        "sample": df.head(5).to_dict(orient="records"),
        "issues": validate(db, df, mapping, existing),
        "existing_rows": sum(str(v).strip() in (existing or set()) for v in df[mapping["project_id"]])
        if mapping.get("project_id") else 0,
    }


def updates_only(df: pd.DataFrame, mapping: dict, existing: set[str] | None) -> bool:
    """Every row names an idea that is already in the system (e.g. a sheet of extra results)."""
    pid_col = mapping.get("project_id")
    if not existing or not pid_col or pid_col not in df.columns or not len(df):
        return False
    ids = [str(v).strip() for v in df[pid_col]]
    return all(i and i in existing for i in ids)


def validate(db: Session | None, df: pd.DataFrame, mapping: dict, existing: set[str] | None = None) -> list[dict]:
    issues: list[dict] = []
    spec = import_spec(db)
    only_updates = updates_only(df, mapping, existing)
    for f in required_keys(db):
        if not mapping.get(f):
            if only_updates:
                issues.append({"level": "info", "row": None, "message": f"Every row updates an existing idea; "
                               f"'{spec[f][0]}' is not in this file and stays unchanged"})
            else:
                issues.append({"level": "error", "row": None,
                               "message": f"No column mapped to required field '{spec[f][0]}'"
                                          + (" (needed because some rows are new ideas)" if existing else "")})
    pid_col = mapping.get("project_id")
    if pid_col:
        dup = df[pid_col][df[pid_col].str.strip() != ""].duplicated(keep=False)
        for i in df.index[dup.reindex(df.index, fill_value=False)]:
            issues.append({"level": "warning", "row": int(i) + 2,
                           "message": f"Duplicate Project ID '{df.at[i, pid_col]}' (last row wins)"})
    else:
        issues.append({"level": "warning", "row": None, "message": "No Project ID column; IDs will be generated"})
    pk = _primary_key(db)
    ps = mapping.get(pk) if pk else None
    if ps and ps in df.columns:
        for i, v in df[ps].items():
            if len(str(v).strip()) < 20:
                issues.append({"level": "warning", "row": int(i) + 2, "message": f"{spec[pk][0]} is empty or very short"})
    return issues


def commit(db: Session, path: Path, mapping: dict[str, str | None], actor: User,
           filename: str, ref_columns: list[dict] | None = None, replace_refs: bool = False,
           ref_stats: dict | None = None) -> ImportBatch:
    """Upsert ideas by Project ID. ref_columns: unmapped columns to keep as reference fields (write-once)."""
    df = read_table(path)
    spec = import_spec(db)
    mapping = {k: v for k, v in mapping.items() if k in spec}
    form = {f.key: f for f in fields.active(db)}
    submission_keys = set(required_keys(db)) or set(form)
    primary = _primary_key(db)
    issues = validate(db, df, mapping, existing_ids(db))
    if any(i["level"] == "error" for i in issues):
        raise ValueError("; ".join(i["message"] for i in issues if i["level"] == "error"))
    batch = ImportBatch(filename=filename, rows=len(df), mapping=mapping, issues=issues, created_by=actor.username)
    db.add(batch)
    db.flush()
    mapped_headers = {h for h in mapping.values() if h}
    ref_cols = reference.ensure_fields(db, [c for c in ref_columns or [] if c.get("header") in df.columns
                                            and c.get("header") not in mapped_headers], actor.username)
    stats = ref_stats if ref_stats is not None else reference.new_stats()
    for _, r in df.iterrows():
        row = {f: str(r[h]).strip() if h else "" for f, h in mapping.items()}
        pid = row.get("project_id") or _auto_project_id(row, primary)
        raw = {k: str(v) for k, v in r.items()}
        extra = {k: v for k, v in raw.items() if k not in mapped_headers and k not in ref_cols}
        idea = db.scalar(select(Idea).where(Idea.project_id == pid))
        is_new = idea is None
        if is_new:
            idea = Idea(project_id=pid, status="SUBMITTED")
            db.add(idea)
        for f in spec:
            if f == "project_id" or not mapping.get(f):
                continue
            if f in form:
                fields.set_value(idea, form[f], row[f])
            else:
                setattr(idea, f, row[f])
        if is_new or any(mapping.get(k) for k in submission_keys):
            idea.raw_json = {"row": raw, "extra_columns": extra}
            idea.import_batch_id = batch.id
        else:  # a sheet of extra columns for existing ideas: add to what was imported, keep the original batch
            old = idea.raw_json or {}
            idea.raw_json = {"row": {**(old.get("row") or {}), **raw},
                             "extra_columns": {**(old.get("extra_columns") or {}), **extra}}
        if ref_cols:
            reference.apply_row(idea, raw, ref_cols, batch, replace_refs, stats)
        db.flush()
        _sync_attachments(db, idea)
        if is_new:
            batch.created += 1
            transition(db, idea, "INGESTED", actor, f"Imported from {filename}")
        else:
            batch.updated += 1
    if stats["replaced"]:
        reference.log_replacements(db, actor.username, filename, stats)
    if ref_cols:
        batch.issues = list(batch.issues or []) + [{
            "level": "info", "row": None,
            "message": f"Reference fields: {stats['filled']} values filled, {stats['replaced']} replaced, "
                       f"{stats['kept']} kept (file had a different value)"}]
    db.commit()
    return batch


def _sync_attachments(db: Session, idea: Idea) -> None:
    existing = {a.source for a in idea.attachments if a.phase == 1}
    for src in split_attachments(idea.attachments_raw):
        if src not in existing:
            idea.attachments.append(Attachment(phase=1, kind=guess_kind(src), source=src,
                                               filename=Path(src.split("?")[0]).name[:400]))
