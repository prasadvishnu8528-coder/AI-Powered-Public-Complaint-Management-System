"""
app.py
Flask backend for the AI-Powered Civic Grievance & Authority Dispatch Portal.

Pages:
  GET  /                              citizen portal      (templates/index.html)
  GET  /admin                         authority dashboard (templates/admin.html)
  GET  /admin/login                   admin key login     (templates/admin_key_login.html)
  GET/POST /admin/logout              admin logout        (redirects to /admin/login)

API:
  POST /api/auth/admin-key            JSON {"key": "..."} -> {"authenticated": True}
  POST /api/auth/logout               -> {"logged_out": True}
  POST /api/triage                    multipart/form-data: citizen_name,
                                      citizen_contact, location, complaint,
                                      optional evidence (png/jpg/jpeg/webp/mp4/webm)
  GET  /api/tickets                   ?urgency= &status= &category= &search=
  POST /api/tickets/<id>/dispatch     -> status "In Progress"
  POST /api/tickets/<id>/resolve      JSON {"resolution_note": "..."} -> "Solved"
  POST /api/tickets/clear

Run:  python app.py   (then open http://127.0.0.1:5000)
"""

from __future__ import annotations

from functools import wraps
import hmac
import logging
import os
import re
import secrets
import uuid

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from jinja2 import TemplateNotFound
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

try:  # load .env before triage_engine reads GEMINI_API_KEY
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from prompts import CATEGORIES, URGENCY_LEVELS
from storage import (
    STATUSES,
    clear_tickets,
    dispatch_ticket,
    get_stats,
    init_db,
    list_tickets,
    resolve_ticket,
    save_ticket,
)
from triage_engine import ALLOWED_MEDIA, triage_complaint

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_NAME_CHARS = 100
MAX_CONTACT_CHARS = 100
MAX_LOCATION_CHARS = 200
MAX_COMPLAINT_CHARS = 2000
MAX_NOTE_CHARS = 1000

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

ADMIN_ACCESS_KEY = os.getenv("ADMIN_ACCESS_KEY", "CIVIC-ADMIN-2026").strip()

init_db()  # make sure the tickets table exists at startup


# --------------------------------------------------------------------------
# Error handling
# --------------------------------------------------------------------------
def _error(message: str, status: int):
    return jsonify({"error": message}), status


@app.errorhandler(HTTPException)
def handle_http_error(e: HTTPException):
    if request.path.startswith("/api/"):
        message = "Upload too large (max 16 MB)." if e.code == 413 else (e.description or e.name)
        return jsonify({"error": message}), e.code
    return e


# --------------------------------------------------------------------------
# Admin Key Auth helpers
# --------------------------------------------------------------------------
def _valid_admin_key(candidate: str) -> bool:
    if not isinstance(candidate, str) or not candidate.strip():
        return False
    return hmac.compare_digest(candidate.strip(), ADMIN_ACCESS_KEY)


def _admin_required(api: bool = False):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("is_admin"):
                if api:
                    return _error("Admin key authentication required.", 401)
                return redirect(url_for("admin_key_login", next=request.path))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _single_line(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(_CTRL_RE.sub("", value).split())


def _multi_line(value) -> str:
    if not isinstance(value, str):
        return ""
    return _CTRL_RE.sub("", value).replace("\r\n", "\n").replace("\r", "\n").strip()


def _valid_contact(value: str) -> bool:
    if _EMAIL_RE.match(value):
        return True
    digits = re.sub(r"[\s\-+().]", "", value)
    return digits.isdigit() and 7 <= len(digits) <= 15


def _signature_ok(ext: str, data: bytes) -> bool:
    """Check magic bytes so a renamed file cannot masquerade as media."""
    if ext == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in ("jpg", "jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if ext == "webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == "mp4":
        return data[4:8] == b"ftyp"
    if ext == "webm":
        return data.startswith(b"\x1a\x45\xdf\xa3")
    return False


def _read_evidence(file_storage):
    """Validate the optional evidence upload.

    Returns (data, ext, media_type, mime, original_name) or None if no file.
    Raises ValueError (message safe to show) when the file is not acceptable.
    """
    if file_storage is None or not file_storage.filename:
        return None
    original = secure_filename(file_storage.filename)
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_MEDIA:
        raise ValueError("Evidence must be a PNG, JPG, JPEG, WEBP, MP4 or WEBM file.")
    data = file_storage.read()
    if not data:
        raise ValueError("The uploaded evidence file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Evidence file is too large (max 16 MB).")
    if not _signature_ok(ext, data):
        raise ValueError("The evidence file content does not match its file type.")
    media_type, mime = ALLOWED_MEDIA[ext]
    return data, ext, media_type, mime, original


def _delete_upload(filename: str) -> None:
    if not filename:
        return
    path = os.path.join(UPLOAD_DIR, os.path.basename(filename))
    try:
        os.remove(path)
    except OSError:
        pass


def _decorate(ticket: dict) -> dict:
    """Add a browser-ready media URL to a ticket dict."""
    name = ticket.get("media_filename") or ""
    ticket["media_url"] = (
        url_for("static", filename=f"uploads/{name}") if name else None
    )
    return ticket


def _render_page(template: str):
    try:
        return render_template(template)
    except TemplateNotFound:
        return (
            f"<h2>{template} not found</h2>"
            f"<p>The backend is running. Add <code>templates/{template}</code> in the next step.</p>"
        )


def _filter_arg(name: str, allowed: list[str]):
    """Return (canonical_value_or_None, error_message_or_None)."""
    raw = request.args.get(name, "").strip()
    if not raw or raw.lower() == "all":
        return None, None
    for item in allowed:
        if item.lower() == raw.lower():
            return item, None
    return None, f"Invalid {name}. Use one of: {', '.join(allowed)}, All."


# --------------------------------------------------------------------------
# Pages & Auth
# --------------------------------------------------------------------------
@app.get("/")
def index():
    return _render_page("index.html")


@app.get("/admin/login")
def admin_key_login():
    if session.get("is_admin"):
        return redirect(url_for("admin"))
    return _render_page("admin_key_login.html")


@app.post("/api/auth/admin-key")
def api_admin_key_login():
    data = request.get_json(silent=True) or {}
    key = data.get("key", "")
    if not _valid_admin_key(key):
        return _error("Invalid admin access key.", 401)
    session["is_admin"] = True
    return jsonify({"authenticated": True})


@app.route("/admin/logout", methods=["GET", "POST"])
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("admin_key_login"))


@app.post("/api/auth/logout")
def api_logout():
    session.pop("is_admin", None)
    return jsonify({"logged_out": True})


@app.get("/admin")
@_admin_required(api=False)
def admin():
    return _render_page("admin.html")


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------
@app.post("/api/triage")
def api_triage():
    name = _single_line(request.form.get("citizen_name"))
    contact = _single_line(request.form.get("citizen_contact"))
    location = _single_line(request.form.get("location"))
    complaint = _multi_line(request.form.get("complaint"))

    if not name:
        return _error("'citizen_name' is required.", 400)
    if len(name) > MAX_NAME_CHARS:
        return _error(f"Name is too long (max {MAX_NAME_CHARS} characters).", 400)
    if not contact:
        return _error("'citizen_contact' (phone or email) is required.", 400)
    if len(contact) > MAX_CONTACT_CHARS or not _valid_contact(contact):
        return _error("Enter a valid phone number or email address.", 400)
    if not location:
        return _error("'location' is required.", 400)
    if len(location) > MAX_LOCATION_CHARS:
        return _error(f"Location is too long (max {MAX_LOCATION_CHARS} characters).", 400)
    if not complaint:
        return _error("'complaint' must be a non-empty string.", 400)
    if len(complaint) > MAX_COMPLAINT_CHARS:
        return _error(f"Complaint is too long (max {MAX_COMPLAINT_CHARS} characters).", 400)

    try:
        evidence = _read_evidence(request.files.get("evidence"))
    except ValueError as exc:
        return _error(str(exc), 400)

    stored_name = ""
    media_type, media_bytes, media_mime = "none", None, None
    if evidence is not None:
        media_bytes, ext, media_type, media_mime, original = evidence
        stem = os.path.splitext(original)[0][:40] or "evidence"
        stored_name = f"{uuid.uuid4().hex}_{stem}.{ext}"
        try:
            with open(os.path.join(UPLOAD_DIR, stored_name), "wb") as fh:
                fh.write(media_bytes)
        except OSError:
            log.exception("Could not store evidence file")
            return _error("Could not store the evidence file.", 500)

    try:
        triage = triage_complaint(
            complaint, location,
            media_bytes=media_bytes, media_mime=media_mime, media_type=media_type,
        )
        ticket = save_ticket(
            name, contact, location, complaint,
            stored_name, media_type, triage["result"], triage["mode"],
        )
    except Exception:
        log.exception("Failed to process complaint")
        _delete_upload(stored_name)
        return _error("Something went wrong while processing the complaint.", 500)

    return jsonify({"ticket": _decorate(ticket), "wrapped_prompt": triage["wrapped_prompt"]})


@app.get("/api/tickets")
def api_tickets():
    urgency, err = _filter_arg("urgency", URGENCY_LEVELS)
    if err:
        return _error(err, 400)
    status, err = _filter_arg("status", STATUSES)
    if err:
        return _error(err, 400)
    category, err = _filter_arg("category", CATEGORIES)
    if err:
        return _error(err, 400)
    search = _single_line(request.args.get("search", ""))[:100]

    try:
        tickets = [_decorate(t) for t in list_tickets(urgency, status, category, search or None)]
        stats = get_stats()
    except Exception:
        log.exception("Failed to list tickets")
        return _error("Could not load tickets.", 500)

    return jsonify({"tickets": tickets, "stats": stats})


@app.post("/api/tickets/<int:ticket_id>/dispatch")
@_admin_required(api=True)
def api_dispatch(ticket_id: int):
    try:
        ticket = dispatch_ticket(ticket_id)
    except ValueError as exc:
        return _error(str(exc), 409)
    except Exception:
        log.exception("Failed to dispatch ticket %s", ticket_id)
        return _error("Could not dispatch the ticket.", 500)
    if ticket is None:
        return _error("Ticket not found.", 404)
    return jsonify({"ticket": _decorate(ticket)})


@app.post("/api/tickets/<int:ticket_id>/resolve")
@_admin_required(api=True)
def api_resolve(ticket_id: int):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error('Send JSON like {"resolution_note": "..."}.', 400)
    note = _multi_line(data.get("resolution_note"))
    if not note:
        return _error("'resolution_note' must be a non-empty string.", 400)
    if len(note) > MAX_NOTE_CHARS:
        return _error(f"Resolution note is too long (max {MAX_NOTE_CHARS} characters).", 400)

    try:
        ticket = resolve_ticket(ticket_id, note)
    except ValueError as exc:
        return _error(str(exc), 409)
    except Exception:
        log.exception("Failed to resolve ticket %s", ticket_id)
        return _error("Could not resolve the ticket.", 500)
    if ticket is None:
        return _error("Ticket not found.", 404)
    return jsonify({"ticket": _decorate(ticket)})


@app.post("/api/tickets/clear")
@_admin_required(api=True)
def api_clear():
    try:
        files = [t["media_filename"] for t in list_tickets() if t.get("media_filename")]
        clear_tickets()
    except Exception:
        log.exception("Failed to clear tickets")
        return _error("Could not clear tickets.", 500)
    for filename in files:
        _delete_upload(filename)
    return jsonify({"status": "cleared"})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "1") == "1"
    app.run(host="127.0.0.1", port=port, debug=debug)