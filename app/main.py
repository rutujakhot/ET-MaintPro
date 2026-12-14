import csv
import io
import re
import secrets
import smtplib
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from email.message import EmailMessage
from typing import Annotated
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import qrcode
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, Field
from qrcode.image.svg import SvgPathImage
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import Base, SessionLocal, engine, get_db
from app.models import (
    Attendance,
    AuditLog,
    Breakdown,
    BreakdownClosure,
    BreakdownEvent,
    Department,
    Machine,
    Notification,
    Phenomenon,
    Plant,
    SpareConsumption,
    SparePart,
    SpareStockTransaction,
    User,
    UserSession,
)
from app.security import (
    create_session,
    get_current_user,
    hash_password,
    require_csrf,
    require_roles,
    token_digest,
    utc_now,
    verify_password,
)

@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.environment == "development":
        Base.metadata.create_all(bind=engine)
        with SessionLocal() as db:
            for code in ("ET-1", "ET-2", "TVM"):
                if db.scalar(select(Plant).where(Plant.code == code)) is None:
                    db.add(Plant(code=code, name=code, timezone="Asia/Kolkata"))
            for name in PHENOMENA_SEED:
                if db.scalar(select(Phenomenon).where(Phenomenon.name == name)) is None:
                    db.add(Phenomenon(name=name))
            db.commit()
    yield


app = FastAPI(title="ET MaintPro", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

PHENOMENA_SEED = (
    "Coolant leakage",
    "Lubrication oil leakage",
    "Hydraulic oil leakage",
    "Pneumatic leakage",
    "Abnormal noise or vibration",
    "Spindle problem",
    "Servo or axis problem",
    "Electrical fault",
    "Sensor fault",
    "PLC or CNC alarm",
    "Tool changer problem",
    "Chuck or fixture problem",
    "Coolant system failure",
    "Temperature or overheating",
    "Machine not starting",
    "Safety interlock issue",
    "Other",
)
ROLES = {"administrator", "manager", "technician", "operator"}
ACTIVE_STATUSES = ("open", "acknowledged", "in_progress")
STATUS_TRANSITIONS = {
    "open": {"acknowledged"},
    "acknowledged": {"in_progress"},
    "in_progress": set(),
    "restored": {"closed"},
    "closed": set(),
}
MACHINE_IMPORT_MAX_BYTES = 5 * 1024 * 1024
MACHINE_IMPORT_MAX_ROWS = 1000
MACHINE_IMPORT_HEADERS = {
    "sr_no": {"sr_no"},
    "machine_number": {"machine_number", "machine_no"},
    "name": {"name", "machine_name"},
    "year_of_commissioning": {"year_of_comm", "year_of_commissioning", "year"},
    "plant_code": {"plant", "plant_code"},
    "department": {"department"},
    "manufacturer": {"manufacturer", "make"},
    "model": {"model"},
    "serial_number": {"serial_number", "serial_no"},
    "location": {"location"},
    "ranking": {"ranking"},
    "criticality": {"criticality"},
}


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class MachineBody(BaseModel):
    machine_number: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._ -]+$")
    name: str = Field(min_length=1, max_length=160)
    sr_no: int | None = Field(default=None, ge=1)
    year_of_commissioning: str | None = Field(default=None, max_length=32)
    plant_id: int
    department_id: int | None = None
    manufacturer: str | None = Field(default=None, max_length=160)
    model: str | None = Field(default=None, max_length=160)
    serial_number: str | None = Field(default=None, max_length=160)
    location: str | None = Field(default=None, max_length=160)
    ranking: str | None = Field(default=None, pattern=r"^[ABC]$")
    criticality: str = "medium"


class UserBody(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=12, max_length=256)
    role: str
    email: str | None = Field(default=None, max_length=254)
    plant_id: int | None = None
    department_id: int | None = None


class UserUpdateBody(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)
    password: str | None = Field(default=None, min_length=12, max_length=256)
    role: str
    email: str | None = Field(default=None, max_length=254)
    plant_id: int | None = None
    department_id: int | None = None
    notification_enabled: bool


class BreakdownBody(BaseModel):
    machine_qr_token: str = Field(min_length=20, max_length=64)
    phenomenon_id: int
    priority: str
    description: str = Field(min_length=2, max_length=4000)
    confirm_duplicate: bool = False


class StatusBody(BaseModel):
    status: str
    notes: str | None = Field(default=None, max_length=2000)


class AssignBody(BaseModel):
    technician_id: str
    notes: str | None = Field(default=None, max_length=2000)


class AttendanceBody(BaseModel):
    notes: str | None = Field(default=None, max_length=2000)


class ConsumptionBody(BaseModel):
    spare_part_id: str
    quantity: int = Field(gt=0, le=100000)


class ClosureBody(BaseModel):
    confirmed_reason: str = Field(min_length=2, max_length=4000)
    root_cause: str = Field(min_length=2, max_length=4000)
    corrective_action: str = Field(min_length=2, max_length=4000)
    preventive_action: str | None = Field(default=None, max_length=4000)
    discipline: str = Field(min_length=1, max_length=32)
    classification: str
    handover_at: datetime
    remarks: str | None = Field(default=None, max_length=4000)
    spares: list[ConsumptionBody] = Field(default_factory=list, max_length=50)


class SpareBody(BaseModel):
    part_number: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=160)
    unit: str = Field(default="each", max_length=32)
    opening_stock: int = Field(default=0, ge=0)
    minimum_stock: int = Field(default=0, ge=0)


class PhenomenonBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class PlantBody(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=120)
    timezone: str = Field(default="Asia/Kolkata", max_length=64)


class DepartmentBody(BaseModel):
    plant_id: int
    name: str = Field(min_length=1, max_length=120)


def local_time(value: datetime | None, tz_name: str = "Asia/Kolkata") -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ZoneInfo(tz_name)).isoformat()


def normalized_utc(value: datetime, require_timezone: bool = False) -> datetime:
    if value.tzinfo is None and require_timezone:
        raise HTTPException(422, "Timestamp must include a timezone.")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def machine_dict(machine: Machine, db: Session) -> dict:
    plant = db.get(Plant, machine.plant_id)
    department = db.get(Department, machine.department_id) if machine.department_id else None
    return {
        "id": machine.id,
        "machine_number": machine.machine_number,
        "name": machine.name,
        "sr_no": machine.sr_no,
        "year_of_commissioning": machine.year_of_commissioning,
        "plant_id": machine.plant_id,
        "plant": plant.code if plant else "Unknown",
        "department_id": machine.department_id,
        "department": department.name if department else "",
        "make": machine.manufacturer,
        "manufacturer": machine.manufacturer,
        "model": machine.model,
        "serial_number": machine.serial_number,
        "location": machine.location,
        "ranking": machine.ranking,
        "criticality": machine.criticality,
        "status": machine.status,
        "qr_token": machine.qr_token,
        "is_active": machine.is_active,
    }


def machine_import_header(value: object) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().casefold()).strip("_")
    for field, aliases in MACHINE_IMPORT_HEADERS.items():
        if normalized in aliases:
            return field
    return ""


def machine_import_cell(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip() if value is not None else ""


def import_machine_rows(contents: bytes, db: Session, actor_id: str) -> int:
    try:
        workbook = load_workbook(io.BytesIO(contents), read_only=True, data_only=True, keep_links=False)
    except (BadZipFile, InvalidFileException, ParseError, OSError, ValueError) as exc:
        raise HTTPException(422, "The uploaded file is not a valid .xlsx workbook.") from exc

    try:
        if not workbook.worksheets:
            raise HTTPException(422, "The workbook does not contain a worksheet.")
        plants = db.scalars(select(Plant).where(Plant.is_active.is_(True))).all()
        plants_by_code = {plant.code.casefold(): plant for plant in plants}
        plants_by_name: dict[str, list[Plant]] = {}
        for plant in plants:
            plants_by_name.setdefault(plant.name.casefold(), []).append(plant)
        departments = db.scalars(select(Department).where(Department.is_active.is_(True))).all()
        departments_by_plant = {(department.plant_id, department.name.casefold()): department for department in departments}

        def find_plant(value: str) -> Plant | None:
            value = value.strip()
            plant = plants_by_code.get(value.casefold())
            if plant is not None:
                return plant
            matches = plants_by_name.get(value.casefold(), [])
            if len(matches) == 1:
                return matches[0]
            normalized = re.sub(r"[^a-z0-9]", "", value.casefold())
            matches = [
                candidate
                for candidate in plants
                if re.sub(r"[^a-z0-9]", "", candidate.code.casefold()) == normalized
                or re.sub(r"[^a-z0-9]", "", candidate.name.casefold()) == normalized
            ]
            if len(matches) == 1:
                return matches[0]
            shop_code = re.search(r"\bet\s*0*(\d+)\b", value, re.IGNORECASE)
            if shop_code:
                code = f"et-{int(shop_code.group(1))}"
                return plants_by_code.get(code)
            return None

        def sheet_metadata(sheet) -> tuple[str, int]:
            shop = ""
            revision_number = -1
            for values in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 12), values_only=True):
                for index, value in enumerate(values):
                    label = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().casefold()).strip("_")
                    next_value = machine_import_cell(values[index + 1]) if index + 1 < len(values) else ""
                    if label == "shop":
                        shop = next_value
                    elif label in {"rev_no", "revision_no"}:
                        try:
                            revision_number = int(float(next_value))
                        except ValueError:
                            revision_number = -1
            return shop, revision_number

        def find_header(sheet) -> tuple[int, dict[str, int], list[str]] | None:
            for row_number, values in enumerate(
                sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 15), values_only=True),
                start=1,
            ):
                columns: dict[str, int] = {}
                unknown_headers: list[str] = []
                for index, value in enumerate(values):
                    if value is None or not str(value).strip():
                        continue
                    field = machine_import_header(value)
                    if not field:
                        unknown_headers.append(str(value).strip())
                    elif field in columns:
                        raise HTTPException(422, f"The workbook has duplicate columns for {field.replace('_', ' ')}.")
                    else:
                        columns[field] = index
                if {"machine_number", "name"}.issubset(columns):
                    return row_number, columns, unknown_headers
            return None

        explicit_sheets = []
        native_sheets = []
        for sheet in workbook.worksheets:
            header = find_header(sheet)
            if header is None:
                continue
            header_row, columns, unknown_headers = header
            if unknown_headers:
                raise HTTPException(422, f"Unsupported column(s): {', '.join(unknown_headers[:10])}.")
            if "plant_code" in columns:
                missing_headers = {"machine_number", "name", "plant_code"} - columns.keys()
                if missing_headers:
                    labels = ", ".join(sorted(field.replace("_", " ") for field in missing_headers))
                    raise HTTPException(422, f"Required column(s) missing: {labels}.")
                explicit_sheets.append((sheet, header_row, columns, None))
                continue
            required_native_headers = {
                "machine_number",
                "name",
                "year_of_commissioning",
                "manufacturer",
                "location",
            }
            if not required_native_headers.issubset(columns):
                continue
            shop, revision_number = sheet_metadata(sheet)
            plant = find_plant(shop) if shop else find_plant(sheet.title)
            if plant is None:
                continue
            native_sheets.append((sheet, header_row, columns, plant, revision_number))

        if native_sheets:
            latest_sheets = []
            by_plant: dict[int, list[tuple]] = {}
            for item in native_sheets:
                by_plant.setdefault(item[3].id, []).append(item)
            for candidates in by_plant.values():
                latest_revision = max(item[4] for item in candidates)
                latest = [item for item in candidates if item[4] == latest_revision]
                if len(latest) > 1:
                    names = ", ".join(item[0].title for item in latest)
                    raise HTTPException(422, f"Multiple latest machine-list worksheets found for this plant: {names}.")
                latest_sheets.extend(latest)
            sources = [(sheet, header_row, columns, plant, True) for sheet, header_row, columns, plant, _ in latest_sheets]
        else:
            sources = [(sheet, header_row, columns, None, False) for sheet, header_row, columns, _ in explicit_sheets]
        if not sources:
            raise HTTPException(422, "No supported machine-list worksheet was found in the workbook.")

        machines: list[Machine] = []
        errors: list[str] = []
        imported_numbers: set[str] = set()
        processed_rows = 0
        for sheet, header_row, columns, sheet_plant, is_native in sources:
            if sheet.max_row > MACHINE_IMPORT_MAX_ROWS + header_row:
                raise HTTPException(422, f"Worksheet '{sheet.title}' exceeds the {MACHINE_IMPORT_MAX_ROWS}-row limit.")
            if max(columns.values(), default=0) >= 64:
                raise HTTPException(422, f"Worksheet '{sheet.title}' contains too many columns.")
            for row_number, values in enumerate(
                sheet.iter_rows(min_row=header_row + 1, values_only=True),
                start=header_row + 1,
            ):
                if not any(value is not None and str(value).strip() for value in values):
                    continue
                processed_rows += 1
                if processed_rows > MACHINE_IMPORT_MAX_ROWS:
                    errors.append(f"Workbook exceeds the {MACHINE_IMPORT_MAX_ROWS}-row limit.")
                    break

                def value_for(field: str) -> str:
                    index = columns.get(field)
                    return machine_import_cell(values[index]) if index is not None and index < len(values) else ""

                machine_number = re.sub(r"\s+", " ", value_for("machine_number")).strip().upper()
                name = value_for("name")
                plant_value = value_for("plant_code")
                year_of_commissioning = value_for("year_of_commissioning") or None
                department_value = value_for("department")
                manufacturer = value_for("manufacturer") or None
                model = value_for("model") or None
                serial_number = value_for("serial_number") or None
                location = value_for("location") or None
                ranking = value_for("ranking").upper() or None
                criticality = value_for("criticality").casefold() or "medium"
                row_errors: list[str] = []

                if is_native and not machine_number and not name:
                    continue
                if is_native and not machine_number and not value_for("sr_no") and not any(
                    (year_of_commissioning, manufacturer, location, ranking)
                ):
                    continue

                if not machine_number:
                    row_errors.append("machine number is required")
                elif len(machine_number) > 64 or not re.fullmatch(r"[A-Z0-9._ -]+", machine_number):
                    row_errors.append("machine number must be at most 64 characters and use letters, numbers, spaces, '.', '_' or '-'")
                elif machine_number in imported_numbers:
                    row_errors.append(f"machine number {machine_number} is repeated in the workbook")

                if not name:
                    row_errors.append("machine name is required")
                elif len(name) > 160:
                    row_errors.append("machine name must be at most 160 characters")

                plant = find_plant(plant_value) if plant_value else sheet_plant
                if plant is None:
                    row_errors.append(f"plant '{plant_value}' was not found or is inactive")

                department_id = None
                if department_value and plant is not None:
                    department = departments_by_plant.get((plant.id, department_value.casefold()))
                    if department is None:
                        row_errors.append(f"department '{department_value}' was not found for plant {plant.code}")
                    else:
                        department_id = department.id

                sr_no = None
                sr_no_value = value_for("sr_no")
                if sr_no_value:
                    try:
                        sr_no = int(float(sr_no_value))
                        if float(sr_no_value) != sr_no or sr_no < 1:
                            raise ValueError
                    except ValueError:
                        row_errors.append("SR. NO. must be a positive whole number")

                if year_of_commissioning and len(year_of_commissioning) > 32:
                    row_errors.append("year of commissioning must be at most 32 characters")
                if ranking and ranking not in {"A", "B", "C"}:
                    row_errors.append("ranking must be A, B, or C")
                for field, text, max_length in (
                    ("make", manufacturer, 160),
                    ("model", model, 160),
                    ("serial number", serial_number, 160),
                    ("location", location, 160),
                ):
                    if text and len(text) > max_length:
                        row_errors.append(f"{field} must be at most {max_length} characters")
                if criticality not in {"low", "medium", "high", "critical"}:
                    row_errors.append("criticality must be low, medium, high, or critical")

                if row_errors:
                    errors.append(f"Worksheet '{sheet.title}' row {row_number}: {', '.join(row_errors)}.")
                    continue

                imported_numbers.add(machine_number)
                machines.append(
                    Machine(
                        machine_number=machine_number,
                        name=name,
                        sr_no=sr_no,
                        year_of_commissioning=year_of_commissioning,
                        plant_id=plant.id,
                        department_id=department_id,
                        manufacturer=manufacturer,
                        model=model,
                        serial_number=serial_number,
                        location=location,
                        ranking=ranking,
                        criticality=criticality,
                    )
                )

        if not machines and not errors:
            errors.append("The worksheet contains no machine rows.")

        if machines:
            existing_numbers = {
                number.upper()
                for number in db.scalars(
                    select(Machine.machine_number).where(
                        func.upper(Machine.machine_number).in_([machine.machine_number for machine in machines])
                    )
                ).all()
            }
            for machine in machines:
                if machine.machine_number in existing_numbers:
                    errors.append(f"Machine number {machine.machine_number} is already registered.")

        if errors:
            displayed_errors = errors[:50]
            remaining = len(errors) - len(displayed_errors)
            detail = " ".join(displayed_errors)
            if remaining:
                detail += f" And {remaining} more row error(s)."
            raise HTTPException(422, detail)

        db.add_all(machines)
        try:
            db.flush()
            for machine in machines:
                audit(db, actor_id, "machine.created", "machine", machine.id)
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "A machine number is already registered; no machines were imported.") from exc
        return len(machines)
    finally:
        workbook.close()


def breakdown_dict(ticket: Breakdown, db: Session) -> dict:
    machine = ticket.machine
    plant = db.get(Plant, machine.plant_id)
    department = db.get(Department, machine.department_id) if machine.department_id else None
    event_rows = db.scalars(
        select(BreakdownEvent)
        .where(BreakdownEvent.breakdown_id == ticket.id)
        .order_by(BreakdownEvent.occurred_at)
    ).all()
    attendance_rows = db.scalars(
        select(Attendance)
        .where(Attendance.breakdown_id == ticket.id)
        .order_by(Attendance.attended_at)
    ).all()
    first_attendance = attendance_rows[0].attended_at if attendance_rows else None
    consumed = db.scalars(
        select(SpareConsumption).where(SpareConsumption.breakdown_id == ticket.id)
    ).all()
    closure = ticket.closure
    tz_name = plant.timezone if plant else "Asia/Kolkata"
    return {
        "id": ticket.id,
        "ticket_number": ticket.ticket_number,
        "machine_id": machine.id,
        "machine_number": machine.machine_number,
        "machine_name": machine.name,
        "plant": plant.code if plant else "",
        "department": department.name if department else "",
        "phenomenon": ticket.phenomenon.name,
        "phenomenon_id": ticket.phenomenon_id,
        "priority": ticket.priority,
        "description": ticket.description,
        "status": ticket.status,
        "classification": ticket.classification,
        "reported_at": local_time(ticket.reported_at, tz_name),
        "first_attended_at": local_time(first_attendance, tz_name),
        "response_minutes": (
            int((normalized_utc(first_attendance) - normalized_utc(ticket.reported_at)).total_seconds() // 60)
            if first_attendance
            else None
        ),
        "reporter": ticket.reporter.display_name,
        "assigned_to": ticket.assigned_to.display_name if ticket.assigned_to else None,
        "attendances": [
            {
                "technician": item.technician.display_name,
                "attended_at": local_time(item.attended_at, tz_name),
                "notes": item.notes,
            }
            for item in attendance_rows
        ],
        "events": [
            {
                "type": item.event_type,
                "previous_status": item.previous_status,
                "new_status": item.new_status,
                "notes": item.notes,
                "user": item.user.display_name,
                "occurred_at": local_time(item.occurred_at, tz_name),
            }
            for item in event_rows
        ],
        "closure": (
            {
                "confirmed_reason": closure.confirmed_reason,
                "root_cause": closure.root_cause,
                "corrective_action": closure.corrective_action,
                "preventive_action": closure.preventive_action,
                "discipline": closure.discipline,
                "handover_at": local_time(closure.handover_at, tz_name),
                "closed_at": local_time(closure.closed_at, tz_name),
                "remarks": closure.remarks,
            }
            if closure
            else None
        ),
        "restoration_minutes": (
            int((normalized_utc(closure.handover_at) - normalized_utc(ticket.reported_at)).total_seconds() // 60)
            if closure
            else None
        ),
        "spares": [
            {
                "part_number": item.spare_part.part_number,
                "name": item.spare_part.name,
                "quantity": item.quantity,
                "unit": item.unit,
            }
            for item in consumed
        ],
    }


def audit(db: Session, actor_id: str, action: str, entity_type: str, entity_id: str, details: str | None = None):
    db.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details,
            occurred_at=utc_now(),
        )
    )


def scope_tickets(query, user: User):
    if user.role == "operator":
        return query.where(Breakdown.reported_by_id == user.id)
    if user.role != "administrator" and user.plant_id:
        machine_ids = select(Machine.id).where(Machine.plant_id == user.plant_id)
        return query.where(Breakdown.machine_id.in_(machine_ids))
    return query


def send_email(recipient: User, subject: str, body: str) -> tuple[str, str | None]:
    if not recipient.email:
        return "not_configured", "Recipient email address is not configured."
    if not settings.smtp_configured:
        return "not_configured", "SMTP is not configured."
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.smtp_from
    message["To"] = recipient.email
    message.set_content(body)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as client:
            if settings.smtp_starttls:
                client.starttls()
            if settings.smtp_username:
                client.login(settings.smtp_username, settings.smtp_password)
            client.send_message(message)
        return "delivered", None
    except (OSError, smtplib.SMTPException) as exc:
        return "failed", str(exc)[:1000]


def notify_breakdown(ticket: Breakdown, db: Session):
    machine = ticket.machine
    recipient_query = select(User).where(
        User.is_active.is_(True),
        User.notification_enabled.is_(True),
        User.role.in_(("administrator", "manager", "technician")),
        or_(User.plant_id.is_(None), User.plant_id == machine.plant_id),
        or_(User.department_id.is_(None), User.department_id == machine.department_id),
    )
    recipients = db.scalars(recipient_query).all()
    plant = db.get(Plant, machine.plant_id)
    phenomenon = ticket.phenomenon.name
    subject = f"{ticket.priority.upper()} BREAKDOWN ALERT - {ticket.ticket_number}"
    message_body = (
        f"BREAKDOWN ALERT\nTicket: {ticket.ticket_number}\nMachine: {machine.machine_number}\n"
        f"Plant: {plant.code if plant else ''}\nPhenomenon: {phenomenon}\n"
        f"Priority: {ticket.priority.upper()}\nReported: {ticket.reported_at.isoformat()}\n"
        f"Description: {ticket.description}\nOpen: {settings.public_base_url}/?ticket={ticket.id}"
    )
    for recipient in recipients:
        db.add(
            Notification(
                breakdown_id=ticket.id,
                recipient_id=recipient.id,
                channel="in_app",
                status="delivered",
                attempted_at=utc_now(),
                delivered_at=utc_now(),
            )
        )
        email_status, error = send_email(recipient, subject, message_body)
        db.add(
            Notification(
                breakdown_id=ticket.id,
                recipient_id=recipient.id,
                channel="email",
                status=email_status,
                attempted_at=utc_now(),
                delivered_at=utc_now() if email_status == "delivered" else None,
                error=error,
            )
        )


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    csrf_token = request.cookies.get("et_maintpro_csrf") or secrets.token_urlsafe(32)
    response = templates.TemplateResponse(request, "index.html", {"csrf_token": csrf_token})
    if not request.cookies.get("et_maintpro_csrf"):
        response.set_cookie(
            "et_maintpro_csrf",
            csrf_token,
            secure=settings.cookie_secure,
            httponly=False,
            samesite="strict",
            max_age=86400,
            path="/",
        )
    return response


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(1))
    return {"status": "ok", "database": "connected"}


@app.get("/machine/{qr_token}/report", response_class=HTMLResponse)
def qr_report(request: Request, qr_token: str):
    csrf_token = request.cookies.get("et_maintpro_csrf") or secrets.token_urlsafe(32)
    response = templates.TemplateResponse(
        request, "index.html", {"csrf_token": csrf_token}
    )
    if not request.cookies.get("et_maintpro_csrf"):
        response.set_cookie(
            "et_maintpro_csrf",
            csrf_token,
            secure=settings.cookie_secure,
            httponly=False,
            samesite="strict",
            max_age=86400,
            path="/",
        )
    return response


@app.post("/api/auth/login", dependencies=[Depends(require_csrf)])
def login(body: LoginBody, response: Response, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.username == body.username))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Username or password is incorrect.")
    db.query(UserSession).filter(UserSession.expires_at < utc_now()).delete()
    token, expires_at = create_session(db, user)
    db.commit()
    response.set_cookie(
        "et_maintpro_session",
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        max_age=max(0, int((expires_at - utc_now()).total_seconds())),
        path="/",
    )
    return {"user": {"id": user.id, "username": user.username, "name": user.display_name, "role": user.role}}


@app.post("/api/auth/logout", dependencies=[Depends(require_csrf)])
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get("et_maintpro_session")
    if token:
        session = db.get(UserSession, token_digest(token))
        if session:
            db.delete(session)
            db.commit()
    response.delete_cookie("et_maintpro_session", path="/", httponly=True, samesite="strict")
    return {"ok": True}


@app.get("/api/auth/me")
def who_am_i(user: User = Depends(get_current_user)):
    return {
        "id": user.id,
        "username": user.username,
        "name": user.display_name,
        "role": user.role,
        "plant_id": user.plant_id,
        "department_id": user.department_id,
    }


@app.get("/api/plants")
def list_plants(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in {"administrator", "manager"}:
        raise HTTPException(403, "Only managers and administrators can access official downtime reports.")
    plants = db.scalars(select(Plant).where(Plant.is_active.is_(True)).order_by(Plant.code)).all()
    return [{"id": p.id, "code": p.code, "name": p.name, "timezone": p.timezone} for p in plants]


@app.get("/api/departments")
def list_departments(
    plant_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = select(Department).where(Department.is_active.is_(True))
    if plant_id:
        query = query.where(Department.plant_id == plant_id)
    return [{"id": d.id, "name": d.name, "plant_id": d.plant_id} for d in db.scalars(query.order_by(Department.name)).all()]


@app.post("/api/plants", dependencies=[Depends(require_csrf)])
def create_plant(
    body: PlantBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    if not body.code.strip() or not body.name.strip():
        raise HTTPException(422, "Plant code and name cannot be blank.")
    try:
        ZoneInfo(body.timezone)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(422, "Choose a valid IANA timezone.") from exc
    plant = Plant(code=body.code.strip(), name=body.name.strip(), timezone=body.timezone)
    db.add(plant)
    try:
        db.flush()
        audit(db, user.id, "plant.created", "plant", str(plant.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Plant code is already registered.") from exc
    return {"id": plant.id, "code": plant.code, "name": plant.name, "timezone": plant.timezone}


@app.post("/api/departments", dependencies=[Depends(require_csrf)])
def create_department(
    body: DepartmentBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    if not body.name.strip():
        raise HTTPException(422, "Department name cannot be blank.")
    if db.get(Plant, body.plant_id) is None:
        raise HTTPException(422, "Plant does not exist.")
    item = Department(plant_id=body.plant_id, name=body.name.strip())
    db.add(item)
    try:
        db.flush()
        audit(db, user.id, "department.created", "department", str(item.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Department already exists for this plant.") from exc
    return {"id": item.id, "name": item.name, "plant_id": item.plant_id}


@app.get("/api/machines")
def list_machines(
    search: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = select(Machine).where(Machine.is_active.is_(True))
    if search:
        term = f"%{search.strip()}%"
        query = query.where(or_(Machine.machine_number.ilike(term), Machine.name.ilike(term)))
    if user.role != "administrator" and user.plant_id:
        query = query.where(Machine.plant_id == user.plant_id)
    return [machine_dict(m, db) for m in db.scalars(query.order_by(Machine.machine_number).limit(500)).all()]


@app.get("/api/machines/by-qr/{qr_token}")
def machine_from_qr(
    qr_token: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    machine = db.scalar(select(Machine).where(Machine.qr_token == qr_token, Machine.is_active.is_(True)))
    if machine is None:
        raise HTTPException(404, "This QR code is invalid or the machine is inactive.")
    if user.role != "administrator" and user.plant_id and user.plant_id != machine.plant_id:
        raise HTTPException(403, "You cannot report a machine outside your assigned plant.")
    return machine_dict(machine, db)


@app.post("/api/machines", dependencies=[Depends(require_csrf)])
def create_machine(
    body: MachineBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    if body.criticality not in {"low", "medium", "high", "critical"}:
        raise HTTPException(422, "Criticality must be low, medium, high, or critical.")
    if not body.name.strip():
        raise HTTPException(422, "Machine name cannot be blank.")
    if db.get(Plant, body.plant_id) is None:
        raise HTTPException(422, "Plant does not exist.")
    if body.department_id:
        department = db.get(Department, body.department_id)
        if department is None or department.plant_id != body.plant_id:
            raise HTTPException(422, "Department does not exist for the selected plant.")
    values = body.model_dump()
    values["machine_number"] = re.sub(r"\s+", " ", body.machine_number).strip().upper()
    values["name"] = body.name.strip()
    for field in ("year_of_commissioning", "manufacturer", "model", "serial_number", "location"):
        if values[field] is not None:
            values[field] = values[field].strip() or None
    if values["ranking"] is not None:
        values["ranking"] = values["ranking"].upper()
    machine = Machine(**values)
    db.add(machine)
    try:
        db.flush()
        audit(db, user.id, "machine.created", "machine", machine.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Machine number is already registered.") from exc
    return machine_dict(machine, db)


@app.get("/api/machines/import-template.xlsx")
def machine_import_template(_: User = Depends(require_roles("administrator"))):
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Machines"
    worksheet.append(
        [
            "SR. NO.",
            "MACHINE NAME",
            "YEAR OF COMM.",
            "MACHINE NO.",
            "MAKE",
            "LOCATION",
            "RANKING",
            "PLANT CODE",
        ]
    )
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = "A1:H1"
    for column, width in zip("ABCDEFGH", (12, 30, 20, 20, 26, 28, 12, 16)):
        worksheet.column_dimensions[column].width = width
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return Response(
        output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="machine-import-template.xlsx"'},
    )


@app.post("/api/machines/import", dependencies=[Depends(require_csrf)])
def import_machines(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    if not file.filename or not file.filename.casefold().endswith(".xlsx"):
        raise HTTPException(415, "Upload an .xlsx Excel workbook.")
    contents = file.file.read(MACHINE_IMPORT_MAX_BYTES + 1)
    if len(contents) > MACHINE_IMPORT_MAX_BYTES:
        raise HTTPException(413, "The workbook must be 5 MB or smaller.")
    created = import_machine_rows(contents, db, user.id)
    return {"created": created}


@app.patch("/api/machines/{machine_id}/deactivate", dependencies=[Depends(require_csrf)])
def deactivate_machine(
    machine_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    machine = db.get(Machine, machine_id)
    if machine is None:
        raise HTTPException(404, "Machine not found.")
    machine.is_active = False
    audit(db, user.id, "machine.deactivated", "machine", machine.id)
    db.commit()
    return {"ok": True}


@app.get("/api/machines/{machine_id}/qr.svg")
def machine_qr(
    machine_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager")),
):
    machine = db.get(Machine, machine_id)
    if machine is None:
        raise HTTPException(404, "Machine not found.")
    if user.role != "administrator" and user.plant_id and user.plant_id != machine.plant_id:
        raise HTTPException(403, "Machine is outside your assigned plant.")
    target_url = f"{settings.public_base_url}/machine/{machine.qr_token}/report"
    qr = qrcode.QRCode(box_size=8, border=3)
    qr.add_data(target_url)
    qr.make(fit=True)
    output = io.BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(output)
    return Response(
        output.getvalue(),
        media_type="image/svg+xml",
        headers={"Content-Disposition": f'attachment; filename="{machine.machine_number}-QR.svg"'},
    )


@app.get("/api/phenomena")
def list_phenomena(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return [
        {"id": item.id, "name": item.name}
        for item in db.scalars(select(Phenomenon).where(Phenomenon.is_active.is_(True)).order_by(Phenomenon.name)).all()
    ]


@app.post("/api/phenomena", dependencies=[Depends(require_csrf)])
def add_phenomenon(
    body: PhenomenonBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Phenomenon name cannot be blank.")
    item = Phenomenon(name=name)
    db.add(item)
    try:
        db.flush()
        audit(db, user.id, "phenomenon.created", "phenomenon", str(item.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "That phenomenon already exists.") from exc
    return {"id": item.id, "name": item.name}


@app.get("/api/users")
def list_users(db: Session = Depends(get_db), user: User = Depends(require_roles("administrator", "manager"))):
    query = select(User).where(User.is_active.is_(True)).order_by(User.display_name)
    if user.role != "administrator" and user.plant_id:
        query = query.where(or_(User.plant_id == user.plant_id, User.plant_id.is_(None)))
    return [
        {
            "id": item.id,
            "username": item.username,
            "name": item.display_name,
            "role": item.role,
            "plant_id": item.plant_id,
            "department_id": item.department_id,
            **(
                {"email": item.email, "notification_enabled": item.notification_enabled}
                if user.role == "administrator"
                else {}
            ),
        }
        for item in db.scalars(query).all()
    ]


@app.post("/api/users", dependencies=[Depends(require_csrf)])
def create_user(
    body: UserBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    if body.role not in ROLES:
        raise HTTPException(422, "Choose a supported role.")
    if not body.username.strip() or not body.display_name.strip():
        raise HTTPException(422, "Username and display name cannot be blank.")
    if body.plant_id and db.get(Plant, body.plant_id) is None:
        raise HTTPException(422, "Plant does not exist.")
    plant_id = body.plant_id
    if body.department_id:
        department = db.get(Department, body.department_id)
        if department is None or (plant_id and department.plant_id != plant_id):
            raise HTTPException(422, "Department does not exist for the selected plant.")
        plant_id = department.plant_id
    new_user = User(
        username=body.username.strip().lower(),
        display_name=body.display_name.strip(),
        password_hash=hash_password(body.password),
        role=body.role,
        email=body.email,
        plant_id=plant_id,
        department_id=body.department_id,
    )
    db.add(new_user)
    try:
        db.flush()
        audit(db, user.id, "user.created", "user", new_user.id, f"role={body.role}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Username is already in use.") from exc
    return {"id": new_user.id, "username": new_user.username, "name": new_user.display_name, "role": new_user.role}


@app.put("/api/users/{user_id}", dependencies=[Depends(require_csrf)])
def update_user(
    user_id: str,
    body: UserUpdateBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    existing_user = db.get(User, user_id)
    if existing_user is None or not existing_user.is_active:
        raise HTTPException(404, "Active user not found.")
    if body.role not in ROLES:
        raise HTTPException(422, "Choose a supported role.")
    if not body.username.strip() or not body.display_name.strip():
        raise HTTPException(422, "Username and display name cannot be blank.")
    if body.plant_id and db.get(Plant, body.plant_id) is None:
        raise HTTPException(422, "Plant does not exist.")
    plant_id = body.plant_id
    if body.department_id:
        department = db.get(Department, body.department_id)
        if department is None or (plant_id and department.plant_id != plant_id):
            raise HTTPException(422, "Department does not exist for the selected plant.")
        plant_id = department.plant_id
    existing_user.username = body.username.strip().lower()
    existing_user.display_name = body.display_name.strip()
    existing_user.role = body.role
    existing_user.email = body.email
    existing_user.plant_id = plant_id
    existing_user.department_id = body.department_id
    existing_user.notification_enabled = body.notification_enabled
    if body.password:
        existing_user.password_hash = hash_password(body.password)
    try:
        audit(db, user.id, "user.updated", "user", existing_user.id, f"role={body.role}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Username is already in use.") from exc
    return {"id": existing_user.id, "username": existing_user.username, "name": existing_user.display_name, "role": existing_user.role}


@app.get("/api/breakdowns")
def list_breakdowns(
    status_filter: str = Query(default="", alias="status"),
    search: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = scope_tickets(select(Breakdown), user)
    if user.role == "technician":
        query = query.where(
            or_(
                Breakdown.status.in_(ACTIVE_STATUSES),
                Breakdown.assigned_to_id == user.id,
            )
        )
    if status_filter:
        query = query.where(Breakdown.status == status_filter)
    if search:
        term = f"%{search.strip()}%"
        query = query.join(Machine).join(Phenomenon).where(
            or_(Breakdown.ticket_number.ilike(term), Machine.machine_number.ilike(term), Phenomenon.name.ilike(term))
        )
    tickets = db.scalars(query.order_by(Breakdown.reported_at.desc()).limit(500)).unique().all()
    return [breakdown_dict(item, db) for item in tickets]


@app.post("/api/breakdowns", dependencies=[Depends(require_csrf)])
def create_breakdown(
    body: BreakdownBody,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=16, max_length=100)],
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    prior = db.scalar(select(Breakdown).where(Breakdown.idempotency_key == idempotency_key))
    if prior:
        if prior.reported_by_id != user.id:
            raise HTTPException(409, "The submission key is already in use.")
        return {**breakdown_dict(prior, db), "already_submitted": True}
    machine = db.scalar(select(Machine).where(Machine.qr_token == body.machine_qr_token, Machine.is_active.is_(True)))
    if machine is None:
        raise HTTPException(404, "This QR code is invalid or the machine is inactive.")
    if user.role != "administrator" and user.plant_id and user.plant_id != machine.plant_id:
        raise HTTPException(403, "You cannot report a machine outside your assigned plant.")
    phenomenon = db.get(Phenomenon, body.phenomenon_id)
    if phenomenon is None or not phenomenon.is_active:
        raise HTTPException(422, "Choose a valid physical phenomenon.")
    if body.priority not in {"low", "medium", "high", "critical"}:
        raise HTTPException(422, "Priority must be low, medium, high, or critical.")
    open_tickets = db.scalars(
        select(Breakdown).where(Breakdown.machine_id == machine.id, Breakdown.status.in_(ACTIVE_STATUSES))
    ).all()
    if open_tickets and not (body.confirm_duplicate and user.role in {"administrator", "manager"}):
        existing = [
            {
                "ticket_number": item.ticket_number,
                "machine_number": machine.machine_number,
                "status": item.status,
                "reported_at": local_time(item.reported_at),
            }
            for item in open_tickets
        ]
        raise HTTPException(
            409,
            detail={
                "message": "This machine already has an open breakdown. A manager or administrator must explicitly confirm another ticket.",
                "existing_tickets": existing,
            },
        )
    reported_at = utc_now()
    description = body.description.strip()
    if not description:
        raise HTTPException(422, "Enter a short description of the observed problem.")
    ticket = Breakdown(
        ticket_number=f"ET-{reported_at.strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}",
        machine_id=machine.id,
        phenomenon_id=phenomenon.id,
        reported_by_id=user.id,
        idempotency_key=idempotency_key,
        priority=body.priority,
        description=description,
        status="open",
        reported_at=reported_at,
    )
    db.add(ticket)
    try:
        db.flush()
        db.add(
            BreakdownEvent(
                breakdown_id=ticket.id,
                user_id=user.id,
                event_type="reported",
                new_status="open",
                occurred_at=reported_at,
            )
        )
        audit(db, user.id, "breakdown.reported", "breakdown", ticket.id)
        notify_breakdown(ticket, db)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "The ticket could not be created because it conflicts with another submission.") from exc
    return {**breakdown_dict(ticket, db), "already_submitted": False}


@app.get("/api/breakdowns/{ticket_id}")
def get_breakdown(
    ticket_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    ticket = db.get(Breakdown, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Breakdown ticket not found.")
    if user.role == "operator" and ticket.reported_by_id != user.id:
        raise HTTPException(403, "You can only view breakdowns you submitted.")
    if user.role not in {"administrator", "operator"} and user.plant_id and ticket.machine.plant_id != user.plant_id:
        raise HTTPException(403, "Ticket is outside your assigned plant.")
    return breakdown_dict(ticket, db)


@app.post("/api/breakdowns/{ticket_id}/assign", dependencies=[Depends(require_csrf)])
def assign_breakdown(
    ticket_id: str,
    body: AssignBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager")),
):
    ticket = db.get(Breakdown, ticket_id)
    technician = db.get(User, body.technician_id)
    if ticket is None:
        raise HTTPException(404, "Breakdown ticket not found.")
    if user.role != "administrator" and user.plant_id and user.plant_id != ticket.machine.plant_id:
        raise HTTPException(403, "Ticket is outside your assigned plant.")
    if technician is None or technician.role not in {"technician", "manager"} or not technician.is_active:
        raise HTTPException(422, "Choose an active technician or maintenance manager.")
    if technician.plant_id and technician.plant_id != ticket.machine.plant_id:
        raise HTTPException(422, "The selected technician is assigned to another plant.")
    ticket.assigned_to_id = technician.id
    audit(db, user.id, "breakdown.assigned", "breakdown", ticket.id, f"assigned_to={technician.id}")
    db.add(
        BreakdownEvent(
            breakdown_id=ticket.id,
            user_id=user.id,
            event_type="assigned",
            notes=body.notes,
            occurred_at=utc_now(),
        )
    )
    db.commit()
    return breakdown_dict(ticket, db)


@app.post("/api/breakdowns/{ticket_id}/status", dependencies=[Depends(require_csrf)])
def change_status(
    ticket_id: str,
    body: StatusBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager", "technician")),
):
    ticket = db.get(Breakdown, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Breakdown ticket not found.")
    if user.role != "administrator" and user.plant_id and user.plant_id != ticket.machine.plant_id:
        raise HTTPException(403, "Ticket is outside your assigned plant.")
    if body.status not in STATUS_TRANSITIONS.get(ticket.status, set()):
        raise HTTPException(409, f"Cannot change status from {ticket.status} to {body.status}.")
    previous = ticket.status
    ticket.status = body.status
    if body.status == "acknowledged" and ticket.assigned_to_id is None:
        ticket.assigned_to_id = user.id
    db.add(
        BreakdownEvent(
            breakdown_id=ticket.id,
            user_id=user.id,
            event_type="status_changed",
            previous_status=previous,
            new_status=body.status,
            notes=body.notes,
            occurred_at=utc_now(),
        )
    )
    audit(db, user.id, "breakdown.status_changed", "breakdown", ticket.id, f"{previous}->{body.status}")
    db.commit()
    return breakdown_dict(ticket, db)


@app.post("/api/breakdowns/{ticket_id}/attend", dependencies=[Depends(require_csrf)])
def attend_breakdown(
    ticket_id: str,
    body: AttendanceBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager", "technician")),
):
    ticket = db.get(Breakdown, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Breakdown ticket not found.")
    if ticket.status not in {"open", "acknowledged", "in_progress"}:
        raise HTTPException(409, "Attendance can only be recorded for an open ticket.")
    if user.role != "administrator" and user.plant_id and user.plant_id != ticket.machine.plant_id:
        raise HTTPException(403, "Ticket is outside your assigned plant.")
    now = utc_now()
    db.add(Attendance(breakdown_id=ticket.id, technician_id=user.id, attended_at=now, notes=body.notes))
    if ticket.status != "in_progress":
        previous = ticket.status
        ticket.status = "in_progress"
        db.add(
            BreakdownEvent(
                breakdown_id=ticket.id,
                user_id=user.id,
                event_type="status_changed",
                previous_status=previous,
                new_status="in_progress",
                occurred_at=now,
            )
        )
    if ticket.assigned_to_id is None:
        ticket.assigned_to_id = user.id
    db.add(
        BreakdownEvent(
            breakdown_id=ticket.id,
            user_id=user.id,
            event_type="attendance",
            notes=body.notes,
            occurred_at=now,
        )
    )
    audit(db, user.id, "breakdown.attended", "breakdown", ticket.id)
    db.commit()
    return breakdown_dict(ticket, db)


@app.post("/api/breakdowns/{ticket_id}/restore", dependencies=[Depends(require_csrf)])
def restore_breakdown(
    ticket_id: str,
    body: ClosureBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager", "technician")),
):
    ticket = db.get(Breakdown, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Breakdown ticket not found.")
    if ticket.status != "in_progress":
        raise HTTPException(409, "Only an attended breakdown can be restored.")
    if ticket.closure is not None:
        raise HTTPException(409, "Closure details already exist for this ticket.")
    if body.classification not in {"small", "unplanned"}:
        raise HTTPException(422, "Choose Small Breakdown or Unplanned Breakdown.")
    if body.discipline not in {"mechanical", "electrical", "hydraulic", "pneumatic", "CNC", "utility", "other"}:
        raise HTTPException(422, "Choose a supported maintenance discipline.")
    if any(
        not value.strip()
        for value in (body.confirmed_reason, body.root_cause, body.corrective_action, body.discipline)
    ):
        raise HTTPException(422, "Failure reason, root cause, corrective action and discipline are required.")
    handover_at = normalized_utc(body.handover_at, require_timezone=True)
    if handover_at < normalized_utc(ticket.reported_at) or handover_at > utc_now() + timedelta(minutes=5):
        raise HTTPException(422, "Handover time must be after the report time and cannot be in the future.")
    if user.role != "administrator" and user.plant_id and user.plant_id != ticket.machine.plant_id:
        raise HTTPException(403, "Ticket is outside your assigned plant.")
    if db.scalar(select(Attendance.id).where(Attendance.breakdown_id == ticket.id).limit(1)) is None:
        raise HTTPException(409, "Record technician attendance before machine handover.")
    part_ids = [item.spare_part_id for item in body.spares]
    if len(part_ids) != len(set(part_ids)):
        raise HTTPException(422, "List each spare part once and combine its quantity.")
    parts: list[tuple[SparePart, int]] = []
    for item in body.spares:
        part = db.get(SparePart, item.spare_part_id)
        if part is None or not part.is_active:
            raise HTTPException(422, f"Spare part {item.spare_part_id} is unavailable.")
        if part.current_stock < item.quantity:
            raise HTTPException(409, f"Insufficient stock for {part.part_number}; available: {part.current_stock}.")
        parts.append((part, item.quantity))
    now = utc_now()
    closure = BreakdownClosure(
        breakdown_id=ticket.id,
        confirmed_reason=body.confirmed_reason.strip(),
        root_cause=body.root_cause.strip(),
        corrective_action=body.corrective_action.strip(),
        preventive_action=(body.preventive_action.strip() or None) if body.preventive_action else None,
        discipline=body.discipline,
        handover_at=handover_at,
        remarks=body.remarks,
    )
    db.add(closure)
    ticket.closure = closure
    for part, quantity in parts:
        changed = db.execute(
            update(SparePart)
            .where(SparePart.id == part.id, SparePart.current_stock >= quantity)
            .values(current_stock=SparePart.current_stock - quantity)
        )
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, f"Insufficient stock for {part.part_number}; refresh and retry.")
        db.add(
            SpareConsumption(
                breakdown_id=ticket.id,
                spare_part_id=part.id,
                quantity=quantity,
                unit=part.unit,
                created_at=now,
            )
        )
        db.add(
            SpareStockTransaction(
                spare_part_id=part.id,
                breakdown_id=ticket.id,
                actor_id=user.id,
                quantity_delta=-quantity,
                reason="breakdown_consumption",
                occurred_at=now,
            )
        )
    previous = ticket.status
    ticket.status = "restored"
    ticket.classification = body.classification
    db.add(
        BreakdownEvent(
            breakdown_id=ticket.id,
            user_id=user.id,
            event_type="machine_handover",
            previous_status=previous,
            new_status="restored",
            occurred_at=handover_at,
            notes=body.remarks,
        )
    )
    audit(db, user.id, "breakdown.restored", "breakdown", ticket.id, f"classification={body.classification}")
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Closure conflicts with an existing update; refresh and try again.") from exc
    return breakdown_dict(ticket, db)


@app.post("/api/breakdowns/{ticket_id}/close", dependencies=[Depends(require_csrf)])
def close_breakdown(
    ticket_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager")),
):
    ticket = db.get(Breakdown, ticket_id)
    if ticket is None:
        raise HTTPException(404, "Breakdown ticket not found.")
    if user.role != "administrator" and user.plant_id and user.plant_id != ticket.machine.plant_id:
        raise HTTPException(403, "Ticket is outside your assigned plant.")
    if ticket.status != "restored" or ticket.closure is None:
        raise HTTPException(409, "Complete restoration details before administrative closure.")
    now = utc_now()
    previous = ticket.status
    ticket.status = "closed"
    ticket.closure.closed_at = now
    db.add(
        BreakdownEvent(
            breakdown_id=ticket.id,
            user_id=user.id,
            event_type="status_changed",
            previous_status=previous,
            new_status="closed",
            occurred_at=now,
        )
    )
    audit(db, user.id, "breakdown.closed", "breakdown", ticket.id)
    db.commit()
    return breakdown_dict(ticket, db)


@app.get("/api/spares")
def list_spares(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == "operator":
        raise HTTPException(403, "Operators do not have access to spare inventory.")
    return [
        {
            "id": item.id,
            "part_number": item.part_number,
            "name": item.name,
            "unit": item.unit,
            "current_stock": item.current_stock,
            "minimum_stock": item.minimum_stock,
            "below_minimum": item.current_stock < item.minimum_stock,
        }
        for item in db.scalars(select(SparePart).where(SparePart.is_active.is_(True)).order_by(SparePart.name)).all()
    ]


@app.post("/api/spares", dependencies=[Depends(require_csrf)])
def create_spare(
    body: SpareBody,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator")),
):
    if not body.part_number.strip() or not body.name.strip() or not body.unit.strip():
        raise HTTPException(422, "Part number, name and unit cannot be blank.")
    part = SparePart(
        part_number=body.part_number.strip(),
        name=body.name.strip(),
        unit=body.unit.strip(),
        current_stock=body.opening_stock,
        minimum_stock=body.minimum_stock,
    )
    db.add(part)
    try:
        db.flush()
        if part.current_stock:
            db.add(
                SpareStockTransaction(
                    spare_part_id=part.id,
                    actor_id=user.id,
                    quantity_delta=part.current_stock,
                    reason="opening_stock",
                    occurred_at=utc_now(),
                )
            )
        audit(db, user.id, "spare.created", "spare_part", part.id, f"opening_stock={part.current_stock}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Part number is already registered.") from exc
    return {"id": part.id, "part_number": part.part_number, "name": part.name, "current_stock": part.current_stock}


@app.get("/api/notifications")
def list_notifications(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = select(Notification)
    if user.role != "administrator":
        query = query.where(Notification.recipient_id == user.id)
    rows = db.scalars(query.order_by(Notification.attempted_at.desc()).limit(200)).all()
    return [
        {
            "id": item.id,
            "ticket_number": item.breakdown.ticket_number,
            "recipient": item.recipient.display_name,
            "recipient_role": item.recipient.role,
            "channel": item.channel,
            "status": item.status,
            "attempted_at": local_time(item.attempted_at),
            "delivered_at": local_time(item.delivered_at),
            "error": item.error,
        }
        for item in rows
    ]


@app.post("/api/notifications/{notification_id}/retry", dependencies=[Depends(require_csrf)])
def retry_notification(
    notification_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles("administrator", "manager")),
):
    item = db.get(Notification, notification_id)
    if item is None:
        raise HTTPException(404, "Notification record not found.")
    if user.role != "administrator" and user.plant_id and user.plant_id != item.breakdown.machine.plant_id:
        raise HTTPException(403, "Notification is outside your assigned plant.")
    if item.channel != "email" or item.status not in {"failed", "not_configured"}:
        raise HTTPException(409, "Only failed or unconfigured email notifications can be retried.")
    status_value, error = send_email(
        item.recipient,
        f"{item.breakdown.priority.upper()} BREAKDOWN ALERT - {item.breakdown.ticket_number}",
        f"Ticket {item.breakdown.ticket_number}, machine {item.breakdown.machine.machine_number}. "
        f"{item.breakdown.phenomenon.name}: {item.breakdown.description}",
    )
    attempt = Notification(
        breakdown_id=item.breakdown_id,
        recipient_id=item.recipient_id,
        channel="email",
        status=status_value,
        attempted_at=utc_now(),
        delivered_at=utc_now() if status_value == "delivered" else None,
        error=error,
    )
    db.add(attempt)
    audit(db, user.id, "notification.retried", "notification", item.id, f"status={status_value}")
    db.commit()
    return {"status": attempt.status, "error": attempt.error}


@app.get("/api/history/{machine_id}")
def machine_history(
    machine_id: str,
    start: str | None = None,
    end: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    machine = db.get(Machine, machine_id)
    if machine is None:
        raise HTTPException(404, "Machine not found.")
    if user.role != "administrator" and user.plant_id and machine.plant_id != user.plant_id:
        raise HTTPException(403, "Machine is outside your assigned plant.")
    query = select(Breakdown).where(
        Breakdown.machine_id == machine.id,
        Breakdown.classification == "unplanned",
        Breakdown.status.in_(("restored", "closed")),
    )
    if user.role == "operator":
        raise HTTPException(403, "Operators do not have access to official machine history.")
    plant = db.get(Plant, machine.plant_id)
    timezone_name = plant.timezone if plant else "Asia/Kolkata"
    if start:
        query = query.where(
            Breakdown.reported_at >= parse_date_bound(start, end_of_day=False, timezone_name=timezone_name)
        )
    if end:
        query = query.where(Breakdown.reported_at < parse_date_bound(end, end_of_day=True, timezone_name=timezone_name))
    rows = db.scalars(query.order_by(Breakdown.reported_at)).all()
    return [breakdown_dict(item, db) for item in rows]


def parse_date_bound(value: str, end_of_day: bool, timezone_name: str = "Asia/Kolkata") -> datetime:
    try:
        if len(value) == 10:
            date_value = datetime.fromisoformat(value).date()
            if end_of_day:
                date_value += timedelta(days=1)
            parsed = datetime.combine(date_value, time.min)
            return parsed.replace(tzinfo=ZoneInfo(timezone_name)).astimezone(timezone.utc)
        parsed = datetime.fromisoformat(value)
        return normalized_utc(parsed, require_timezone=True) + (timedelta(microseconds=1) if end_of_day else timedelta())
    except ValueError as exc:
        raise HTTPException(422, "Dates must be ISO dates or timestamps.") from exc


@app.get("/api/reports/downtime")
def downtime_report(
    start: str | None = None,
    end: str | None = None,
    plant_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in {"administrator", "manager"}:
        raise HTTPException(403, "Only managers and administrators can access official downtime reports.")
    query = select(Breakdown).where(
        Breakdown.classification == "unplanned",
        Breakdown.status.in_(("restored", "closed")),
    )
    timezone_name = "Asia/Kolkata"
    report_plant_id = user.plant_id or plant_id
    report_plant = db.get(Plant, report_plant_id) if report_plant_id else None
    if report_plant:
        timezone_name = report_plant.timezone
    if start:
        query = query.where(Breakdown.reported_at >= parse_date_bound(start, False, timezone_name))
    if end:
        query = query.where(Breakdown.reported_at < parse_date_bound(end, True, timezone_name))
    if plant_id:
        machine_ids = select(Machine.id).where(Machine.plant_id == plant_id)
        query = query.where(Breakdown.machine_id.in_(machine_ids))
    if user.role != "administrator" and user.plant_id:
        machine_ids = select(Machine.id).where(Machine.plant_id == user.plant_id)
        query = query.where(Breakdown.machine_id.in_(machine_ids))
    rows = db.scalars(query.order_by(Breakdown.reported_at)).unique().all()
    result = []
    for item in rows:
        data = breakdown_dict(item, db)
        closure = item.closure
        restoration_minutes = data["restoration_minutes"]
        result.append(
            {
                "ticket_number": item.ticket_number,
                "plant": data["plant"],
                "machine_number": data["machine_number"],
                "department": data["department"],
                "start": data["reported_at"],
                "restored": local_time(closure.handover_at) if closure else None,
                "downtime_minutes": restoration_minutes,
                "downtime_hours": round(restoration_minutes / 60, 2) if restoration_minutes is not None else None,
                "phenomenon": data["phenomenon"],
                "confirmed_reason": closure.confirmed_reason if closure else "",
                "corrective_action": closure.corrective_action if closure else "",
                "spares": "; ".join(f"{p['name']} x {p['quantity']} {p['unit']}" for p in data["spares"]),
                "classification": item.classification,
            }
        )
    return result


@app.get("/api/reports/downtime.csv")
def downtime_csv(
    start: str | None = None,
    end: str | None = None,
    plant_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    rows = downtime_report(start, end, plant_id, db, user)
    output = io.StringIO(newline="")
    columns = [
        "ticket_number",
        "plant",
        "machine_number",
        "department",
        "start",
        "restored",
        "downtime_minutes",
        "downtime_hours",
        "phenomenon",
        "confirmed_reason",
        "corrective_action",
        "spares",
        "classification",
    ]
    writer = csv.DictWriter(output, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                key: (
                    "'" + value
                    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r"))
                    else value
                )
                for key, value in row.items()
            }
        )
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="unplanned-breakdown-downtime.csv"'},
    )


@app.get("/api/overview")
def overview(
    plant_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    machine_query = select(func.count(Machine.id)).where(Machine.is_active.is_(True))
    open_query = select(func.count(Breakdown.id)).where(Breakdown.status.in_(ACTIVE_STATUSES))
    under_repair_query = select(func.count(func.distinct(Breakdown.machine_id))).where(
        Breakdown.status.in_(ACTIVE_STATUSES)
    )
    awaiting_attendance_query = select(func.count(Breakdown.id)).where(
        Breakdown.status.in_(("open", "acknowledged")),
        ~select(Attendance.id).where(Attendance.breakdown_id == Breakdown.id).exists(),
    )
    if user.role != "administrator" and user.plant_id:
        machine_query = machine_query.where(Machine.plant_id == user.plant_id)
        open_query = open_query.join(Machine).where(Machine.plant_id == user.plant_id)
        under_repair_query = under_repair_query.join(Machine).where(Machine.plant_id == user.plant_id)
        awaiting_attendance_query = awaiting_attendance_query.join(Machine).where(Machine.plant_id == user.plant_id)
    elif plant_id:
        machine_query = machine_query.where(Machine.plant_id == plant_id)
        open_query = open_query.join(Machine).where(Machine.plant_id == plant_id)
        under_repair_query = under_repair_query.join(Machine).where(Machine.plant_id == plant_id)
        awaiting_attendance_query = awaiting_attendance_query.join(Machine).where(Machine.plant_id == plant_id)
    scoped_plant_id = user.plant_id if user.role != "administrator" else plant_id
    plant = db.get(Plant, scoped_plant_id) if scoped_plant_id else None
    timezone_name = plant.timezone if plant else "Asia/Kolkata"
    local_now = utc_now().astimezone(ZoneInfo(timezone_name))
    today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    month_start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    scope = select(Breakdown).where(Breakdown.classification == "unplanned", Breakdown.status.in_(("restored", "closed")))
    if user.role != "administrator" and user.plant_id:
        scope = scope.join(Machine).where(Machine.plant_id == user.plant_id)
    elif plant_id:
        scope = scope.join(Machine).where(Machine.plant_id == plant_id)
    if user.role == "operator":
        scope = scope.where(Breakdown.reported_by_id == user.id)
    resolved = db.scalars(scope).all()
    monthly_minutes = sum(
        breakdown_dict(item, db)["restoration_minutes"]
        for item in resolved
        if normalized_utc(item.reported_at) >= month_start and item.closure is not None
    )
    daily_count_query = select(func.count(Breakdown.id)).where(Breakdown.reported_at >= today_start)
    critical_query = select(func.count(Breakdown.id)).where(
        Breakdown.status.in_(ACTIVE_STATUSES), Breakdown.priority.in_(("high", "critical"))
    )
    if user.role != "administrator" and user.plant_id:
        daily_count_query = daily_count_query.join(Machine).where(Machine.plant_id == user.plant_id)
        critical_query = critical_query.join(Machine).where(Machine.plant_id == user.plant_id)
    elif plant_id:
        daily_count_query = daily_count_query.join(Machine).where(Machine.plant_id == plant_id)
        critical_query = critical_query.join(Machine).where(Machine.plant_id == plant_id)
    if user.role == "operator":
        daily_count_query = daily_count_query.where(Breakdown.reported_by_id == user.id)
        critical_query = critical_query.where(Breakdown.reported_by_id == user.id)
        open_query = open_query.where(Breakdown.reported_by_id == user.id)
        awaiting_attendance_query = awaiting_attendance_query.where(Breakdown.reported_by_id == user.id)
        under_repair_query = under_repair_query.where(Breakdown.reported_by_id == user.id)
    monthly_events = sum(
        1
        for item in resolved
        if item.closure is not None and normalized_utc(item.reported_at) >= month_start
    )
    mttr = round(monthly_minutes / monthly_events, 1) if monthly_events else 0
    day_end = (local_now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(timezone.utc)
    today_downtime_seconds = 0
    for item in resolved:
        if item.closure is None:
            continue
        start_at = normalized_utc(item.reported_at)
        end_at = normalized_utc(item.closure.handover_at)
        overlap_start = max(start_at, today_start)
        overlap_end = min(end_at, day_end)
        if overlap_end > overlap_start:
            today_downtime_seconds += int((overlap_end - overlap_start).total_seconds())
    today_downtime_minutes = today_downtime_seconds // 60
    return {
        "machine_count": db.scalar(machine_query) or 0,
        "machines_under_breakdown": db.scalar(under_repair_query) or 0,
        "open_breakdowns": db.scalar(open_query) or 0,
        "awaiting_attendance": db.scalar(awaiting_attendance_query) or 0,
        "urgent_open": db.scalar(critical_query) or 0,
        "reported_today": db.scalar(daily_count_query) or 0,
        "today_unplanned_downtime_minutes": today_downtime_minutes,
        "monthly_unplanned_downtime_minutes": monthly_minutes,
        "monthly_mttr_minutes": mttr,
        "mtbf": None,
        "mtbf_message": "Insufficient operating-time data",
        "pm_tasks_due": None,
        "predictive_tasks_due": None,
    }


@app.get("/api/dashboard-reports")
def dashboard_reports(
    plant_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = select(Breakdown).where(
        Breakdown.classification == "unplanned",
        Breakdown.status.in_(("restored", "closed")),
    )
    if user.role != "administrator" and user.plant_id:
        query = query.join(Machine).where(Machine.plant_id == user.plant_id)
    elif plant_id:
        query = query.join(Machine).where(Machine.plant_id == plant_id)
    if user.role == "operator":
        query = query.where(Breakdown.reported_by_id == user.id)
    rows = db.scalars(query).unique().all()
    by_machine: dict[str, int] = {}
    by_phenomenon: dict[str, int] = {}
    for ticket in rows:
        details = breakdown_dict(ticket, db)
        by_machine[details["machine_number"]] = by_machine.get(details["machine_number"], 0) + (details["restoration_minutes"] or 0)
        by_phenomenon[details["phenomenon"]] = by_phenomenon.get(details["phenomenon"], 0) + 1
    return {
        "top_machines": sorted(
            [{"label": label, "value": value} for label, value in by_machine.items()],
            key=lambda item: item["value"],
            reverse=True,
        )[:10],
        "phenomena": sorted(
            [{"label": label, "value": value} for label, value in by_phenomenon.items()],
            key=lambda item: item["value"],
            reverse=True,
        ),
        "mtbf_note": "MTBF is not calculated until approved operating-hour exposure data is implemented.",
    }


@app.get("/api/search")
def global_search(
    q: str = Query(min_length=1, max_length=120),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    term = f"%{q.strip()}%"
    machine_query = select(Machine).where(
        Machine.is_active.is_(True),
        or_(Machine.machine_number.ilike(term), Machine.name.ilike(term)),
    )
    ticket_query = select(Breakdown).join(Machine).join(Phenomenon).where(
        or_(
            Breakdown.ticket_number.ilike(term),
            Breakdown.description.ilike(term),
            Breakdown.machine.has(Machine.machine_number.ilike(term)),
            Breakdown.phenomenon.has(Phenomenon.name.ilike(term)),
            Breakdown.closure.has(
                or_(
                    BreakdownClosure.confirmed_reason.ilike(term),
                    BreakdownClosure.root_cause.ilike(term),
                    BreakdownClosure.corrective_action.ilike(term),
                )
            ),
            Breakdown.id.in_(
                select(Attendance.breakdown_id)
                .join(User, Attendance.technician_id == User.id)
                .where(User.display_name.ilike(term))
            ),
            Breakdown.id.in_(
                select(SpareConsumption.breakdown_id)
                .join(SparePart)
                .where(or_(SparePart.name.ilike(term), SparePart.part_number.ilike(term)))
            ),
        )
    )
    spare_query = select(SparePart).where(
        SparePart.is_active.is_(True),
        or_(SparePart.part_number.ilike(term), SparePart.name.ilike(term)),
    )
    user_query = select(User).where(
        User.is_active.is_(True),
        User.role.in_(("technician", "manager", "administrator")),
        User.display_name.ilike(term),
    )
    if user.role == "operator":
        ticket_query = ticket_query.where(Breakdown.reported_by_id == user.id)
        spare_query = select(SparePart).where(False)
        user_query = select(User).where(False)
    elif user.role != "administrator" and user.plant_id:
        machine_ids = select(Machine.id).where(Machine.plant_id == user.plant_id)
        machine_query = machine_query.where(Machine.plant_id == user.plant_id)
        ticket_query = ticket_query.where(Breakdown.machine_id.in_(machine_ids))
        user_query = user_query.where(or_(User.plant_id == user.plant_id, User.plant_id.is_(None)))
    return {
        "machines": [machine_dict(item, db) for item in db.scalars(machine_query.limit(20)).all()],
        "breakdowns": [breakdown_dict(item, db) for item in db.scalars(ticket_query.limit(20)).unique().all()],
        "spares": [
            {"id": item.id, "part_number": item.part_number, "name": item.name}
            for item in db.scalars(spare_query.limit(20)).all()
        ],
        "technicians": [
            {"id": item.id, "name": item.display_name, "role": item.role}
            for item in db.scalars(user_query.limit(20)).all()
        ],
    }
