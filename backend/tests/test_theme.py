"""Event theme: builder settings, images, email-safe themed emails with embedded images, public theme."""
import io

from PIL import Image

from .test_reference import _login


def _png(w, h, color=(30, 60, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


BODY = "Hi Asha,\n\nOpen your page:\n**https://review.example.com/submit/abc**\n*(Personal to your team.)*\n\n| A | B |\n|---|---|\n| 1 | 2 |"


def test_theme_off_keeps_classic_email(client, admin_headers):
    from app.db import SessionLocal
    from app.services import email_md, notify
    with SessionLocal() as db:
        cfg = {**notify.get_config(db), "from_email": "panel@example.com"}
        msg = notify._message(cfg, "a@example.com", "", "Hi", BODY, db)
        html = msg.get_body(("html",)).get_content()
        assert html.strip() == email_md.to_html(BODY).strip()
        assert not any(p.get_content_maintype() == "image" for p in msg.walk())
    assert client.get("/api/public/theme").json() == {"enabled": False}


def test_theme_builder_and_themed_email(client, admin_headers):
    H = admin_headers
    R = _login(client, H, "themerev", "reviewer")
    t = client.get("/api/theme", headers=H).json()
    assert t["theme"]["enabled"] is False and "indigo" in t["presets"] and "georgia" in t["fonts"]

    # only admins change it; values are checked
    assert client.put("/api/theme", json={"enabled": True}, headers=R).status_code == 403
    assert client.put("/api/theme", json={"primary": "red"}, headers=H).status_code == 400
    assert client.put("/api/theme", json={"font": "comic"}, headers=H).status_code == 400

    # images are resized and compressed for email; non-images are refused
    assert client.post("/api/theme/image/poster", files={"file": ("x.png", b"not an image")}, headers=H).status_code == 400
    assert client.post("/api/theme/image/banner", files={"file": ("x.png", _png(10, 10))}, headers=H).status_code == 400
    im = client.post("/api/theme/image/poster", files={"file": ("p.png", _png(2400, 900))}, headers=H).json()["image"]
    assert im["w"] == 1200 and im["h"] == 450 and im["mime"] == "image/jpeg"
    logo = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
    buf = io.BytesIO()
    logo.save(buf, "PNG")
    lg = client.post("/api/theme/image/logo", files={"file": ("l.png", buf.getvalue())}, headers=H).json()["image"]
    assert lg["mime"] == "image/png" and lg["w"] <= 480 and lg["h"] <= 240

    # readability warnings for hard-to-read colour pairs
    pv = client.post("/api/theme/preview", json={"theme": {"header_text": "#3730a3", "primary": "#3730a3"}}, headers=H).json()
    assert any("Header text" in w for w in pv["warnings"])
    # the preview works before the theme is switched on, with images inline
    pv = client.post("/api/theme/preview", json={"theme": {"name": "AI Hackathon 2026"}, "body": BODY}, headers=R).json()
    assert "data:image/jpeg;base64," in pv["html"] and "AI Hackathon 2026" in pv["html"]
    pv = client.post("/api/theme/preview", json={"event": "SHORTLISTED"}, headers=H).json()
    assert pv["html"] and "Congratulations" in pv["subject"]

    saved = client.put("/api/theme", json={"enabled": True, "name": "AI Hackathon <2026>", "tagline": "Build what matters",
                                           "footer_md": "Questions? [Contact us](mailto:hack@example.com)",
                                           "font": "georgia"}, headers=H).json()
    assert saved["theme"]["enabled"] and saved["warnings"] == []
    try:
        from app.db import SessionLocal
        from app.services import notify
        with SessionLocal() as db:
            cfg = {**notify.get_config(db), "from_email": "panel@example.com"}
            msg = notify._message(cfg, "a@example.com", "", "Hi", BODY, db)
            html = msg.get_body(("html",)).get_content()
            # email-safe: table layout, inline styles, web-safe font, images embedded by cid
            assert 'role="presentation"' in html and "max-width:600px" in html and "Georgia" in html
            # by default only the poster-wide card is coloured, not the whole width of the mail app
            assert 'bgcolor="#eef2ff"' not in html and 'bgcolor="#ffffff"' in html
            assert "AI Hackathon &lt;2026&gt;" in html and "<2026>" not in html  # theme text is escaped
            assert html.count("cid:poster-") == 1 and html.count("cid:logo-") == 1 and "data:" not in html
            imgs = [p for p in msg.walk() if p.get_content_maintype() == "image"]
            assert {p.get_content_type() for p in imgs} == {"image/jpeg", "image/png"}
            assert all(p["Content-ID"].strip("<>") in html for p in imgs)
            # a link alone on a line becomes a button; the address stays visible; the note below is kept
            assert 'bgcolor="#3730a3"' in html and "Open link &rarr;" in html and "review.example.com/submit/abc</p>" in html
            assert "Personal to your team." in html
            assert 'href="mailto:hack@example.com"' in html  # footer
            assert msg.get_body(("plain",)).get_content().startswith("Hi Asha")  # plain text part unchanged
            # previews in the app show the same email with images inline
            assert "data:image/jpeg;base64," in notify.html_body(BODY, db)

        client.put("/api/theme", json={"email_width": 680}, headers=H)
        with SessionLocal() as db:
            wide = notify._message(cfg, "a@example.com", "", "Hi", BODY, db).get_body(("html",)).get_content()
            assert "max-width:680px" in wide and 'width="680"' in wide and "max-width:600px" not in wide
        assert client.put("/api/theme", json={"email_width": 2000}, headers=H).json()["theme"]["email_width"] == 760
        client.put("/api/theme", json={"email_width": 600}, headers=H)
        client.put("/api/theme", json={"email_full_bg": True}, headers=H)
        with SessionLocal() as db:
            assert 'bgcolor="#eef2ff"' in notify._message(cfg, "a@example.com", "", "Hi", BODY, db).get_body(("html",)).get_content()
        client.put("/api/theme", json={"email_full_bg": False}, headers=H)

        # the teams' pages get the theme and its images, without any settings that are not for them
        pub = client.get("/api/public/theme").json()
        assert pub["enabled"] and pub["poster"] == im["hash"] and pub["name"] == "AI Hackathon <2026>"
        assert "Georgia" in pub["font_css"] and "button_links" not in pub
        r = client.get("/api/public/theme/image/poster")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert client.get("/api/public/theme/image/secret").status_code == 404

        # removing the poster takes it out of emails
        client.delete("/api/theme/image/poster", headers=H)
        with SessionLocal() as db:
            assert "cid:poster-" not in notify._message(cfg, "a@example.com", "", "Hi", BODY, db).get_body(("html",)).get_content()
    finally:
        client.put("/api/theme", json={"enabled": False}, headers=H)
        client.delete("/api/theme/image/logo", headers=H)
