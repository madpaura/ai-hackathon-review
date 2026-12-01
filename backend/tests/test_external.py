"""External reviews: import another system's scores, match rows to ideas, compare."""
import io
from pathlib import Path

import pandas as pd
import pytest

from app.services import external, jobs

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


@pytest.fixture(scope="module")
def ideas(client, admin_headers):
    H = admin_headers
    if not client.get("/api/ideas", headers=H).json():
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
    if not any(i["ai_score"] is not None for i in client.get("/api/ideas", headers=H).json()):
        assert jobs.run_inline("phase1_process", {"steps": ["fetch", "extract", "score"]}).status == "done"
    return sorted(client.get("/api/ideas", headers=H).json(), key=lambda i: i["project_id"])


def _xlsx(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    return buf.getvalue()


def _sheet(ideas):
    rows = []
    for k, i in enumerate(ideas):
        ref = i["project_id"] if k % 3 else i["project_id"].split("-")[-1]  # some refs carry only the number
        rows.append({"Ref": ref if k != 1 else "", "Idea Title": i["title"] if k == 1 else f"other name {k}",
                     "AI Score": f"{(k % 10) + 1}/10" if k % 4 == 0 else str((k % 10) + 1),
                     "Verdict": ["Selected", "Not selected", "Maybe", "Strong yes"][k % 4],
                     "Feasibility": str((k % 5) + 1), "Model": "vendor-gpt"})
    rows.append({"Ref": "NOPE-9999", "Idea Title": "nothing like this", "AI Score": "5", "Verdict": "Selected",
                 "Feasibility": "3", "Model": "vendor-gpt"})
    return pd.DataFrame(rows)


def test_import_match_and_compare(client, admin_headers, ideas):
    H = admin_headers
    data = _xlsx(_sheet(ideas))
    p = client.post("/api/external/preview", files={"file": ("vendor.xlsx", data)}, headers=H)
    assert p.status_code == 200, p.text
    p = p.json()
    m = p["mapping"]
    assert m["project_id"] == "Ref" and m["title"] == "Idea Title" and m["score"] == "AI Score"
    assert m["recommendation"] == "Verdict" and m["reviewer"] == "Model" and m["crit:feasibility"] == "Feasibility"

    chk = client.post("/api/external/check", json={"token": p["token"], "mapping": m}, headers=H).json()
    o = chk["options"]
    assert (o["score_min"], o["score_max"]) == (0, 10) and (o["crit_min"], o["crit_max"]) == (1, 5)
    assert o["rec_map"] == {"Selected": "SHORTLIST", "Not selected": "REJECT", "Maybe": "CONSIDER",
                            "Strong yes": "SHORTLIST"}
    assert chk["rows"] == len(ideas) + 1 and chk["matched"] == len(ideas) and chk["unmatched_rows"][0]["key"] == "NOPE-9999"
    assert chk["methods"].get("title") == 1 and chk["methods"].get("project_id (number)")
    assert not [i for i in chk["issues"] if i["level"] == "error"]

    # no identifying column -> error; nothing to compare -> error
    bad = client.post("/api/external/check", json={"token": p["token"], "mapping": {"score": "AI Score"}}, headers=H).json()
    assert any(i["level"] == "error" for i in bad["issues"])
    assert client.post("/api/external/commit", json={"token": p["token"], "mapping": {"project_id": "Ref"}},
                       headers=H).status_code == 400

    o["rec_map"]["Maybe"] = "REJECT"  # the admin overrides one value
    r = client.post("/api/external/commit", json={"token": p["token"], "mapping": m, "options": o, "name": "Vendor AI",
                                                  "kind": "ai", "filename": "vendor.xlsx"}, headers=H)
    assert r.status_code == 200, r.text
    src = r.json()
    assert src["matched"] == len(ideas) and src["unmatched"] == 1 and src["has_recommendation"]
    assert src["criteria"] == ["feasibility"]
    sid = src["id"]

    det = client.get(f"/api/external/{sid}", headers=H).json()
    first = next(x for x in det["rows_detail"] if x["row_no"] == 2)
    assert first["score"] == 10.0 and first["recommendation"] == "SHORTLIST"  # "1/10" -> 10 of 100
    assert next(x for x in det["rows_detail"] if x["raw_recommendation"] == "Maybe")["recommendation"] == "REJECT"
    crit = next(x for x in det["rows_detail"] if x["row_no"] == 3)["criteria"]["feasibility"]
    assert crit == pytest.approx(1 + (2 - 1) / 4 * 9)  # "2" on a 1-5 scale

    # manual fix of the unmatched row
    lost = next(x for x in det["rows_detail"] if not x["idea_id"])
    fixed = client.post(f"/api/external/{sid}/rows/{lost['id']}/match", json={"idea_id": ideas[0]["id"]}, headers=H).json()
    assert fixed["match_method"] == "manual" and fixed["idea_id"] == ideas[0]["id"]

    c = client.get(f"/api/external/{sid}/compare?against=0", headers=H)
    assert c.status_code == 200, c.text
    c = c.json()
    assert [x["id"] for x in c["runs"]] == [0, -sid] and c["runs"][1]["external"] and c["runs"][1]["name"] == "Vendor AI"
    assert c["pairs"][0]["common"] == len(ideas) and c["pairs"][0]["spearman"] is not None
    assert c["rec_n"] > 0 and sum(sum(v.values()) for v in c["rec_matrix"].values()) == c["rec_n"]
    assert c["criteria"] and c["criteria"][0]["key"] == "feasibility" and c["criteria"][0]["n"] == len(ideas)
    # the first idea has two rows now (its own + the manually matched one): averaged
    row0 = next(i for i in c["ideas"] if i["id"] == ideas[0]["id"])
    assert row0["runs"][str(-sid)]["score"] == pytest.approx((10 + 50) / 2)

    # works from Scoring runs too, and shows on the idea page
    assert client.get(f"/api/runs/compare?ids=0,-{sid}", headers=H).status_code == 200
    ext = client.get(f"/api/ideas/{ideas[0]['id']}", headers=H).json()["external"]
    assert ext[0]["name"] == "Vendor AI" and len(ext[0]["rows"]) == 2

    # re-uploading the same layout reuses the saved mapping and options
    p2 = client.post("/api/external/preview", files={"file": ("vendor2.xlsx", data)}, headers=H).json()
    assert p2["reused_from"] == "Vendor AI" and p2["options"]["rec_map"]["Maybe"] == "REJECT"

    # rematch keeps manual matches and finds nothing new for the stray row (already manual)
    rm = client.post(f"/api/external/{sid}/rematch", headers=H).json()
    assert rm["newly_matched"] == 0 and rm["matched"] == len(ideas) + 1


def test_rank_only_and_permissions(client, admin_headers, ideas):
    H = admin_headers
    df = pd.DataFrame([{"Project": i["project_id"], "Rank": str(k + 1)} for k, i in enumerate(ideas[:5])])
    p = client.post("/api/external/preview", files={"file": ("ranks.csv", df.to_csv(index=False).encode())},
                    headers=H).json()
    m = {"project_id": "Project", "rank": "Rank"}
    src = client.post("/api/external/commit", json={"token": p["token"], "mapping": m, "name": "Ranks", "kind": "human"},
                      headers=H).json()
    det = client.get(f"/api/external/{src['id']}", headers=H).json()
    assert [x["score"] for x in det["rows_detail"]] == [100, 75, 50, 25, 0]
    assert det["options"]["score_from_rank"] is True

    client.post("/api/users", json={"username": "extrev", "password": "secret123", "role": "reviewer"}, headers=H)
    R = {"Authorization": "Bearer " + client.post("/api/auth/login", data={"username": "extrev", "password": "secret123"}).json()["access_token"]}
    assert client.get("/api/external", headers=R).status_code == 200
    assert client.patch(f"/api/external/{src['id']}", json={"name": "Ranks v2"}, headers=R).json()["name"] == "Ranks v2"
    assert client.delete(f"/api/external/{src['id']}", headers=R).status_code == 403
    assert client.delete(f"/api/external/{src['id']}", headers=H).status_code == 200
    assert client.get(f"/api/external/{src['id']}", headers=H).status_code == 404
    assert client.get("/api/external/999/compare", headers=H).status_code == 404


def test_suggest_mapping_headers(client, admin_headers):
    from app.db import SessionLocal
    with SessionLocal() as db:
        m = external.suggest_mapping(db, ["Ref", "Idea Name", "Vendor Score", "Decision", "Impact", "Feasibility",
                                          "Innovation", "Evaluator", "Rationale"])
    assert m["project_id"] == "Ref" and m["score"] == "Vendor Score" and m["crit:business_impact"] == "Impact"
    assert m["recommendation"] == "Decision" and m["comment"] == "Rationale" and m["crit:innovation"] == "Innovation"


def test_parsing_units():
    assert external.parse_num("85%") == 85 and external.parse_num("1,250") == 1250 and external.parse_num("7,5") == 7.5
    assert external.fraction("7/10") == 0.7 and external.fraction("7") is None
    assert external.parse_num("n/a") is None
    assert external.detect_scale([1, 4.5]) == (0, 5) and external.detect_scale([0.3, 0.9]) == (0, 1)
    assert external.guess_rec("Not shortlisted") == "REJECT" and external.guess_rec("Approved") == "SHORTLIST"
    assert external.guess_rec("On hold") == "CONSIDER" and external.guess_rec("purple") == ""
