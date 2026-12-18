"""Entry-form fields: admin-defined questions, with the built-in ones keeping the AI input exactly as before."""
import io

import pandas as pd

from .test_final_round import _ensure_ideas
from .test_reference import _login


# ---- the code before fields could be edited, kept here to prove nothing the AI reads has changed ----
_LEGACY_LABELS = [
    ("Project ID", "project_id"), ("Problem Statement", "problem_statement"),
    ("Business processes & users", "business_process"), ("Why critical now", "why_now"),
    ("Impact (Accuracy/Productivity/Cost/Speed/Quality)", "impact"),
    ("Already have vs will build", "have_vs_build"), ("Team", "team"), ("Group", "group"),
    ("Submitted category", "category"), ("Submitted keywords", "keywords"),
]


def _legacy_fields_text(i) -> str:
    return "\n\n".join(f"### {k}\n{v}" for k, v in {lbl: getattr(i, a) or "" for lbl, a in _LEGACY_LABELS}.items() if v)


def _legacy_idea_text(i) -> str:
    parts = [i.ai_title, i.ai_summary, i.problem_statement, i.business_process, i.impact,
             i.have_vs_build, " ".join(i.ai_keywords or []), i.keywords]
    return "\n".join(p for p in parts if p)


def _legacy_card(i) -> str:
    def cut(s, n):
        s = " ".join((s or "").split())
        return s if len(s) <= n else s[:n] + "…"
    parts = [f"Title: {cut(i.title, 160)}"]
    if i.ai_summary:
        parts.append(f"Summary: {cut(i.ai_summary, 700)}")
    parts.append(f"Problem: {cut(i.problem_statement, 600)}")
    if i.business_process:
        parts.append(f"Users & process: {cut(i.business_process, 300)}")
    kw = ", ".join((i.ai_keywords or [])[:10]) or i.keywords
    if kw:
        parts.append(f"Keywords: {cut(kw, 200)}")
    if i.category:
        parts.append(f"Category chosen by the team: {cut(i.category, 120)}")
    return "\n".join(parts)


def test_builtin_fields_keep_ai_input_identical(client, admin_headers):
    _ensure_ideas(client, admin_headers)
    from app.db import SessionLocal
    from app.models import Idea
    from app.services import analytics, phase1, taxonomy
    with SessionLocal() as db:
        ideas = list(db.query(Idea))
        assert ideas
        for i in ideas:
            assert phase1.fields_text(i) == _legacy_fields_text(i)
            assert analytics.idea_text(i) == _legacy_idea_text(i)
            assert taxonomy._idea_card(i) == _legacy_card(i)
    fl = client.get("/api/form/fields", headers=admin_headers).json()["fields"]
    assert [f["key"] for f in fl][:5] == ["problem_statement", "business_process", "why_now", "impact", "have_vs_build"]
    assert all(f["builtin"] for f in fl[:9]) and fl[0]["role"] == "problem" and fl[0]["filled"] > 0


def _xlsx(rows):
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False)
    return buf.getvalue()


def test_added_field_flows_everywhere(client, admin_headers):
    H = admin_headers
    _ensure_ideas(client, H)
    R = _login(client, H, "formrev", "reviewer")

    # only admins define the form; keys are checked
    body = {"label": "Data sources", "help": "Which systems hold the data?", "kind": "longtext", "hide_blind": True}
    assert client.post("/api/form/fields", json=body, headers=R).status_code == 403
    assert client.post("/api/form/fields", json={**body, "key": "impact"}, headers=H).status_code == 400
    assert client.post("/api/form/fields", json={**body, "key": "status"}, headers=H).status_code == 400
    assert client.post("/api/form/fields", json={"label": "Size", "kind": "choice"}, headers=H).status_code == 400
    f = client.post("/api/form/fields", json=body, headers=H).json()
    assert f["key"] == "data_sources" and f["data_key"] == "f_data_sources" and not f["builtin"]
    size = client.post("/api/form/fields", json={"label": "Team size", "kind": "choice", "options": ["1-3", "4-6", " 1-3 "],
                                                 "show_ai": False}, headers=H).json()
    assert size["options"] == ["1-3", "4-6"]

    # a role belongs to one field
    client.patch(f"/api/form/fields/{f['id']}", json={"role": "users"}, headers=H)
    roles = {x["key"]: x["role"] for x in client.get("/api/form/fields", headers=H).json()["fields"]}
    assert roles["data_sources"] == "users" and roles["business_process"] == ""
    client.patch(f"/api/form/fields/{f['id']}", json={"role": ""}, headers=H)
    bp = next(x for x in client.get("/api/form/fields", headers=H).json()["fields"] if x["key"] == "business_process")
    client.patch(f"/api/form/fields/{bp['id']}", json={"role": "users"}, headers=H)

    # import: the column is matched by its label and stored with the idea
    ideas = sorted(client.get("/api/ideas", headers=H).json(), key=lambda i: i["project_id"])[:2]
    rows = [{"Project ID": i["project_id"], "Data Sources": f"SAP and Jira exports {k}", "Team size": "4-6"}
            for k, i in enumerate(ideas)]
    p = client.post("/api/imports/preview", files={"file": ("extra.xlsx", _xlsx(rows))}, headers=H).json()
    assert p["mapping"]["data_sources"] == "Data Sources" and p["mapping"]["team_size"] == "Team size"
    assert p["fields"]["data_sources"] == "Data sources" and p["required"] == ["problem_statement"]
    r = client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
    assert r.status_code == 200, r.text
    first = ideas[0]
    row = next(x for x in client.get("/api/ideas", headers=H).json() if x["id"] == first["id"])
    assert row["f_data_sources"] == "SAP and Jira exports 0" and row["f_team_size"] == "4-6"
    assert row["problem_statement"] == first["problem_statement"]  # the update kept the submission
    d = client.get(f"/api/ideas/{first['id']}", headers=H).json()
    form = {x["key"]: x for x in d["form"]}
    assert form["data_sources"]["value"] == "SAP and Jira exports 0" and form["data_sources"]["label"] == "Data sources"

    # the AI reads added long-text questions shown to it, not the others
    from app.db import SessionLocal
    from app.models import Idea
    from app.services import analytics, phase1, taxonomy
    with SessionLocal() as db:
        i = db.get(Idea, first["id"])
        assert "### Data sources\nSAP and Jira exports 0" in phase1.fields_text(i)
        assert "4-6" not in phase1.fields_text(i)
        assert "SAP and Jira" in analytics.idea_text(i) and "Data sources: SAP" in taxonomy._idea_card(i)

    # blind review hides it from reviewers when set to hide
    client.put("/api/settings", json={"blind_mode": True}, headers=H)
    try:
        rr = next(x for x in client.get("/api/ideas", headers=R).json() if x["id"] == first["id"])
        assert rr["f_data_sources"] == "•••" and rr["f_team_size"] == "4-6"
        dd = {x["key"]: x for x in client.get(f"/api/ideas/{first['id']}", headers=R).json()["form"]}
        assert dd["data_sources"]["hidden"] and dd["data_sources"]["value"] == "•••"
    finally:
        client.put("/api/settings", json={"blind_mode": False}, headers=H)

    # emails can use it
    cat = client.get("/api/email/config", headers=H).json()["catalog"]
    assert any(g["group"] == "Entry form (added questions)" and {"key": "f_data_sources", "label": "Data sources"} in g["items"]
               for g in cat)
    pv = client.post("/api/email/preview", json={"idea_id": first["id"], "event": "SHORTLISTED",
                                                 "subject": "x", "body": "Data: {{f_data_sources}}"}, headers=H).json()
    assert "Data: SAP and Jira exports 0" in pv["body"] and "f_data_sources" not in pv["unknown"]

    # the Excel export has the column
    x = client.get("/api/export/ideas.xlsx", headers=H)
    assert x.status_code == 200
    df = pd.read_excel(io.BytesIO(x.content), sheet_name="Ideas")
    assert "Data sources" in df.columns and "Problem Statement" in df.columns

    # answers are never thrown away: a field with answers can only be switched off
    assert client.delete(f"/api/form/fields/{f['id']}", headers=H).status_code == 409
    assert client.patch(f"/api/form/fields/{f['id']}", json={"active": False}, headers=H).json()["active"] is False
    with SessionLocal() as db:
        assert "Data sources" not in phase1.fields_text(db.get(Idea, first["id"]))
    assert "f_data_sources" not in next(x for x in client.get("/api/ideas", headers=H).json() if x["id"] == first["id"])
    client.patch(f"/api/form/fields/{size['id']}", json={"active": False}, headers=H)

    # built-in fields can't be deleted or turned into other kinds
    assert client.delete(f"/api/form/fields/{bp['id']}", headers=H).status_code == 409
    assert client.patch(f"/api/form/fields/{bp['id']}", json={"kind": "number"}, headers=H).status_code == 400
    new = client.post("/api/form/fields", json={"label": "Unused"}, headers=H).json()
    assert client.delete(f"/api/form/fields/{new['id']}", headers=H).status_code == 200


def test_reorder_some_fields_keeps_the_others_in_place(client, admin_headers):
    H = admin_headers
    fl = client.get("/api/form/fields", headers=H).json()["fields"]
    ids = [f["id"] for f in fl]
    assert client.put("/api/form/fields/order", json={"ids": [ids[0], ids[0]]}, headers=H).status_code == 400
    assert client.put("/api/form/fields/order", json={"ids": [999999]}, headers=H).status_code == 400
    # swap the first two only: the rest stay where they were
    assert client.put("/api/form/fields/order", json={"ids": [ids[1], ids[0]]}, headers=H).status_code == 200
    assert [f["id"] for f in client.get("/api/form/fields", headers=H).json()["fields"]] == [ids[1], ids[0], *ids[2:]]
    assert client.put("/api/form/fields/order", json={"ids": ids}, headers=H).status_code == 200
    assert [f["id"] for f in client.get("/api/form/fields", headers=H).json()["fields"]] == ids
