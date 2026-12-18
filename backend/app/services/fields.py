"""Entry-form fields: the questions a competition asks, defined by the admin.

The classic hackathon questions (problem statement, impact, …) are built-in fields whose answers stay in their
own Idea columns; any field an admin adds keeps its answers in Idea.answers. Everything that reads an idea's
submission (AI scoring, the idea page, the grid, imports, emails, the final round) goes through this module.

With the built-in fields unchanged, the text sent to the AI is exactly what it was before fields could be
edited, so stored scores and wikis stay current (their cache keys hash that text).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from ..models import FormField, Idea

KINDS = ("text", "longtext", "number", "choice", "multichoice", "yesno", "link", "date")
KIND_LIMIT = {"text": 300, "longtext": 10000, "number": 40, "choice": 200, "multichoice": 4000, "yesno": 10,
              "link": 2000, "date": 40}
OPTION_KINDS = ("choice", "multichoice")
YES_NO = ("Yes", "No")
MULTI_SEP = "; "  # a multiple-choice answer is stored as its options joined by this, in the options' order
SCOPES = ("entry", "update")
# What a field means, for the steps that need a particular answer (one field per role). Long-text fields without
# a role still reach the AI; roles only decide where an answer is also used:
#   problem: the idea's description (title fallback, theme cards, matching); users: theme cards;
#   impact/plan: the final round compares the final work with these promises; category/keywords: themes.
ROLES = ("problem", "users", "why", "impact", "plan", "category", "keywords")
ROLE_LABELS = {"problem": "Main description of the idea", "users": "Who it is for / which processes",
               "why": "Why it matters now", "impact": "Expected impact", "plan": "What exists vs what will be built",
               "category": "Category chosen by the team", "keywords": "Keywords from the team"}
MASK = "•••"
ANSWER_PREFIX = "f_"  # grid columns and email placeholders of added fields: f_<key>

# Columns the import fills that are not questions on the form (identity, bookkeeping)
CORE_IMPORT: dict[str, tuple[str, list[str]]] = {
    "employee_name": ("Employee Name", ["employeename", "name", "submittername", "submittedby"]),
    "employee_id": ("Employee ID", ["employeeid", "empid", "employeeno"]),
    "submitter_email": ("Submitter Email", ["email", "emailid", "emailaddress", "employeeemail", "submitteremail",
                                            "mail", "officialemail", "workemail"]),
    "team_name": ("Team (2nd column / Team Name)", ["team1", "teamname"]),
    "team_members": ("Team Members", ["teammembers", "members"]),
    "attachments_raw": ("Attachments", ["attachments", "attachment", "files", "documents"]),
    "submitted_decision": ("Approve/Reject", ["approvereject", "approval", "decision"]),
    "submitted_reason": ("Reason", ["reason", "decisionreason"]),
    "project_id": ("Project ID", ["projectid", "ideaid", "id"]),
    "entry_status": ("Entry Status", ["entrystatus", "status"]),
    "category_reasoning": ("Category Reasoning", ["categoryreasoning"]),
}

# The questions of the first hackathon. Labels and order are what the AI has always been shown.
CLASSIC: list[dict] = [
    {"key": "problem_statement", "label": "Problem Statement", "role": "problem", "required": True,
     "help": "What problem does your idea solve, and for whom?",
     "aliases": ["problemstatement", "problem", "idea", "ideadescription"]},
    {"key": "business_process", "label": "Business processes & users", "role": "users",
     "help": "Which business processes and users does it affect?",
     "aliases": ["whichbusinessprocesses*", "businessprocess*", "targetusers"]},
    {"key": "why_now", "label": "Why critical now", "role": "why", "help": "Why is this problem critical to solve now?",
     "aliases": ["whyisthisproblemcritical*", "whynow*"]},
    {"key": "impact", "label": "Impact (Accuracy/Productivity/Cost/Speed/Quality)", "role": "impact",
     "help": "What is the impact: accuracy, productivity, cost, speed or quality?",
     "aliases": ["whatistheimpact*", "impact*"]},
    {"key": "have_vs_build", "label": "Already have vs will build", "role": "plan",
     "help": "What do you already have, and what will you build?",
     "aliases": ["whatyoualreadyhave*", "alreadyhave*"]},
    {"key": "team", "label": "Team", "kind": "text", "hide_blind": True, "aliases": ["team"]},
    {"key": "group", "label": "Group", "kind": "text", "hide_blind": True, "aliases": ["group", "businessgroup", "bu"]},
    {"key": "category", "label": "Submitted category", "kind": "text", "role": "category", "aliases": ["category"]},
    {"key": "keywords", "label": "Submitted keywords", "kind": "text", "role": "keywords", "aliases": ["extractedkeywords", "keywords"]},
]
BUILTIN_COLUMNS = {c["key"] for c in CLASSIC}


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    help: str = ""
    kind: str = "longtext"
    options: tuple = ()
    required: bool = False
    max_len: int = 0
    idea_column: str = ""
    role: str = ""
    show_ai: bool = True
    hide_blind: bool = False
    show_in_list: bool = False
    aliases: tuple = ()
    order: int = 0
    active: bool = True
    scope: str = "entry"
    id: int | None = None

    @property
    def builtin(self) -> bool:
        return bool(self.idea_column)

    @property
    def data_key(self) -> str:
        """The key of this field in grid rows and email placeholders."""
        return self.idea_column or ANSWER_PREFIX + self.key

    @property
    def limit(self) -> int:
        return self.max_len or KIND_LIMIT.get(self.kind, 10000)


def _classic_defs() -> list[FieldDef]:
    return [FieldDef(key=c["key"], label=c["label"], help=c.get("help", ""), kind=c.get("kind", "longtext"),
                     required=c.get("required", False), idea_column=c["key"], role=c.get("role", ""),
                     hide_blind=c.get("hide_blind", False), show_in_list=c.get("show_in_list", False),
                     aliases=tuple(c.get("aliases", [])), order=i + 1) for i, c in enumerate(CLASSIC)]


def _from_row(f: FormField) -> FieldDef:
    return FieldDef(key=f.key, label=f.label, help=f.help or "", kind=f.kind, options=tuple(f.options or []),
                    required=bool(f.required), max_len=f.max_len or 0, idea_column=f.idea_column or "",
                    role=f.role or "", show_ai=bool(f.show_ai), hide_blind=bool(f.hide_blind),
                    show_in_list=bool(f.show_in_list), aliases=tuple(f.aliases or []), order=f.order or 0,
                    active=bool(f.active), scope=f.scope or "entry", id=f.id)


def seed(db: Session) -> None:
    """Create the built-in fields on a new database (or one from before fields could be edited)."""
    if db.scalar(select(FormField.id).limit(1)) is not None:
        return
    for d in _classic_defs():
        db.add(FormField(key=d.key, label=d.label, help=d.help, kind=d.kind, required=d.required,
                         idea_column=d.idea_column, role=d.role, show_ai=d.show_ai, hide_blind=d.hide_blind,
                         show_in_list=d.show_in_list, aliases=list(d.aliases), order=d.order))
    db.commit()


def all_defs(db: Session | None) -> list[FieldDef]:
    """Every field, active or not, in form order. Cached on the session; call invalidate() after changes."""
    if db is None:
        return _classic_defs()
    cached = db.info.get("form_fields")
    if cached is None:
        rows = list(db.scalars(select(FormField).order_by(FormField.order, FormField.id)))
        cached = [_from_row(f) for f in rows] if rows else _classic_defs()
        db.info["form_fields"] = cached
    return cached


def invalidate(db: Session) -> None:
    db.info.pop("form_fields", None)


def active(db: Session | None) -> list[FieldDef]:
    return [f for f in all_defs(db) if f.active]


def entry(db: Session | None) -> list[FieldDef]:
    """Active questions of the entry form: what imports fill and the AI reads (no idea-update questions)."""
    return [f for f in active(db) if f.scope == "entry"]


def update_questions(db: Session | None) -> list[FieldDef]:
    """Active questions asked only on the teams' idea-update page."""
    return [f for f in active(db) if f.scope == "update"]


def for_idea(idea: Idea) -> list[FieldDef]:
    """Every active question with answers on an idea, update questions included (grid, idea page, export)."""
    return active(object_session(idea))


def entry_for_idea(idea: Idea) -> list[FieldDef]:
    return entry(object_session(idea))


# ---------------- values ----------------
def value(idea: Idea, f: FieldDef) -> str:
    if f.idea_column:
        return getattr(idea, f.idea_column, "") or ""
    v = (idea.answers or {}).get(f.key)
    return "" if v is None else str(v)


def set_value(idea: Idea, f: FieldDef, v) -> None:
    v = "" if v is None else str(v)
    if f.idea_column:
        setattr(idea, f.idea_column, v)
    else:
        idea.answers = {**(idea.answers or {}), f.key: v}


def ai_pairs(idea: Idea, fields: list[FieldDef] | None = None) -> list[tuple[str, str]]:
    """(label, value) in the order the AI sees them: the Project ID, then each field shown to the AI."""
    fields = entry_for_idea(idea) if fields is None else fields
    return [("Project ID", idea.project_id or "")] + [(f.label, value(idea, f)) for f in fields
                                                     if f.show_ai and f.scope == "entry"]


def by_role(idea: Idea, role: str) -> str:
    f = next((f for f in entry_for_idea(idea) if f.role == role), None)
    return value(idea, f) if f else ""


def unroled_long(idea: Idea) -> list[tuple[str, str]]:
    """(label, answer) of long-text fields shown to the AI that have no role (questions an admin added)."""
    return [(f.label, v) for f in entry_for_idea(idea)
            if f.kind == "longtext" and f.show_ai and not f.role and (v := value(idea, f))]


def primary(fields: list[FieldDef]) -> FieldDef | None:
    """The field that describes the idea: the one marked as the problem, else the first required long text."""
    return (next((f for f in fields if f.role == "problem"), None)
            or next((f for f in fields if f.required and f.kind == "longtext"), None)
            or next((f for f in fields if f.kind == "longtext"), None))


def primary_text(idea: Idea) -> str:
    f = primary(entry_for_idea(idea))
    return value(idea, f) if f else ""


def row_values(idea: Idea, fields: list[FieldDef], blind: bool) -> dict:
    """Grid values: added fields as f_<key>; built-in ones are already in the row under their column name."""
    out = {}
    for f in fields:
        v = value(idea, f)
        out[f.data_key] = MASK if blind and f.hide_blind and v else v
    return out


def detail(idea: Idea, fields: list[FieldDef], blind: bool) -> list[dict]:
    out = []
    for f in fields:
        v = value(idea, f)
        hidden = blind and f.hide_blind and bool(v)
        out.append({"key": f.key, "data_key": f.data_key, "label": f.label, "kind": f.kind, "role": f.role,
                    "value": MASK if hidden else v, "hidden": hidden})
    return out


# ---------------- import ----------------
def import_fields(db: Session) -> dict[str, tuple[str, list[str]]]:
    """Spreadsheet targets: mapping key -> (label, aliases). Built-in fields use their column name as the key."""
    out = {k: CORE_IMPORT[k] for k in ("employee_name", "employee_id", "submitter_email")}
    for f in entry(db):
        out[f.key] = (f.label, list(f.aliases) or [norm(f.label)])
    out |= {k: v for k, v in CORE_IMPORT.items() if k not in out}
    return out


def norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


# ---------------- editing ----------------
RESERVED = set(CORE_IMPORT) | {"id", "title", "status", "tags", "answers", "project_id"}


def check_key(db: Session, key: str) -> str:
    key = re.sub(r"[^a-z0-9_]", "", key.lower())[:60]
    if not key or not key[0].isalpha():
        raise ValueError("The key must start with a letter and use only a-z, 0-9 and _")
    if key in RESERVED or key in BUILTIN_COLUMNS or hasattr(Idea, key):
        raise ValueError(f"'{key}' is reserved; choose another key")
    if any(f.key == key for f in all_defs(db)):
        raise ValueError(f"A field with key '{key}' already exists")
    return key


def slug(label: str, db: Session) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:50] or "field"
    if not base[0].isalpha():
        base = "q_" + base
    taken = {f.key for f in all_defs(db)} | RESERVED | BUILTIN_COLUMNS
    key, n = base, 2
    while key in taken or hasattr(Idea, key):
        key, n = f"{base}_{n}", n + 1
    return key


def out(f: FieldDef, filled: int | None = None) -> dict:
    return {"id": f.id, "key": f.key, "label": f.label, "help": f.help, "kind": f.kind, "options": list(f.options),
            "required": f.required, "max_len": f.max_len, "limit": f.limit, "builtin": f.builtin, "role": f.role,
            "show_ai": f.show_ai, "hide_blind": f.hide_blind, "show_in_list": f.show_in_list,
            "aliases": list(f.aliases), "order": f.order, "active": f.active, "data_key": f.data_key, "scope": f.scope,
            **({"filled": filled} if filled is not None else {})}
