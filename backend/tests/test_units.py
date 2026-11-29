from app.services.ingest import split_attachments, suggest_mapping
from app.services.prompts import render
from app.state import can_transition

INFO_HEADERS = ["Employee Name", "Employee ID", "Team", "Group", "Team.1", "Team Members", "Problem Statement",
                "Which business processes are you targeting and who are the users?",
                "Why is this problem critical to solve now?",
                "What is the impact with respect to Accuracy/Productivity/Cost/Speed/Quality?",
                "What you already have vs what you will build?", "Attachments", "Approve/Reject", "Reason",
                "Project ID", "Entry Status", "Category", "Category Reasoning", "Extracted Keywords"]


def test_mapping_covers_every_info_csv_column():
    m = suggest_mapping(INFO_HEADERS)
    unmapped = {k for k, v in m.items() if not v}
    assert unmapped == {"submitter_email"}, unmapped  # info.csv has no email column (optional field)
    assert suggest_mapping(INFO_HEADERS + ["Email ID"])["submitter_email"] == "Email ID"
    assert m["team"] == "Team" and m["team_name"] == "Team.1"
    assert m["category"] == "Category" and m["category_reasoning"] == "Category Reasoning"
    assert m["impact"].startswith("What is the impact")


def test_split_attachments():
    assert split_attachments("a.pdf; b.pptx\nhttps://x.com/c.docx") == ["a.pdf", "b.pptx", "https://x.com/c.docx"]
    assert split_attachments("a.pdf, b.pdf") == ["a.pdf", "b.pdf"]
    assert split_attachments("Report, final version.pdf") == ["Report, final version.pdf"]
    assert split_attachments("") == []


def test_state_machine():
    assert can_transition("AI_SCREENED", "SHORTLISTED")
    assert not can_transition("INGESTED", "WINNER")
    assert can_transition("REJECTED", "IN_REVIEW")


def test_render_leaves_unknown_placeholders():
    assert render("{{a}} {{ b }} {{c}}", a="1", b="2") == "1 2 {{c}}"


def test_unknown_api_route_is_404_not_spa(client):
    r = client.get("/api/definitely-not-a-route")
    assert r.status_code in (401, 404) and "html" not in r.headers.get("content-type", "")
