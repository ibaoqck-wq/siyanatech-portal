"""Scoped maintenance operations. The database transaction owns each write and audit event."""

import base64
import binascii
import csv
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
import uuid

from flask import Blueprint, Response, g, request, stream_with_context, url_for
from PIL import Image, ImageOps

from .core import audit, body, fail, get_db, write

bp = Blueprint("maintenance", __name__, url_prefix="/api")

TICKET_CREATORS = {"admin", "supervisor", "coordinator", "inspector"}
TECHNICIAN_ROLES = {"admin", "ops_mgr", "tech"}
SUPERVISOR_ROLES = {"admin", "ops_mgr", "supervisor", "coordinator"}
INSPECTOR_ROLES = {"admin", "ops_mgr", "inspector", "coordinator"}
REPORT_ROLES = {"admin", "ops_mgr", "auditor"}
PHASES = {
    "open": "قيد المعالجة الميدانية",
    "supervisor": "بانتظار مراجعة المشرف",
    "inspector": "بانتظار مراجعة المفتش",
    "closed": "مغلق ومعتمد نهائياً",
}
PHASE_BY_LABEL = {label: phase for phase, label in PHASES.items()}
SLA_LEVELS = {"Critical", "High", "Medium", "Low"}
TICKET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
SCHOOL_CODE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9_*-]{0,23})\]\s*$")
DATA_URL = re.compile(r"data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/]+={0,2})\Z")
MAX_IMAGE_BYTES = 1_572_864
MAX_PIXELS = 4_000_000

TICKET_SELECT = """
    SELECT t.*, r.id AS region_id, r.name AS region, s.name AS school,
           u.username AS assigned_username, u.name AS assigned_name,
           EXISTS (SELECT 1 FROM ticket_images i WHERE i.ticket_id=t.id AND i.slot='report') AS has_report,
           EXISTS (SELECT 1 FROM ticket_images i WHERE i.ticket_id=t.id AND i.slot='technician') AS has_tech_image
    FROM tickets t
    JOIN schools s ON s.id=t.school_id
    JOIN regions r ON r.id=s.region_id
    LEFT JOIN users u ON u.id=t.assigned_to
"""


def require_roles(roles):
    if g.user["role"] not in roles:
        fail("forbidden", 403)


def text_field(value, maximum, *, optional=False, multiline=False, key=False):
    if not isinstance(value, str):
        fail("invalid_input")
    value = unicodedata.normalize("NFC", value.strip())
    if len(value) > maximum or (not value and not optional):
        fail("invalid_input")
    if key and (value in {".", ".."} or "/" in value or "\\" in value):
        fail("invalid_input")
    for character in value:
        if unicodedata.category(character) in {"Cc", "Cf", "Cs"}:
            if not multiline or character not in "\r\n\t":
                fail("invalid_input")
    return value


def school_code(name):
    match = SCHOOL_CODE.search(name)
    return match[1].upper() if match else None


def image_bytes(value):
    """Decode only supported image formats, bound dimensions, and discard original metadata."""
    if value in ("", None):
        return None
    if not isinstance(value, str) or len(value) > (MAX_IMAGE_BYTES * 4 // 3 + 40):
        fail("invalid_image", 413 if isinstance(value, str) else 400)
    match = DATA_URL.fullmatch(value)
    if not match:
        fail("invalid_image")
    try:
        raw = base64.b64decode(match[2], validate=True)
        if len(raw) > MAX_IMAGE_BYTES:
            fail("invalid_image", 413)
        expected = {"jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}[match[1]]
        with Image.open(io.BytesIO(raw), formats=[expected]) as source:
            if source.width * source.height > MAX_PIXELS or getattr(source, "n_frames", 1) != 1:
                fail("invalid_image")
            source.load()
            source = ImageOps.exif_transpose(source)
            target = io.BytesIO()
            clean = Image.new("RGB", source.size)
            clean.paste(source.convert("RGB"))
            clean.save(target, format="JPEG", quality=85)
        if target.tell() > MAX_IMAGE_BYTES:
            fail("invalid_image", 413)
        return target.getvalue()
    except (binascii.Error, OSError, ValueError, Image.DecompressionBombError):
        fail("invalid_image")


def ticket_scope():
    region = g.user["region_id"]
    clauses, parameters = [], []
    if region is not None:
        clauses.append("r.id=?")
        parameters.append(region)
    if g.user["role"] == "tech":
        clauses.append("(t.assigned_to IS NULL OR t.assigned_to=?)")
        parameters.append(g.user["id"])
    return " AND ".join(clauses) or "1=1", parameters


def select_ticket(order_id):
    if not TICKET_ID.fullmatch(order_id):
        fail("not_found", 404)
    scope, parameters = ticket_scope()
    row = g.db.execute(
        TICKET_SELECT + f" WHERE {scope} AND t.order_id=?", (*parameters, order_id)
    ).fetchone()
    if row is None:
        fail("not_found", 404)
    return row


def ticket_json(row):
    def attachment(slot):
        return url_for(".view_image", order_id=row["order_id"], slot=slot)

    return {
        "id": row["order_id"], "region": row["region"], "school": row["school"],
        "device": row["device"], "supervisor": row["reporter"], "sla": row["sla"],
        "details": row["details"], "status": PHASES[row["phase"]], "phase": row["phase"],
        "date": row["created_at"], "updatedAt": row["updated_at"], "version": row["version"],
        "techComment": row["tech_comment"], "completedBy": row["completed_by"],
        "rejectionReason": row["rejection_reason"],
        "assignedTech": row["assigned_username"] or "", "assignedTechName": row["assigned_name"] or "",
        "image": attachment("report") if row["has_report"] else "",
        "techImage": attachment("technician") if row["has_tech_image"] else "",
    }


def ticket_query():
    scope, parameters = ticket_scope()
    clauses = [scope]
    arguments = list(parameters)
    region = request.args.get("region", "")
    if region and region != "all":
        clauses.append("r.name=?")
        arguments.append(text_field(region, 80, key=True))
    status = request.args.get("status", "")
    if status == "review":
        clauses.append("t.phase IN ('supervisor', 'inspector')")
    elif status and status != "all":
        phase = "open" if status == "pending" else PHASE_BY_LABEL.get(status, status)
        if phase not in PHASES:
            fail("invalid_input")
        clauses.append("t.phase=?")
        arguments.append(phase)
    search = text_field(request.args.get("q", ""), 100, optional=True)
    if search:
        clauses.append(
            "instr(lower(t.order_id || ' ' || r.name || ' ' || s.name || ' ' || t.device"
            " || ' ' || t.reporter || ' ' || t.completed_by), lower(?))>0"
        )
        arguments.append(search)
    query = TICKET_SELECT + " WHERE " + " AND ".join(clauses) + " ORDER BY t.id DESC"
    return query, arguments


@bp.get("/tickets")
def tickets():
    return {"tickets": [ticket_json(row) for row in g.db.execute(*ticket_query())]}


def safe_csv_cell(value):
    if value.lstrip("\ufeff \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


@bp.get("/tickets.csv")
def export_tickets():
    require_roles(REPORT_ROLES)
    query, arguments = ticket_query()

    def stream_report():
        output = io.StringIO(newline="")
        output.write("\ufeff")
        writer = csv.writer(output)
        writer.writerow(("أمر العمل", "المنطقة", "المدرسة", "العطل", "الأولوية", "المبلغ", "الفني", "الحالة", "تاريخ الإنشاء"))
        for row in get_db().execute(query, arguments):
            fields = (
                row["order_id"], row["region"], row["school"], row["device"], row["sla"],
                row["reporter"], row["completed_by"], PHASES[row["phase"]], row["created_at"],
            )
            writer.writerow(safe_csv_cell(value) for value in fields)
            if output.tell() >= 16_384:
                yield output.getvalue()
                output.seek(0)
                output.truncate()
        if output.tell():
            yield output.getvalue()

    return Response(
        stream_with_context(stream_report()),
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="maintenance-tickets.csv"'},
    )


def region_name(value):
    name = text_field(value, 80, key=True).upper()
    if name == "ALL" or len(name) > 80:
        fail("invalid_input")
    return name


def get_region(name):
    scope = g.user["region_id"]
    row = g.db.execute(
        "SELECT id, name FROM regions WHERE name=? AND active=1 AND (? IS NULL OR id=?)",
        (name, scope, scope),
    ).fetchone()
    if row is None:
        fail("not_found", 404)
    return row


def get_school(region, name):
    row = g.db.execute(
        "SELECT id, name FROM schools WHERE region_id=? AND name=? AND active=1",
        (region["id"], name),
    ).fetchone()
    if row is None:
        fail("not_found", 404)
    return row


@bp.get("/regions")
def regions():
    scope = g.user["region_id"]
    rows = g.db.execute(
        """SELECT r.name AS region, s.name AS school FROM regions r
           LEFT JOIN schools s ON s.region_id=r.id AND s.active=1
           WHERE r.active=1 AND (? IS NULL OR r.id=?) ORDER BY r.id, s.id""",
        (scope, scope),
    )
    result = {}
    for row in rows:
        schools = result.setdefault(row["region"], [])
        if row["school"] is not None:
            schools.append(row["school"])
    return {"regions": result}


@bp.post("/regions")
def add_region():
    require_roles({"admin"})
    if g.user["region_id"] is not None:
        fail("forbidden", 403)
    name = region_name(body().get("name"))
    try:
        with write():
            archived = g.db.execute("SELECT id FROM regions WHERE name=? AND active=0", (name,)).fetchone()
            if archived:
                g.db.execute("UPDATE regions SET active=1 WHERE id=?", (archived["id"],))
                audit("REGION_RESTORED", details=name, region_id=archived["id"])
            else:
                cursor = g.db.execute("INSERT INTO regions (name) VALUES (?)", (name,))
                audit("REGION_CREATED", details=name, region_id=cursor.lastrowid)
    except sqlite3.IntegrityError:
        fail("conflict", 409)
    return {"ok": True}


@bp.patch("/regions/<name>")
def rename_region(name):
    require_roles({"admin"})
    new_name = region_name(body().get("name"))
    try:
        with write():
            region = get_region(name)
            g.db.execute("UPDATE regions SET name=? WHERE id=?", (new_name, region["id"]))
            audit("REGION_RENAMED", details=f'{region["name"]} ← {new_name}', region_id=region["id"])
    except sqlite3.IntegrityError:
        fail("conflict", 409)
    return {"ok": True}


@bp.delete("/regions/<name>")
def archive_region(name):
    require_roles({"admin"})
    with write():
        region = get_region(name)
        g.db.execute("UPDATE regions SET active=0 WHERE id=?", (region["id"],))
        g.db.execute("DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE region_id=?)", (region["id"],))
        audit("REGION_ARCHIVED", details=region["name"], region_id=region["id"])
    return {"ok": True}


@bp.post("/regions/<name>/schools")
def add_school(name):
    require_roles({"admin"})
    school = text_field(body().get("name"), 180, key=True)
    try:
        with write():
            region = get_region(name)
            archived = g.db.execute(
                "SELECT id FROM schools WHERE region_id=? AND name=? AND active=0", (region["id"], school)
            ).fetchone()
            if archived:
                g.db.execute("UPDATE schools SET active=1 WHERE id=?", (archived["id"],))
                audit("SCHOOL_RESTORED", details=school, region_id=region["id"])
            else:
                g.db.execute(
                    "INSERT INTO schools (region_id, name, code) VALUES (?, ?, ?)",
                    (region["id"], school, school_code(school)),
                )
                audit("SCHOOL_CREATED", details=school, region_id=region["id"])
    except sqlite3.IntegrityError:
        fail("conflict", 409)
    return {"ok": True}


@bp.patch("/regions/<name>/schools/<school_name>")
def rename_school(name, school_name):
    require_roles({"admin"})
    new_name = text_field(body().get("name"), 180, key=True)
    try:
        with write():
            region = get_region(name)
            school = get_school(region, school_name)
            g.db.execute(
                "UPDATE schools SET name=?, code=? WHERE id=?",
                (new_name, school_code(new_name), school["id"]),
            )
            audit("SCHOOL_UPDATED", details=f'{school["name"]} ← {new_name}', region_id=region["id"])
    except sqlite3.IntegrityError:
        fail("conflict", 409)
    return {"ok": True}


@bp.delete("/regions/<name>/schools/<school_name>")
def archive_school(name, school_name):
    require_roles({"admin"})
    with write():
        region = get_region(name)
        school = get_school(region, school_name)
        g.db.execute("UPDATE schools SET active=0 WHERE id=?", (school["id"],))
        audit("SCHOOL_ARCHIVED", details=school["name"], region_id=region["id"])
    return {"ok": True}


def order_number(value):
    if value and not TICKET_ID.fullmatch(value):
        fail("invalid_input")
    return value


def creation_hash(fields, image):
    record = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(record)
    if image:
        digest.update(image)
    return digest.hexdigest()


def put_image(ticket_id, slot, image):
    if image:
        g.db.execute(
            """INSERT INTO ticket_images(ticket_id, slot, data) VALUES (?, ?, ?)
               ON CONFLICT(ticket_id, slot) DO UPDATE SET data=excluded.data""",
            (ticket_id, slot, image),
        )


@bp.post("/tickets")
def create_ticket():
    require_roles(TICKET_CREATORS)
    data = body()
    order = order_number(text_field(data.get("id", ""), 64, optional=True))
    region_name_input = text_field(data.get("region"), 80, key=True)
    school_name_input = text_field(data.get("school"), 180, key=True)
    device = text_field(data.get("device"), 120)
    reporter = text_field(data.get("supervisor"), 120)
    sla = text_field(data.get("sla"), 10)
    allow_duplicate = data.get("allowDuplicate", False)
    request_key = data.get("requestId")
    if sla not in SLA_LEVELS or type(allow_duplicate) is not bool:
        fail("invalid_input")
    if request_key is not None and (not isinstance(request_key, str) or not REQUEST_ID.fullmatch(request_key)):
        fail("invalid_input")
    image = image_bytes(data.get("image"))
    fingerprint = creation_hash([order, region_name_input, school_name_input, device, reporter, sla], image)
    try:
        with write():
            if request_key is not None:
                previous = g.db.execute(
                    "SELECT order_id, request_hash FROM tickets WHERE created_by=? AND request_key=?",
                    (g.user["id"], request_key),
                ).fetchone()
                if previous:
                    prior = select_ticket(previous["order_id"])
                    if previous["request_hash"] != fingerprint:
                        fail("conflict", 409)
                    return {"ticket": ticket_json(prior)}
            region = get_region(region_name_input)
            school = get_school(region, school_name_input)
            existing = g.db.execute(
                "SELECT 1 FROM tickets WHERE school_id=? AND device=? AND phase<>'closed' LIMIT 1",
                (school["id"], device),
            ).fetchone()
            if existing and not allow_duplicate:
                fail("duplicate_ticket", 409)
            order = order or f"ORD-{uuid.uuid4().hex[:16].upper()}"
            cursor = g.db.execute(
                """INSERT INTO tickets
                   (order_id, school_id, device, reporter, sla, created_by, request_key, request_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (order, school["id"], device, reporter, sla, g.user["id"], request_key, fingerprint),
            )
            put_image(cursor.lastrowid, "report", image)
            audit("TICKET_CREATED", order, region_id=region["id"])
            return {"ticket": ticket_json(select_ticket(order))}
    except sqlite3.IntegrityError:
        fail("conflict", 409)


@bp.get("/tickets/<order_id>/image/<slot>")
def view_image(order_id, slot):
    if slot not in {"report", "technician"} or not TICKET_ID.fullmatch(order_id):
        fail("not_found", 404)
    scope, parameters = ticket_scope()
    row = g.db.execute(
        f"""SELECT i.data FROM ticket_images i
            JOIN tickets t ON t.id=i.ticket_id JOIN schools s ON s.id=t.school_id
            JOIN regions r ON r.id=s.region_id
            WHERE {scope} AND t.order_id=? AND i.slot=?""",
        (*parameters, order_id, slot),
    ).fetchone()
    if row is None:
        fail("not_found", 404)
    return Response(
        row["data"],
        mimetype="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def technician_rows(region_id, username=None):
    query = """SELECT id, username, name FROM users
               WHERE role='tech' AND active=1 AND (region_id IS NULL OR region_id=?)"""
    if username is not None:
        return g.db.execute(query + " AND username=?", (region_id, username))
    return g.db.execute(query + " ORDER BY name, username", (region_id,))


@bp.get("/tickets/<order_id>/technicians")
def technicians(order_id):
    require_roles(SUPERVISOR_ROLES)
    ticket = select_ticket(order_id)
    eligible = [
        {"username": row["username"], "name": row["name"]}
        for row in technician_rows(ticket["region_id"])
    ]
    return {"technicians": eligible}


ACTIONS = {
    "tech_progress": (TECHNICIAN_ROLES, "open", "open", "TECH_PROGRESS"),
    "tech_submit": (TECHNICIAN_ROLES, "open", "supervisor", "TECH_REPORT_SUBMIT"),
    "supervisor_approve": (SUPERVISOR_ROLES, "supervisor", "inspector", "SUPERVISOR_APPROVE"),
    "supervisor_reject": (SUPERVISOR_ROLES, "supervisor", "open", "SUPERVISOR_REJECT"),
    "inspector_close": (INSPECTOR_ROLES, "inspector", "closed", "INSPECTOR_FINAL_CLOSE"),
    "assign_technician": (SUPERVISOR_ROLES, "open", "open", "TECH_ASSIGNED"),
}


@bp.post("/tickets/<order_id>/action")
def ticket_action(order_id):
    data = body()
    action = text_field(data.get("action"), 40)
    if action not in ACTIONS:
        fail("invalid_input")
    roles, expected_phase, new_phase, event = ACTIONS[action]
    require_roles(roles)
    version = data.get("version")
    if type(version) is not int or version < 1:
        fail("invalid_input")
    comment = None
    image = None
    if action in {"tech_progress", "tech_submit"}:
        if "comment" in data:
            comment = text_field(data["comment"], 4000, optional=True, multiline=True)
        image = image_bytes(data.get("image"))

    with write():
        ticket = select_ticket(order_id)
        if ticket["version"] != version or ticket["phase"] != expected_phase:
            fail("conflict", 409)

        completed_by = ticket["completed_by"]
        rejection = ticket["rejection_reason"]
        assigned = ticket["assigned_to"]
        details = ""
        if action == "supervisor_reject":
            rejection = text_field(data.get("reason"), 500, multiline=True)
            details = rejection
        elif action == "tech_submit":
            completed_by = g.user["name"]
            rejection = ""
        elif action == "assign_technician":
            username = text_field(data.get("username", ""), 80, optional=True)
            assigned = None
            if username:
                eligible = technician_rows(ticket["region_id"], username).fetchone()
                if eligible is None:
                    fail("not_found", 404)
                assigned = eligible["id"]
            details = username

        g.db.execute(
            """UPDATE tickets SET phase=?, tech_comment=?, rejection_reason=?, completed_by=?,
               assigned_to=?, version=version+1, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id=?""",
            (new_phase, ticket["tech_comment"] if comment is None else comment,
             rejection, completed_by, assigned, ticket["id"]),
        )
        put_image(ticket["id"], "technician", image)
        audit(event, order_id, details, region_id=ticket["region_id"])
        return {"ticket": ticket_json(select_ticket(order_id))}


@bp.get("/audit")
def audit_logs():
    require_roles(REPORT_ROLES)
    scope = g.user["region_id"]
    rows = g.db.execute(
        """SELECT timestamp, username, role, event_type AS eventType, order_id AS orderId, details
           FROM audit_log WHERE (? IS NULL OR region_id=?) ORDER BY id DESC LIMIT 50""",
        (scope, scope),
    )
    return {"logs": [dict(row) for row in rows]}
