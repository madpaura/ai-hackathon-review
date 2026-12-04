"""External reviews: scores for the same projects from another review system.

Flow: upload a spreadsheet -> map its columns to portal fields -> check how rows match ideas and how
values are normalised -> save as a source. A saved source behaves like a scoring run (id = -source_id)
so it can be compared with live scores, trial runs and the panel.

Normalisation
- overall score -> 0-100 using the source's scale (min..max); a rank column alone is turned into a score
- criterion scores -> 1-10 (the portal's rubric scale)
- recommendation / decision text -> SHORTLIST | CONSIDER | REJECT (editable per distinct value)
"""
from __future__ import annotations

import difflib
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ExternalScore, ExternalSource, Idea
from . import fields as form_fields, prompts
from .ingest import norm, read_table

RECS = ("SHORTLIST", "CONSIDER", "REJECT")

# field -> (label, group, aliases). Aliases are normalised headers; a trailing '*' matches a prefix.
BASE_FIELDS: dict[str, tuple[str, str, list[str]]] = {
    "project_id": ("Project ID", "match", ["projectid", "ideaid", "id", "projectcode", "submissionid", "refid", "ref", "refno", "referenceno", "code", "key",
                                           "reference", "ticketid", "entryid"]),
    "title": ("Idea title", "match", ["title", "ideatitle", "projecttitle", "ideaname", "projectname", "name"]),
    "submitter_email": ("Submitter email", "match", ["email", "emailid", "emailaddress", "submitteremail",
                                                     "employeeemail", "mail"]),
    "employee_id": ("Employee ID", "match", ["employeeid", "empid", "employeeno", "submitterid"]),
    "problem_statement": ("Problem statement / description", "match",
                          ["problemstatement", "problem", "description", "ideadescription", "summary*"]),
    "score": ("Overall score", "value", ["score", "overallscore", "aiscore", "totalscore", "finalscore",
                                         "weightedscore", "overall", "total", "rating", "points", "score*"]),
    "rank": ("Rank", "value", ["rank", "ranking", "position", "rank*"]),
    "recommendation": ("Recommendation / decision", "value",
                       ["recommendation", "decision", "verdict", "outcome", "result", "shortlisted", "approvereject",
                        "selection", "status", "airecommendation", "recommendation*", "decision*"]),
    "reviewer": ("Reviewer / model", "value", ["reviewer", "reviewedby", "evaluator", "judge", "model", "assessor"]),
    "comment": ("Comment / rationale", "value", ["comment", "comments", "rationale", "reason", "feedback", "remarks",
                                                 "justification", "notes", "explanation", "comment*"]),
}
MATCH_ORDER = ("project_id", "submitter_email", "employee_id", "title", "problem_statement")
_REJECT = re.compile(r"\b(reject\w*|no|declin\w*|fail\w*|drop\w*|not|disqualif\w*|weak|discard\w*|deny|denied|"
                     r"unsuitable|low)\b")
_CONSIDER = re.compile(r"\b(consider|maybe|hold|borderline|wait\w*|review|neutral|average|medium|moderate|"
                       r"tbd|pending|possibl\w*|revisit)\b")
_SHORT = re.compile(r"\b(shortlist\w*|select\w*|approv\w*|accept\w*|yes|go|pass\w*|advance\w*|recommend\w*|"
                    r"strong|finalist|winner|qualif\w*|top|high|proceed|y)\b")
_NUM = re.compile(r"-?\d+(?:\.\d+)?")


class ExternalError(ValueError):
    pass


# ---------------- fields & mapping ----------------
def fields(db: Session) -> dict[str, dict]:
    out = {k: {"label": v[0], "group": v[1]} for k, v in BASE_FIELDS.items()}
    for c in prompts.criteria(db, 1):
        out[f"crit:{c.key}"] = {"label": c.name, "group": "criteria"}
    return out


def _aliases(db: Session) -> dict[str, list[str]]:
    al = {k: v[2] for k, v in BASE_FIELDS.items()}
    for c in prompts.criteria(db, 1):
        words = [w for w in re.split(r"\W+", c.name.lower()) if len(w) > 3]
        # "Business Impact" also answers to "Impact", "Impact score", "Business"
        al[f"crit:{c.key}"] = [norm(c.key), norm(c.name)] + words + [w + "*" for w in words]
    return al


def suggest_mapping(db: Session, headers: list[str]) -> dict[str, str | None]:
    al = _aliases(db)
    mapping: dict[str, str | None] = {f: None for f in al}
    used: set[str] = set()
    normed = {h: norm(h) for h in headers}
    for exact in (True, False):
        for f, aliases in al.items():
            if mapping[f]:
                continue
            for a in aliases:
                hit = next((h for h, n in normed.items() if h not in used and
                            ((n == a.rstrip("*")) if exact else (a.endswith("*") and n.startswith(a[:-1])))), None)
                if hit:
                    mapping[f] = hit
                    used.add(hit)
                    break
    # last resort for the overall score: the only remaining header that ends in "score"/"rating" ("Vendor Score")
    if not mapping.get("score"):
        tail = [h for h, n in normed.items() if h not in used and n.endswith(("score", "rating"))]
        if len(tail) == 1:
            mapping["score"] = tail[0]
    # a bare "name" header is more often the submitter than the idea; only use it when nothing else matches
    if mapping.get("title") and norm(mapping["title"]) == "name" and (mapping.get("project_id") or mapping.get("submitter_email")):
        mapping["title"] = None
    return mapping


def previous_mapping(db: Session, headers: list[str]) -> tuple[dict | None, dict | None, str]:
    """Mapping and options of the latest source that had exactly these headers (a re-export of the same system)."""
    for s in db.scalars(select(ExternalSource).order_by(ExternalSource.id.desc())):
        if sorted(s.headers or []) == sorted(headers):
            return dict(s.mapping or {}), dict(s.options or {}), s.name
    return None, None, ""


# ---------------- value parsing ----------------
_FRAC = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*$")  # "7/10"


def parse_num(v) -> float | None:
    """The number in a cell: "85%" -> 85, "7/10" -> 7, "7,5" -> 7.5, "1,250" -> 1250."""
    s = str(v or "").strip()
    if re.fullmatch(r"-?\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    s = s.replace(",", "")
    m = _NUM.search(s) if s else None
    return float(m.group()) if m else None


def fraction(v) -> float | None:
    """"7/10" -> 0.7; None when the cell is not a fraction."""
    m = _FRAC.match(str(v or ""))
    return float(m.group(1)) / float(m.group(2)) if m and float(m.group(2)) > 0 else None


def _scale_hint(v) -> list[float]:
    m = _FRAC.match(str(v or ""))
    if m:
        return [float(m.group(2))]
    x = parse_num(v)
    return [] if x is None else [x]


def detect_scale(vals: list[float]) -> tuple[float, float]:
    if not vals:
        return 0.0, 100.0
    hi = max(vals)
    for top in (1, 5, 10, 100):
        if hi <= top:
            return 0.0, float(top)
    return 0.0, float(hi)


def guess_rec(raw: str) -> str:
    s = str(raw or "").strip().lower().replace("_", " ").replace("-", " ")
    if not s:
        return ""
    if s in ("1", "true"):
        return "SHORTLIST"
    if s in ("0", "false", "n"):
        return "REJECT"
    if _REJECT.search(s):
        return "REJECT"
    if _CONSIDER.search(s):
        return "CONSIDER"
    if _SHORT.search(s):
        return "SHORTLIST"
    return ""


def _scale(x: float | None, lo: float, hi: float, out_lo: float, out_hi: float) -> float | None:
    if x is None or hi == lo:
        return None
    return round(max(out_lo, min(out_hi, out_lo + (x - lo) / (hi - lo) * (out_hi - out_lo))), 2)


# ---------------- matching ----------------
def _ntext(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", str(s or "").lower())).strip()


class Matcher:
    def __init__(self, db: Session):
        self.ideas = list(db.scalars(select(Idea)))
        self.pid: dict[str, int] = {}
        self.pid_num: dict[str, list[int]] = defaultdict(list)
        self.email: dict[str, list[int]] = defaultdict(list)
        self.emp: dict[str, list[int]] = defaultdict(list)
        self.title: dict[str, list[int]] = defaultdict(list)
        self.ps: dict[str, int] = {}
        for i in self.ideas:
            self.pid[norm(i.project_id)] = i.id
            m = re.search(r"(\d+)$", i.project_id or "")
            if m:
                self.pid_num[m.group(1).lstrip("0") or "0"].append(i.id)
            if i.submitter_email:
                self.email[i.submitter_email.strip().lower()].append(i.id)
            if i.employee_id:
                self.emp[norm(i.employee_id)].append(i.id)
            for t in {i.title, i.ai_title}:
                if t and _ntext(t):
                    self.title[_ntext(t)].append(i.id)
            if ps := form_fields.primary_text(i):
                self.ps[_ntext(ps)[:300]] = i.id
        self.titles = list(self.title)
        self.pss = list(self.ps)

    def match(self, row: dict[str, str]) -> tuple[int | None, str]:
        pid = row.get("project_id", "").strip()
        if pid:
            if norm(pid) in self.pid:
                return self.pid[norm(pid)], "project_id"
            m = re.search(r"(\d+)$", pid)
            hits = self.pid_num.get((m.group(1).lstrip("0") or "0") if m else "", [])
            if len(hits) == 1:
                return hits[0], "project_id (number)"
        title = _ntext(row.get("title", ""))
        for f, index in (("submitter_email", self.email), ("employee_id", self.emp)):
            v = row.get(f, "").strip()
            key = v.lower() if f == "submitter_email" else norm(v)
            hits = index.get(key, []) if v else []
            if len(hits) == 1:
                return hits[0], f
            if len(hits) > 1 and title:  # same person, several ideas: pick by title
                best = self._best_title(title, set(hits))
                if best:
                    return best, f"{f} + title"
        if title:
            hits = self.title.get(title, [])
            if len(hits) == 1:
                return hits[0], "title"
            close = difflib.get_close_matches(title, self.titles, n=2, cutoff=0.86)
            if close and len(self.title[close[0]]) == 1 and (len(close) == 1 or close[0] != close[1]):
                return self.title[close[0]][0], "title (similar)"
        ps = _ntext(row.get("problem_statement", ""))[:300]
        if len(ps) >= 30:
            if ps in self.ps:
                return self.ps[ps], "problem statement"
            close = difflib.get_close_matches(ps, self.pss, n=1, cutoff=0.8)
            if close:
                return self.ps[close[0]], "problem statement (similar)"
        return None, ""

    def _best_title(self, title: str, ids: set[int]) -> int | None:
        best, score = None, 0.0
        for i in self.ideas:
            if i.id in ids:
                r = max(difflib.SequenceMatcher(None, title, _ntext(t)).ratio() for t in (i.title, i.ai_title) if t) \
                    if (i.title or i.ai_title) else 0
                if r > score:
                    best, score = i.id, r
        return best if score >= 0.6 else None


# ---------------- check / build rows ----------------
def _rows(df: pd.DataFrame, mapping: dict[str, str | None]) -> list[dict[str, str]]:
    cols = {f: h for f, h in mapping.items() if h and h in df.columns}
    return [{f: str(r[h]).strip() for f, h in cols.items()} for _, r in df.iterrows()]


def _defaults(db: Session, rows: list[dict], options: dict | None) -> dict:
    o = dict(options or {})
    scores = [x for r in rows for x in _scale_hint(r.get("score"))]
    lo, hi = detect_scale(scores)
    o.setdefault("score_min", lo)
    o.setdefault("score_max", hi)
    crit_vals = [x for r in rows for k, v in r.items() if k.startswith("crit:") for x in _scale_hint(v)]
    clo, chi = detect_scale(crit_vals)
    # 1-5 and 1-10 rating scales are far more common than 0-5 / 0-10 when nothing is below 1
    o.setdefault("crit_min", 1.0 if chi in (5, 10) and crit_vals and min(crit_vals) >= 1 else clo)
    o.setdefault("crit_max", chi)
    o.setdefault("higher_is_better", True)
    seen = Counter(r.get("recommendation", "") for r in rows if r.get("recommendation", ""))
    rec_map = dict(o.get("rec_map") or {})
    for raw in seen:
        rec_map.setdefault(raw, guess_rec(raw))
    o["rec_map"] = {k: v for k, v in rec_map.items() if k in seen}
    return o


def build(db: Session, df: pd.DataFrame, mapping: dict[str, str | None], options: dict | None) -> tuple[list[dict], dict]:
    """Normalise and match every row. Returns (rows, options-with-defaults)."""
    rows = _rows(df, mapping)
    o = _defaults(db, rows, options)
    m = Matcher(db)
    lo, hi = float(o["score_min"]), float(o["score_max"])
    clo, chi = float(o["crit_min"]), float(o["crit_max"])
    flip = not o.get("higher_is_better", True)
    out = []
    raw_rows = df.to_dict(orient="records")
    for k, r in enumerate(rows):
        iid, how = m.match(r)
        raw_score = r.get("score", "")
        f = fraction(raw_score)
        s = round(max(0.0, min(100.0, f * 100)), 2) if f is not None else _scale(parse_num(raw_score), lo, hi, 0, 100)
        if s is not None and flip:
            s = round(100 - s, 2)
        rank = parse_num(r.get("rank"))
        crit = {}
        for f, v in r.items():
            if f.startswith("crit:"):
                fv = fraction(v)
                x = round(1 + 9 * max(0.0, min(1.0, fv)), 2) if fv is not None else _scale(parse_num(v), clo, chi, 1, 10)
                if x is not None:
                    crit[f[5:]] = round(11 - x, 2) if flip else x
        raw_rec = r.get("recommendation", "")
        key = next((r[f] for f in ("project_id", "title", "submitter_email", "employee_id", "problem_statement")
                    if r.get(f)), f"row {k + 2}")
        out.append({"row_no": k + 2, "idea_id": iid, "match_method": how, "key": key[:400],
                    "raw_score": raw_score[:80], "score": s, "rank": int(rank) if rank is not None else None,
                    "raw_recommendation": raw_rec[:200], "recommendation": o["rec_map"].get(raw_rec, ""),
                    "reviewer": r.get("reviewer", "")[:200], "comment": r.get("comment", ""), "criteria": crit,
                    "raw": {str(a): str(b) for a, b in raw_rows[k].items()}})
    # a rank column without scores becomes a score: rank 1 = 100, last = 0
    if not any(x["score"] is not None for x in out):
        ranks = [x["rank"] for x in out if x["rank"] is not None]
        if ranks:
            r_lo, r_hi = min(ranks), max(ranks)
            for x in out:
                if x["rank"] is not None:
                    x["score"] = 100.0 if r_hi == r_lo else round(100 * (r_hi - x["rank"]) / (r_hi - r_lo), 2)
            o["score_from_rank"] = True
    return out, o


def check(db: Session, path: Path, mapping: dict[str, str | None], options: dict | None) -> dict:
    df = read_table(path)
    rows, o = build(db, df, mapping, options)
    issues: list[dict] = []
    if not any(mapping.get(f) for f in MATCH_ORDER):
        issues.append({"level": "error", "message": "Map at least one column that identifies the project "
                                                    "(Project ID, title, email, employee ID or problem statement)"})
    has_value = any(mapping.get(f) for f in ("score", "rank", "recommendation")) or \
        any(mapping.get(f) for f in mapping if f.startswith("crit:"))
    if not has_value:
        issues.append({"level": "error", "message": "Map at least one value to compare: overall score, rank, "
                                                    "recommendation or a criterion score"})
    if mapping.get("score"):
        bad = [x["row_no"] for x in rows if x["raw_score"] and x["score"] is None]
        if bad:
            issues.append({"level": "warning", "message": f"{len(bad)} score cells are not numbers (rows "
                                                          f"{', '.join(map(str, bad[:8]))}{'…' if len(bad) > 8 else ''})"})
        out_of = [x["row_no"] for x in rows if fraction(x["raw_score"]) is None
                  and (v := parse_num(x["raw_score"])) is not None
                  and not float(o["score_min"]) <= v <= float(o["score_max"])]
        if out_of:
            issues.append({"level": "warning", "message": f"{len(out_of)} scores fall outside {o['score_min']:g}–"
                                                          f"{o['score_max']:g} and were clipped"})
    unmapped_recs = [k for k, v in o["rec_map"].items() if not v]
    if unmapped_recs:
        issues.append({"level": "warning", "message": f"{len(unmapped_recs)} recommendation values aren't "
                                                      "understood; pick what they mean below"})
    matched = [x for x in rows if x["idea_id"]]
    per_idea = Counter(x["idea_id"] for x in matched)
    multi = sum(1 for v in per_idea.values() if v > 1)
    if multi:
        issues.append({"level": "info", "message": f"{multi} ideas have more than one row (e.g. several reviewers); "
                                                   "their scores are averaged in comparisons"})
    n_ideas = db.scalar(select(func.count()).select_from(Idea)) or 0
    vals = [x["score"] for x in rows if x["score"] is not None]
    return {
        "rows": len(rows), "matched": len(matched), "unmatched": len(rows) - len(matched),
        "ideas_matched": len(per_idea), "ideas_total": n_ideas,
        "methods": dict(Counter(x["match_method"] for x in matched)),
        "unmatched_rows": [{"row_no": x["row_no"], "key": x["key"]} for x in rows if not x["idea_id"]][:50],
        "options": o,
        "score_stats": {"n": len(vals), "min": min(vals) if vals else None, "max": max(vals) if vals else None,
                        "mean": round(statistics.fmean(vals), 1) if vals else None},
        "rec_values": [{"raw": k, "n": n, "as": o["rec_map"].get(k, "")}
                       for k, n in Counter(x["raw_recommendation"] for x in rows if x["raw_recommendation"]).most_common(40)],
        "sample": [{k: x[k] for k in ("row_no", "key", "idea_id", "match_method", "raw_score", "score",
                                      "raw_recommendation", "recommendation", "criteria")} for x in rows[:10]],
        "issues": issues,
    }


def commit(db: Session, path: Path, *, name: str, kind: str, notes: str, filename: str,
           mapping: dict[str, str | None], options: dict | None, actor: str) -> ExternalSource:
    df = read_table(path)
    chk = check(db, path, mapping, options)
    errs = [i["message"] for i in chk["issues"] if i["level"] == "error"]
    if errs:
        raise ExternalError("; ".join(errs))
    rows, o = build(db, df, mapping, options)
    src = ExternalSource(name=name.strip()[:120] or Path(filename).stem[:120], kind=kind, notes=notes,
                         filename=filename[:400], headers=list(df.columns),
                         mapping={k: v for k, v in mapping.items() if v}, options=o, rows=len(rows), created_by=actor)
    db.add(src)
    db.flush()
    for x in rows:
        db.add(ExternalScore(source_id=src.id, **x))
    db.commit()
    return src


# ---------------- reading ----------------
def source_out(db: Session, s: ExternalSource) -> dict:
    rows = list(db.scalars(select(ExternalScore).where(ExternalScore.source_id == s.id)))
    matched = [r for r in rows if r.idea_id]
    vals = [r.score for r in rows if r.score is not None]
    return {"id": s.id, "run_id": -s.id, "name": s.name, "kind": s.kind, "notes": s.notes, "filename": s.filename,
            "mapping": s.mapping, "options": s.options, "rows": len(rows), "matched": len(matched),
            "ideas_matched": len({r.idea_id for r in matched}), "unmatched": len(rows) - len(matched),
            "has_score": bool(vals), "has_recommendation": any(r.recommendation for r in rows),
            "criteria": sorted({k for r in rows for k in (r.criteria or {})}),
            "mean": round(statistics.fmean(vals), 1) if vals else None,
            "created_by": s.created_by, "created_at": s.created_at.isoformat()}


def row_out(r: ExternalScore, idea: Idea | None, blind: bool) -> dict:
    return {"id": r.id, "row_no": r.row_no, "key": (idea.project_id if blind and idea else "(hidden)" if blind else r.key),
            "idea_id": r.idea_id, "project_id": idea.project_id if idea else "", "title": idea.title if idea else "",
            "match_method": r.match_method, "raw_score": r.raw_score, "score": r.score, "rank": r.rank,
            "raw_recommendation": r.raw_recommendation, "recommendation": r.recommendation,
            "reviewer": r.reviewer, "comment": r.comment, "criteria": r.criteria,
            "raw": {} if blind else r.raw}


def source_scores(db: Session, source_id: int) -> dict[int, dict]:
    """Per matched idea: the mean of its rows (the same shape as runs.run_scores)."""
    by: dict[int, list[ExternalScore]] = defaultdict(list)
    for r in db.scalars(select(ExternalScore).where(ExternalScore.source_id == source_id,
                                                    ExternalScore.idea_id.is_not(None))):
        by[r.idea_id].append(r)
    out = {}
    for iid, rs in by.items():
        vals = [r.score for r in rs if r.score is not None]
        recs = Counter(r.recommendation for r in rs if r.recommendation)
        crit: dict[str, list[float]] = defaultdict(list)
        for r in rs:
            for k, v in (r.criteria or {}).items():
                if isinstance(v, (int, float)):
                    crit[k].append(v)
        out[iid] = {"score": round(statistics.fmean(vals), 1) if vals else None,
                    "recommendation": recs.most_common(1)[0][0] if recs else "",
                    "scores": {k: round(statistics.fmean(v), 2) for k, v in crit.items()}, "n": len(rs)}
    return out


def for_idea(db: Session, idea_id: int) -> list[dict]:
    out = []
    for s in db.scalars(select(ExternalSource).order_by(ExternalSource.id)):
        rs = list(db.scalars(select(ExternalScore).where(ExternalScore.source_id == s.id,
                                                         ExternalScore.idea_id == idea_id)))
        if not rs:
            continue
        agg = source_scores(db, s.id).get(idea_id, {})
        out.append({"source_id": s.id, "name": s.name, "kind": s.kind, "score": agg.get("score"),
                    "recommendation": agg.get("recommendation", ""), "criteria": agg.get("scores", {}),
                    "rows": [{"reviewer": r.reviewer, "score": r.score, "raw_score": r.raw_score,
                              "recommendation": r.recommendation, "raw_recommendation": r.raw_recommendation,
                              "comment": r.comment} for r in rs]})
    return out


# ---------------- comparison extras ----------------
def _kappa(pairs: list[tuple[str, str]]) -> float | None:
    if len(pairs) < 3:
        return None
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return round((po - pe) / (1 - pe), 3) if pe < 1 else None


def compare_extras(db: Session, ours: dict[int, dict], theirs: dict[int, dict]) -> dict:
    from .runs import spearman  # noqa: PLC0415 — avoid a cycle at import time
    common = [k for k in theirs if k in ours]
    rec_pairs = [(ours[k]["recommendation"], theirs[k]["recommendation"]) for k in common
                 if ours[k].get("recommendation") in RECS and theirs[k].get("recommendation") in RECS]
    matrix = {a: {b: 0 for b in RECS} for a in RECS}
    for a, b in rec_pairs:
        matrix[a][b] += 1
    crit_rows = []
    for c in prompts.criteria(db, 1):
        ks = [k for k in common if isinstance(ours[k]["scores"].get(c.key), (int, float))
              and isinstance(theirs[k]["scores"].get(c.key), (int, float))]
        if not ks:
            continue
        x = [float(ours[k]["scores"][c.key]) for k in ks]
        y = [float(theirs[k]["scores"][c.key]) for k in ks]
        crit_rows.append({"key": c.key, "name": c.name, "n": len(ks), "spearman": spearman(x, y),
                          "ours_mean": round(statistics.fmean(x), 2), "theirs_mean": round(statistics.fmean(y), 2),
                          "mean_diff": round(statistics.fmean(b - a for a, b in zip(x, y)), 2),
                          "mean_abs_diff": round(statistics.fmean(abs(b - a) for a, b in zip(x, y)), 2)})
    themes: dict[str, list[float]] = defaultdict(list)
    labels = {i.id: i.cluster_label or "(no theme)" for i in db.scalars(select(Idea).where(Idea.id.in_(common)))}
    for k in common:
        if ours[k]["score"] is not None and theirs[k]["score"] is not None:
            themes[labels.get(k, "(no theme)")].append(theirs[k]["score"] - ours[k]["score"])
    by_theme = sorted(({"theme": t, "n": len(v), "mean_diff": round(statistics.fmean(v), 1),
                        "mean_abs_diff": round(statistics.fmean(abs(d) for d in v), 1)} for t, v in themes.items()),
                      key=lambda r: -abs(r["mean_diff"]))
    return {"rec_matrix": matrix, "rec_n": len(rec_pairs),
            "rec_agreement": round(sum(a == b for a, b in rec_pairs) / len(rec_pairs), 3) if rec_pairs else None,
            "kappa": _kappa(rec_pairs), "criteria": crit_rows, "by_theme": by_theme}
