"""Extraction backends, image harvesting/filtering and the fallback chain."""
import base64
import io
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from PIL import Image

from app.services.extractors import builtin, cli, remote
from app.services.extractors.base import MARKER_RE, ExtractResult, harvest_markdown_images, normalize

A = Path(__file__).resolve().parents[2] / "samples" / "out" / "attachments"


def _png(w=400, h=300, color=(30, 90, 200)) -> bytes:
    im = Image.new("RGB", (w, h), "white")
    im.paste(color, (20, 20, w - 20, h - 20))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_pptx_images_logos_filtered_and_native_chart():
    r = builtin.extract(A / "hack-1001_pitch.pptx")
    kept = [i for i in r.images if not normalize(i).skip_reason]
    assert {i.location for i in kept} == {"Slide 7", "Slide 8"}           # architecture + results chart
    assert all("too small" in normalize(i).skip_reason for i in r.images if i not in kept)  # repeated 40px logo
    assert len(MARKER_RE.findall(r.markdown)) == len(r.images)
    assert "| Month 3 | 1400 |" in r.markdown                               # native chart -> table
    assert next(i for i in kept if i.location == "Slide 7").context == "Architecture"


def test_docx_inline_image_keeps_position():
    r = builtin.extract(A / "hack-1001_details.docx")
    assert len(r.images) == 1
    assert r.markdown.index("## Architecture") < r.markdown.index("[[IMG:0]]") < r.markdown.index("Executive summary")


def test_scanned_pdf_page_is_rendered_for_vision():
    r = builtin.extract(A / "hack-1009_signed_sponsor_letter.pdf")
    assert len(r.images) == 1 and r.images[0].source == "page_render"
    assert any("no text layer" in n for n in r.notes)


def test_harvest_data_uri_and_relative_files(tmp_path):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "fig.png").write_bytes(_png())
    b64 = base64.b64encode(_png(300, 200)).decode()
    md = f"# Intro\n![](images/fig.png)\n## Results\n![chart](data:image/png;base64,{b64})\n![x](../../etc/passwd)\n![r](https://e.com/a.png)"
    res = ExtractResult(markdown="", extractor="t")
    out = harvest_markdown_images(md, res, base_dir=tmp_path)
    assert len(res.images) == 2
    assert res.images[0].context == "Intro" and res.images[1].location == "chart"
    assert "../../etc/passwd" in out and "https://e.com/a.png" in out      # traversal + remote left untouched


def test_normalize_filters_blank_and_resizes():
    assert normalize(type("I", (), {"data": _png(500, 500, (255, 255, 255)), "mime": "image/png"})()).skip_reason
    n = normalize(type("I", (), {"data": _png(4000, 2000), "mime": "image/png"})())
    im = Image.open(io.BytesIO(n.data))
    assert max(im.size) == 1568 and not n.skip_reason


def test_command_backend_mineru_style(tmp_path):
    """Any CLI that writes <out>/<name>/auto/<name>.md + images/ (MinerU layout) works."""
    script = tmp_path / "fake_mineru.py"
    script.write_text(
        "import sys, pathlib, shutil\n"
        "inp, out = sys.argv[1], pathlib.Path(sys.argv[2]) / 'doc' / 'auto'\n"
        "(out / 'images').mkdir(parents=True)\n"
        f"(out / 'images' / 'p1.png').write_bytes(pathlib.Path({str(A / 'hack-1016_architecture.png')!r}).read_bytes())\n"
        "(out / 'doc.md').write_text('# Parsed by fake MinerU\\n\\nText.\\n\\n![](images/p1.png)\\n')\n")
    tpl = f"{sys.executable} {script} {{input}} {{output_dir}}"
    r = cli.run_command(A / "hack-1001_proposal.pdf", tpl, "mineru")
    assert r.extractor == "mineru" and "Parsed by fake MinerU" in r.markdown and len(r.images) == 1


def test_command_backend_missing_binary_is_unavailable():
    from app.services.extractors.base import BackendUnavailable
    with pytest.raises(BackendUnavailable):
        cli.run_command(A / "hack-1001_proposal.pdf", "definitely-not-installed -p {input}", "mineru")


class _Svc(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/v1/convert/file"):          # docling-serve shape
            body = {"status": "success", "document": {"md_content": "## From docling-serve\n\n![Image](data:image/png;base64,"
                                                      + base64.b64encode(_png()).decode() + ")"}}
        else:                                                  # generic service with separate images
            assert self.headers.get("Authorization") == "Bearer t0k"
            body = {"result": {"markdown": "# Generic\n\n![](fig1.png)"},
                    "images": [{"name": "fig1.png", "data": base64.b64encode(_png()).decode()}]}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def svc():
    srv = HTTPServer(("127.0.0.1", 0), _Svc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_docling_serve_and_generic_http(svc):
    r = remote.docling_serve_extract(A / "hack-1001_proposal.pdf", svc)
    assert "From docling-serve" in r.markdown and len(r.images) == 1
    r = remote.http_extract(A / "hack-1001_proposal.pdf", svc + "/parse", "Bearer t0k")
    assert "# Generic" in r.markdown and len(r.images) == 1 and "[[IMG:0]]" in r.markdown


def test_chain_falls_back_and_reports(client, admin_headers, tmp_path):
    from app.services import extract
    client.put("/api/settings", json={"extractor_chain": ["docling_serve", "mineru", "builtin"],
                                      "docling_serve_url": "http://127.0.0.1:9", "mineru_command": "nope-mineru -p {input}"},
               headers=admin_headers)
    try:
        r = extract.run(A / "hack-1001_proposal.pdf")
        assert r.extractor == "builtin"
        assert any("docling_serve skipped" in n for n in r.notes) and any("mineru skipped" in n for n in r.notes)
        st = client.get("/api/extraction/status", headers=admin_headers).json()["backends"]
        assert st["builtin"]["ok"] and not st["mineru"]["ok"]
        with open(A / "hack-1001_pitch.pptx", "rb") as fh:
            t = client.post("/api/extraction/test", files={"file": ("p.pptx", fh)}, headers=admin_headers).json()
        assert t["ok"] and t["image_count"] == 7 and sum(not i["skip"] for i in t["images"]) == 2
        assert client.put("/api/settings", json={"extractor_chain": ["bogus"]}, headers=admin_headers).status_code == 400
    finally:
        client.put("/api/settings", json={"extractor_chain": ["builtin"]}, headers=admin_headers)


@pytest.mark.skipif(not os.getenv("RUN_DOCLING"), reason="slow; set RUN_DOCLING=1")
def test_docling_real():
    from app.services.extractors import docling_backend
    if not docling_backend.available()[0]:
        pytest.skip("docling not installed")
    r = docling_backend.extract(A / "hack-1001_details.docx")
    assert r.extractor == "docling" and len(r.images) == 1


def test_images_skip_ocr_backends_and_scanned_pages_reach_vision(client, admin_headers, svc):
    """Standalone pictures go to the vision path; scanned PDF pages are rendered even when another backend wins."""
    from app.services import extract
    client.put("/api/settings", json={"extractor_chain": ["docling_serve", "builtin"], "docling_serve_url": svc},
               headers=admin_headers)
    try:
        r = extract.run(A / "hack-1016_architecture.png")
        assert r.extractor == "builtin" and len(r.images) == 1
        r = extract.run(A / "hack-1009_signed_sponsor_letter.pdf")
        assert r.extractor == "docling_serve"
        assert any(i.source == "page_render" for i in r.images)
    finally:
        client.put("/api/settings", json={"extractor_chain": ["builtin"]}, headers=admin_headers)
