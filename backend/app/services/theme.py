"""Event theme: colours, font, poster and logo, applied to every email and to the teams' pages.

Emails are built the way mail clients need them: a table layout 600 px wide by default (adjustable), inline styles, solid colours (no
gradients or background images, which Outlook drops), web-safe fonts, and images embedded in the message
(cid:) so they show without "load remote images". A link alone on a line becomes a button that also works
in Outlook. Images are resized and compressed on upload and kept in the database, so backups carry them.

With the theme switched off, emails are exactly what they were before themes existed.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import re

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..models import AppSetting, AuditEvent
from . import email_md

FONTS: dict[str, tuple[str, str]] = {  # key -> (label, CSS stack of fonts every mail client has)
    "segoe": ("Segoe UI / Arial", "'Segoe UI',Arial,Helvetica,sans-serif"),
    "helvetica": ("Helvetica / Arial", "Helvetica,Arial,sans-serif"),
    "verdana": ("Verdana", "Verdana,Geneva,sans-serif"),
    "trebuchet": ("Trebuchet MS", "'Trebuchet MS',Arial,sans-serif"),
    "tahoma": ("Tahoma", "Tahoma,Verdana,sans-serif"),
    "georgia": ("Georgia (serif)", "Georgia,'Times New Roman',serif"),
}
COLORS = ("primary", "header_text", "accent", "background", "surface", "text", "heading", "link")
PRESETS: dict[str, dict] = {
    "indigo": {"label": "Indigo", "primary": "#3730a3", "header_text": "#ffffff", "accent": "#f59e0b",
               "background": "#eef2ff", "surface": "#ffffff", "text": "#1e293b", "heading": "#312e81", "link": "#4338ca"},
    "ocean": {"label": "Ocean", "primary": "#0f766e", "header_text": "#ffffff", "accent": "#38bdf8",
              "background": "#ecfeff", "surface": "#ffffff", "text": "#134e4a", "heading": "#115e59", "link": "#0e7490"},
    "sunset": {"label": "Sunset", "primary": "#c2410c", "header_text": "#ffffff", "accent": "#facc15",
               "background": "#fff7ed", "surface": "#ffffff", "text": "#292524", "heading": "#9a3412", "link": "#c2410c"},
    "forest": {"label": "Forest", "primary": "#166534", "header_text": "#ffffff", "accent": "#a3e635",
               "background": "#f0fdf4", "surface": "#ffffff", "text": "#1c1917", "heading": "#14532d", "link": "#15803d"},
    "crimson": {"label": "Crimson", "primary": "#9f1239", "header_text": "#ffffff", "accent": "#fb7185",
                "background": "#fff1f2", "surface": "#ffffff", "text": "#1f2937", "heading": "#881337", "link": "#be123c"},
    "midnight": {"label": "Midnight", "primary": "#0f172a", "header_text": "#f8fafc", "accent": "#22d3ee",
                 "background": "#e2e8f0", "surface": "#ffffff", "text": "#0f172a", "heading": "#0f172a", "link": "#0369a1"},
    "plain": {"label": "Plain", "primary": "#334155", "header_text": "#ffffff", "accent": "#94a3b8",
              "background": "#f8fafc", "surface": "#ffffff", "text": "#0f172a", "heading": "#0f172a", "link": "#2563eb"},
}
DEFAULT: dict = {
    "enabled": False,      # off: emails and pages look exactly as before
    "name": "",            # event name in the header band; empty = the hackathon name from Email settings
    "tagline": "",
    "show_poster": True, "show_band": True,
    "poster_alt": "",      # text shown when images are blocked
    "font": "segoe", "radius": 8,
    "button_links": True,  # a link alone on a line becomes a button
    "email_full_bg": False,  # fill the whole email width with the background colour (off: just the card)
    "email_width": 600,      # card width in px: 600 is the classic safe width; up to ~680 still fits Outlook's reading pane
    "footer_md": "",
    **{k: v for k, v in PRESETS["indigo"].items() if k != "label"},
}
IMAGES = {"poster": {"max_w": 1200, "max_h": 1600, "label": "Poster"},   # shown at the email width (sharp on retina)
          "logo": {"max_w": 480, "max_h": 240, "label": "Logo"}}         # shown up to 160 x 80
MAX_UPLOAD = 8 * 1024 * 1024
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


# ---------------- settings ----------------
def get(db: Session) -> dict:
    row = db.get(AppSetting, "theme")
    stored = (row.value if row and isinstance(row.value, dict) else {}) or {}
    return {**DEFAULT, **stored}


def clean(data: dict, base: dict | None = None) -> dict:
    """Validate a theme (saved or being previewed). Raises 400 on bad values."""
    t = {**(base or DEFAULT)}
    for k in DEFAULT:
        if k in data:
            t[k] = data[k]
    for k in COLORS:
        if not HEX.match(str(t[k] or "")):
            raise HTTPException(400, f"{k.replace('_', ' ').capitalize()} must be a colour like #3730a3")
        t[k] = t[k].lower()
    if t["font"] not in FONTS:
        raise HTTPException(400, "Unknown font")
    try:
        t["radius"] = max(0, min(24, int(t["radius"])))
        t["email_width"] = max(560, min(760, int(t["email_width"])))
    except (TypeError, ValueError) as e:
        raise HTTPException(400, "Corner radius and email width must be numbers") from e
    for k, n in (("name", 120), ("tagline", 200), ("poster_alt", 200), ("footer_md", 3000)):
        t[k] = str(t.get(k) or "").strip()[:n]
    for k in ("enabled", "show_poster", "show_band", "button_links", "email_full_bg"):
        t[k] = bool(t[k])
    return t


def save(db: Session, data: dict, actor: str) -> dict:
    t = clean(data, get(db))
    row = db.get(AppSetting, "theme")
    if row:
        row.value = t
    else:
        db.add(AppSetting(key="theme", value=t))
    db.add(AuditEvent(actor_name=actor, action="theme.save", details={k: t[k] for k in ("enabled", "name", "font", "primary")}))
    db.commit()
    return t


# ---------------- images ----------------
def _images(db: Session) -> dict:
    row = db.get(AppSetting, "theme_images")
    return (row.value if row and isinstance(row.value, dict) else {}) or {}


def image_meta(db: Session) -> dict:
    return {k: {x: v[x] for x in ("mime", "w", "h", "size", "hash")} for k, v in _images(db).items()}


def image_bytes(db: Session, kind: str) -> tuple[bytes, str] | None:
    im = _images(db).get(kind)
    return (base64.b64decode(im["data"]), im["mime"]) if im else None


def store_image(db: Session, kind: str, raw: bytes, actor: str) -> dict:
    """Resize and compress an uploaded poster or logo for email, and keep it in the database."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    if kind not in IMAGES:
        raise HTTPException(400, "Unknown image")
    if not raw:
        raise HTTPException(400, "The file is empty")
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, "Images must be under 8 MB")
    try:
        img = Image.open(io.BytesIO(raw))
        if img.format not in ("PNG", "JPEG", "WEBP", "GIF"):
            raise HTTPException(400, "Use a PNG, JPG, WebP or GIF image")
        if img.width * img.height > 40_000_000:
            raise HTTPException(400, "The image is too large (over 40 megapixels)")
        img = ImageOps.exif_transpose(img)
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise HTTPException(400, "That file is not an image we can read") from e
    spec = IMAGES[kind]
    img.thumbnail((spec["max_w"], spec["max_h"]), Image.LANCZOS)
    alpha = img.mode in ("RGBA", "LA", "P") and (img.mode != "P" or "transparency" in img.info)
    buf = io.BytesIO()
    if alpha:  # keep transparency (logos): PNG
        img.convert("RGBA").save(buf, "PNG", optimize=True)
        mime = "image/png"
    else:      # photos and posters: JPEG is the smallest that every mail client shows
        img.convert("RGB").save(buf, "JPEG", quality=85, optimize=True, progressive=True)
        mime = "image/jpeg"
    data = buf.getvalue()
    meta = {"mime": mime, "w": img.width, "h": img.height, "size": len(data),
            "hash": hashlib.sha256(data).hexdigest()[:16], "data": base64.b64encode(data).decode()}
    imgs = _images(db)
    imgs[kind] = meta
    row = db.get(AppSetting, "theme_images")
    if row:
        row.value = dict(imgs)
    else:
        db.add(AppSetting(key="theme_images", value=imgs))
    db.add(AuditEvent(actor_name=actor, action="theme.image", target=kind, details={"w": img.width, "h": img.height, "bytes": len(data)}))
    db.commit()
    return {k: meta[k] for k in ("mime", "w", "h", "size", "hash")}


def delete_image(db: Session, kind: str, actor: str) -> None:
    imgs = _images(db)
    if imgs.pop(kind, None) is not None:
        row = db.get(AppSetting, "theme_images")
        row.value = dict(imgs)
        db.add(AuditEvent(actor_name=actor, action="theme.image_delete", target=kind))
        db.commit()


# ---------------- contrast ----------------
def _lum(hex_: str) -> float:
    def ch(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


def warnings(t: dict) -> list[str]:
    """Colour pairs that are hard to read (WCAG AA: 4.5 for text, 3 for large text and buttons)."""
    out = []
    for fg, bg, need, what in (("text", "surface", 4.5, "Body text on the card"),
                               ("heading", "surface", 3, "Headings on the card"),
                               ("link", "surface", 4.5, "Links on the card"),
                               ("header_text", "primary", 4.5, "Header text and button labels on the main colour")):
        r = contrast(t[fg], t[bg])
        if r < need:
            out.append(f"{what} is hard to read (contrast {r}:1, needs {need}:1).")
    return out


def _mix(a: str, b: str, w: float) -> str:
    """a blended toward b by w (0..1), as #rrggbb."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * w):02x}" for x, y in zip(ca, cb))


# ---------------- email ----------------
def _styles(t: dict) -> dict:
    s = dict(email_md.STYLES)
    tint = _mix(t["primary"], "#ffffff", 0.9)
    line = _mix(t["primary"], "#ffffff", 0.75)
    cell = f"border:1px solid {line};padding:6px 10px;vertical-align:top"
    for h in ("h1", "h2", "h3", "h4", "h5"):
        s[h] = s[h] + f";color:{t['heading']}"
    s.update({"a": f"color:{t['link']};text-decoration:underline", "th": cell + f";background:{tint};text-align:left;font-weight:600",
              "td": cell, "blockquote": f"margin:0 0 12px;padding:6px 14px;border-left:4px solid {t['accent']};background:{tint};color:{t['text']}",
              "hr": f"border:none;border-top:1px solid {line};margin:16px 0"})
    return s


_PARA = re.compile(r'<p style="([^"]*)">(.*?)</p>', re.S)
_LINK_LINE = re.compile(r'^\s*(?:<strong>)?<a href="(https?://[^"]+)"[^>]*>([^<]*)</a>(?:</strong>)?\s*$')


def _buttons(inner: str, make) -> str:
    """Each line that is only a link (e.g. **{{submission_link}}**) becomes a button; the other lines of
    its paragraph stay as text around it."""
    def para(m):
        style, lines = m.group(1), re.split(r"<br\s*/?>\s*", m.group(2))
        if not any(_LINK_LINE.match(ln) for ln in lines):
            return m.group(0)
        out, text = [], []
        for ln in lines:
            hit = _LINK_LINE.match(ln)
            if hit:
                if text:
                    out.append(f'<p style="{style}">' + "<br>\n".join(text) + "</p>")
                    text = []
                out.append(make(hit.group(1), hit.group(2)))
            elif ln.strip():
                text.append(ln)
        if text:
            out.append(f'<p style="{style}">' + "<br>\n".join(text) + "</p>")
        return "\n".join(out)
    return _PARA.sub(para, inner)


def _button(t: dict, font: str, url: str, label: str) -> str:
    """A 'bulletproof' button: a table cell with a solid colour, so it shows in Outlook too."""
    shown = label if label != url else "Open link"
    r = t["radius"]
    out = (f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:6px 0 4px">'
           f'<tr><td bgcolor="{t["primary"]}" style="background:{t["primary"]};border-radius:{r}px;">'
           f'<a href="{url}" target="_blank" style="display:inline-block;padding:12px 26px;font-family:{font};font-size:15px;'
           f'font-weight:600;color:{t["header_text"]};text-decoration:none;border-radius:{r}px;">{shown} &rarr;</a></td></tr></table>')
    if label == url:  # the address itself stays visible, to copy or if the button is blocked
        out += f'<p style="margin:0 0 14px;font-size:12px;color:#64748b;word-break:break-all">{url}</p>'
    else:
        out += '<div style="height:10px;line-height:10px;font-size:0">&nbsp;</div>'
    return out


def render(db: Session | None, body: str, t: dict | None = None, inline_images: bool = True,
           hackathon_name: str = "", force: bool = False) -> tuple[str, list[tuple[str, bytes, str]]]:
    """(HTML part, images to embed as (cid, bytes, mime)). inline_images=False puts the images in the HTML as
    data: URLs instead, for previews in the browser. With the theme off (and not forced, as the builder's
    preview does), the HTML is the plain classic email."""
    t = t if t is not None else (get(db) if db is not None else DEFAULT)
    if not t.get("enabled") and not force:
        return email_md.to_html(body), []
    font = FONTS.get(t["font"], FONTS["segoe"])[1]
    inner = email_md.inner_html(body, _styles(t))
    if t.get("button_links"):
        inner = _buttons(inner, lambda url, label: _button(t, font, url, label))
    related: list[tuple[str, bytes, str]] = []

    def img_src(kind: str) -> str | None:
        got = image_bytes(db, kind) if db is not None else None
        if not got:
            return None
        data, mime = got
        if not inline_images:
            return f"data:{mime};base64,{base64.b64encode(data).decode()}"
        cid = f"{kind}-{hashlib.sha256(data).hexdigest()[:12]}@hackathon"
        related.append((cid, data, mime))
        return f"cid:{cid}"

    name = html.escape(t["name"] or hackathon_name or "")
    r = t["radius"]
    ew = int(t.get("email_width") or 600)
    rows = []
    poster = img_src("poster") if t["show_poster"] else None
    if poster:
        alt = html.escape(t["poster_alt"] or t["name"] or hackathon_name or "Event poster")
        rows.append(f'<tr><td style="padding:0;line-height:0;font-size:0"><img src="{poster}" width="{ew}" alt="{alt}" '
                    f'style="display:block;width:100%;max-width:{ew}px;height:auto;border:0;outline:none;'
                    f'border-radius:{r}px {r}px 0 0"></td></tr>')
    if t["show_band"] and (name or t["tagline"]):
        logo = img_src("logo")
        logo_html = (f'<td width="1" style="padding-right:14px;vertical-align:middle"><img src="{logo}" alt="" height="48" '
                     f'style="display:block;height:48px;width:auto;max-width:160px;border:0"></td>') if logo else ""
        tag = (f'<div style="font-size:13px;line-height:1.4;color:{t["header_text"]};opacity:0.85;margin-top:2px">'
               f'{html.escape(t["tagline"])}</div>') if t["tagline"] else ""
        top_r = "0" if poster else f"{r}px {r}px 0 0"
        rows.append(f'<tr><td bgcolor="{t["primary"]}" style="background:{t["primary"]};padding:18px 28px;border-radius:{top_r}">'
                    f'<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>{logo_html}'
                    f'<td style="vertical-align:middle;font-family:{font};color:{t["header_text"]}">'
                    f'<div style="font-size:20px;line-height:1.3;font-weight:700;color:{t["header_text"]}">{name}</div>{tag}</td>'
                    f'</tr></table></td></tr>')
    rows.append(f'<tr><td height="4" bgcolor="{t["accent"]}" style="background:{t["accent"]};height:4px;line-height:4px;font-size:0">&nbsp;</td></tr>')
    rows.append(f'<tr><td style="padding:26px 28px 18px;font-family:{font};font-size:15px;line-height:1.55;color:{t["text"]}">{inner}</td></tr>')
    if t["footer_md"]:
        foot = email_md.inner_html(t["footer_md"], {**_styles(t), "p": "margin:0 0 6px", "a": f"color:{t['link']}"})
        rows.append(f'<tr><td style="padding:14px 28px 20px;border-top:1px solid {_mix(t["primary"], "#ffffff", 0.8)};'
                    f'font-family:{font};font-size:12px;line-height:1.5;color:#64748b">{foot}</td></tr>')
    # By default only the card is coloured: the mail app's own background shows around it, so the email
    # is as wide as the poster. With email_full_bg the background colour fills the whole width.
    full = t.get("email_full_bg")
    outer_bg = f' bgcolor="{t["background"]}"' if full else ""
    outer_style = f"background:{t['background']};width:100%" if full else "width:100%"
    pad = "24px 10px" if full else "12px 0"
    edge = "" if full else f"border:1px solid {_mix(t['primary'], '#ffffff', 0.82)};"
    out = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"{outer_bg} '
           f'style="{outer_style}"><tr><td align="center" style="padding:{pad}">'
           f'<!--[if mso]><table role="presentation" width="{ew}" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->'
           f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{t["surface"]}" '
           f'style="width:100%;max-width:{ew}px;background:{t["surface"]};border-radius:{r}px;border-collapse:separate;{edge}'
           f'box-shadow:0 1px 3px rgba(15,23,42,0.08)">{"".join(rows)}</table>'
           f'<!--[if mso]></td></tr></table><![endif]--></td></tr></table>')
    return out, related


def public(db: Session) -> dict:
    """What the teams' pages need (no secrets): colours, font, texts and image versions."""
    t = get(db)
    if not t["enabled"]:
        return {"enabled": False}
    imgs = image_meta(db)
    from .notify import get_config
    t = {**t, "name": t["name"] or get_config(db).get("hackathon_name") or ""}
    return {"enabled": True, **{k: t[k] for k in (*COLORS, "name", "tagline", "show_poster", "show_band", "poster_alt",
                                                  "radius", "footer_md")},
            "font_css": FONTS[t["font"]][1],
            "poster": imgs["poster"]["hash"] if "poster" in imgs and t["show_poster"] else None,
            "logo": imgs["logo"]["hash"] if "logo" in imgs else None}
