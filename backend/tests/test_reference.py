"""Reference fields: extra imported columns kept as is (write-once), shown everywhere, never edited by review."""
import io
from pathlib import Path

import pandas as pd
import pytest

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


def _login(client, H, name, role):
    client.post("/api/users", json={"username": name, "password": "secret123", "role": role}, headers=H)
    tok = client.post("/api/auth/login", data={"username": name, "password": "secret123"}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def _xlsx(rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False)
    return buf.getvalue()


def _import(client, H, data, name="results.xlsx", keep=None, replace=False):
    p = client.post("/api/imports/preview", files={"file": (name, data)}, headers=H)
    assert p.status_code == 200, p.text
    p = p.json()
    cols = keep(p["reference"]) if keep else p["reference"]
    r = client.post("/api/imports/commit", json={"token": p["token"], "filename": name, "mapping": p["mapping"],
                                                 "auto_process": False, "reference_columns": cols,
                                                 "replace_reference": replace}, headers=H)
    return p, r


@pytest.fixture(scope="module")
def pids(client, admin_headers):
    H = admin_headers
    if not client.get("/api/ideas", headers=H).json():
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
    ideas = sorted(client.get("/api/ideas", headers=H).json(), key=lambda i: i["project_id"])
    return [i["project_id"] for i in ideas[:4]]


def test_results_sheet_kept_as_is(client, admin_headers, pids):
    H = admin_headers
    before = {i["project_id"]: i for i in client.get("/api/ideas", headers=H).json()}
    rows = [{"Project ID": pid, "Vendor Score": str(70 + k), "Vendor Comment": f"Solid plan {k}. Needs pilot data.",
             "Evaluator": f"panel-{k}"} for k, pid in enumerate(pids)]
    rows[3]["Vendor Score"] = ""  # empty cells stay empty
    p, r = _import(client, H, _xlsx(rows))
    # a sheet that only adds columns to existing ideas needs no problem statement
    assert not [i for i in p["issues"] if i["level"] == "error"], p["issues"]
    assert p["existing_rows"] == 4
    sug = {c["header"]: c for c in p["reference"]}
    assert sug["Vendor Score"]["kind"] == "number" and sug["Vendor Score"]["keep"]
    assert sug["Evaluator"]["kind"] == "text"
    assert r.status_code == 200, r.text
    ref = r.json()["reference"]
    assert ref["filled"] == 11 and ref["kept"] == 0

    fields = {f["label"]: f for f in client.get("/api/reference-fields", headers=H).json()["fields"]}
    assert {"Vendor Score", "Vendor Comment", "Evaluator"} <= set(fields)
    score_key = f"ref_{fields['Vendor Score']['key']}"
    rows_now = {i["project_id"]: i for i in client.get("/api/ideas", headers=H).json()}
    assert rows_now[pids[0]][score_key] == 70 and rows_now[pids[3]][score_key] is None
    # the original submission is untouched
    for pid in pids:
        assert rows_now[pid]["problem_statement"] == before[pid]["problem_statement"]
    d = client.get(f"/api/ideas/{rows_now[pids[1]]['id']}", headers=H).json()
    vals = {x["label"]: x for x in d["reference"]}
    assert vals["Vendor Comment"]["value"] == "Solid plan 1. Needs pilot data."
    assert vals["Vendor Comment"]["source"]["file"] == "results.xlsx"
    assert "Vendor Comment" not in d["extra_columns"]


def test_write_once_and_admin_replace(client, admin_headers, pids):
    H = admin_headers
    R = _login(client, H, "ref_reviewer", "reviewer")
    rows = [{"Project ID": pids[0], "Vendor Score": "99", "Evaluator": "someone else"},
            {"Project ID": pids[3], "Vendor Score": "55"}]
    _, r = _import(client, R, _xlsx(rows), name="second.xlsx")
    ref = r.json()["reference"]
    assert ref["kept"] == 2 and ref["filled"] == 1 and ref["replaced"] == 0
    assert {c["in_file"] for c in ref["conflicts"]} == {"99", "someone else"}
    key = {f["label"]: f["key"] for f in client.get("/api/reference-fields", headers=H).json()["fields"]}["Vendor Score"]
    by = {i["project_id"]: i for i in client.get("/api/ideas", headers=H).json()}
    assert by[pids[0]][f"ref_{key}"] == 70 and by[pids[3]][f"ref_{key}"] == 55

    # only an admin may replace, and every replacement is audited
    _, r = _import(client, R, _xlsx(rows[:1]), name="third.xlsx", replace=True)
    assert r.status_code == 403
    _, r = _import(client, H, _xlsx(rows[:1]), name="fix.xlsx", replace=True)
    assert r.json()["reference"]["replaced"] == 2
    by = {i["project_id"]: i for i in client.get("/api/ideas", headers=H).json()}
    assert by[pids[0]][f"ref_{key}"] == 99
    audit = client.get("/api/audit", headers=H).json()
    assert any(a["action"] == "reference.replace" for a in audit)


def test_visibility_blind_and_admin_only(client, admin_headers, pids):
    H = admin_headers
    R = _login(client, H, "ref_reviewer", "reviewer")
    fields = {f["label"]: f for f in client.get("/api/reference-fields", headers=H).json()["fields"]}
    ev, cm = fields["Evaluator"], fields["Vendor Comment"]
    # values cannot be edited, only how a field is shown
    assert client.patch(f"/api/reference-fields/{ev['id']}", json={"hide_blind": True}, headers=R).status_code == 200
    assert client.patch(f"/api/reference-fields/{cm['id']}", json={"admin_only": True}, headers=R).status_code == 403
    assert client.patch(f"/api/reference-fields/{cm['id']}", json={"admin_only": True}, headers=H).status_code == 200
    client.put("/api/settings", json={"blind_mode": True}, headers=H)
    try:
        row = next(i for i in client.get("/api/ideas", headers=R).json() if i["project_id"] == pids[1])
        assert row[f"ref_{ev['key']}"] == "•••"
        assert f"ref_{cm['key']}" not in row
        assert "Vendor Comment" not in {f["label"] for f in client.get("/api/reference-fields", headers=R).json()["fields"]}
        admin_row = next(i for i in client.get("/api/ideas", headers=H).json() if i["project_id"] == pids[1])
        assert admin_row[f"ref_{ev['key']}"] == "panel-1" and admin_row[f"ref_{cm['key']}"].startswith("Solid plan")
    finally:
        client.put("/api/settings", json={"blind_mode": False}, headers=H)
        client.patch(f"/api/reference-fields/{cm['id']}", json={"admin_only": False}, headers=H)


def test_export_and_ai_opt_in(client, admin_headers, pids):
    H = admin_headers
    x = client.get("/api/export/ideas.xlsx", headers=H)
    df = pd.read_excel(io.BytesIO(x.content), sheet_name="Ideas", dtype=str)
    assert "Vendor Comment (reference)" in df.columns
    row = df[df["Project ID"] == pids[1]].iloc[0]
    assert row["Vendor Comment (reference)"] == "Solid plan 1. Needs pilot data."

    from app.db import SessionLocal
    from app.models import Idea
    from app.services import reference
    with SessionLocal() as db:
        idea = db.query(Idea).filter(Idea.project_id == pids[1]).one()
        assert reference.ai_text(db, idea) == ""  # nothing goes to the AI unless chosen
    f = {f["label"]: f for f in client.get("/api/reference-fields", headers=H).json()["fields"]}["Vendor Score"]
    client.patch(f"/api/reference-fields/{f['id']}", json={"show_ai": True}, headers=H)
    with SessionLocal() as db:
        idea = db.query(Idea).filter(Idea.project_id == pids[1]).one()
        assert "Vendor Score: 71" in reference.ai_text(db, idea)
    client.patch(f"/api/reference-fields/{f['id']}", json={"show_ai": False}, headers=H)


def test_earlier_columns_backfill(client, admin_headers, pids):
    H = admin_headers
    from app.db import SessionLocal
    from app.models import Idea
    with SessionLocal() as db:  # an idea imported before reference fields existed
        idea = db.query(Idea).filter(Idea.project_id == pids[2]).one()
        idea.raw_json = {**(idea.raw_json or {}), "extra_columns": {"Old Grade": "B+"}}
        db.commit()
    earlier = {c["header"]: c["ideas"] for c in client.get("/api/reference-fields", headers=H).json()["earlier_columns"]}
    assert earlier.get("Old Grade") == 1
    r = client.post("/api/reference-fields", json={"source_header": "Old Grade", "label": "Old grade"}, headers=H)
    assert r.status_code == 200 and r.json()["backfilled"] == 1
    row = next(i for i in client.get("/api/ideas", headers=H).json() if i["project_id"] == pids[2])
    assert row[f"ref_{r.json()['key']}"] == "B+"
    # deleting a field needs the typed confirmation and an admin
    assert client.post(f"/api/reference-fields/{r.json()['id']}/delete", json={"confirm": "yes"}, headers=H).status_code == 400
    assert client.post(f"/api/reference-fields/{r.json()['id']}/delete", json={"confirm": "DELETE Old grade"},
                       headers=H).json()["ideas"] == 1


def test_new_ideas_still_need_problem_statement(client, admin_headers):
    H = admin_headers
    p, r = _import(client, H, _xlsx([{"Project ID": "BRAND-NEW-1", "Vendor Score": "50"}]), name="new.xlsx")
    assert any(i["level"] == "error" for i in p["issues"])
    assert r.status_code == 400
