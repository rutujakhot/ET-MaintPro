from io import BytesIO
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.engine import URL

from app.database import Base, get_db
from app.main import app
from app.models import Department, Machine, Phenomenon, Plant, SparePart, User
from app.security import hash_password


@pytest.fixture
def client(tmp_path):
    test_engine = create_engine(
        URL.create("sqlite", database=str(tmp_path / "test.db")),
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    test_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    with test_session() as db:
        plant = Plant(code="TEST", name="Test Plant", timezone="Asia/Kolkata")
        db.add(plant)
        db.flush()
        department = Department(plant_id=plant.id, name="Production")
        phenomenon = Phenomenon(name="Coolant leakage")
        db.add_all([department, phenomenon])
        db.flush()
        machine = Machine(
            machine_number="ET-161",
            name="Test machine",
            plant_id=plant.id,
            department_id=department.id,
            qr_token="a" * 32,
        )
        db.add_all(
            [
                machine,
                User(
                    username="admin",
                    display_name="Test Admin",
                    password_hash=hash_password("test-password-admin-1"),
                    role="administrator",
                    notification_enabled=True,
                ),
                User(
                    username="tech",
                    display_name="Test Technician",
                    password_hash=hash_password("test-password-tech-1"),
                    role="technician",
                    plant_id=plant.id,
                    department_id=department.id,
                    notification_enabled=True,
                ),
                User(
                    username="operator",
                    display_name="Test Operator",
                    password_hash=hash_password("test-password-operator-1"),
                    role="operator",
                    plant_id=plant.id,
                    department_id=department.id,
                    notification_enabled=True,
                ),
            ]
        )
        db.commit()
        machine_id, phenomenon_id = machine.id, phenomenon.id

    def override_get_db():
        db = test_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        test_client.test_machine_id = machine_id
        test_client.test_phenomenon_id = phenomenon_id
        test_client.test_db_session = test_session
        yield test_client
    app.dependency_overrides.clear()
    test_engine.dispose()


def login(client: TestClient, username: str, password: str):
    client.get("/")
    csrf = client.cookies.get("et_maintpro_csrf")
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": csrf}


def report(client: TestClient, csrf: dict, key: str, confirm_duplicate: bool = False):
    return client.post(
        "/api/breakdowns",
        json={
            "machine_qr_token": "a" * 32,
            "phenomenon_id": client.test_phenomenon_id,
            "priority": "high",
            "description": "Coolant is leaking from the hose.",
            "confirm_duplicate": confirm_duplicate,
        },
        headers={**csrf, "Idempotency-Key": key},
    )


def test_qr_reporting_is_authenticated_and_idempotent(client):
    assert client.get(f"/machine/{'a' * 32}/report").status_code == 200
    operator_csrf = login(client, "operator", "test-password-operator-1")
    assert client.get("/api/machines/by-qr/" + "a" * 32).json()["machine_number"] == "ET-161"

    first = report(client, operator_csrf, "submission-key-0001")
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["status"] == "open"
    assert first_data["reported_at"]
    assert first_data["ticket_number"].startswith("ET-")
    assert first_data["machine_number"] == "ET-161"
    operator_dashboard = client.get("/api/overview", headers=operator_csrf)
    assert operator_dashboard.status_code == 200, operator_dashboard.text
    assert operator_dashboard.json()["open_breakdowns"] == 1
    assert operator_dashboard.json()["awaiting_attendance"] == 1
    assert client.get("/api/reports/downtime", headers=operator_csrf).status_code == 403

    retried = report(client, operator_csrf, "submission-key-0001")
    assert retried.status_code == 200
    assert retried.json()["id"] == first_data["id"]
    assert retried.json()["already_submitted"] is True
    assert report(client, operator_csrf, "submission-key-0002").status_code == 409
    assert client.post(
        f"/api/breakdowns/{first_data['id']}/close",
        headers=operator_csrf,
    ).status_code == 403
    assert client.post(
        "/api/breakdowns",
        json={
            "machine_qr_token": "invalid",
            "phenomenon_id": client.test_phenomenon_id,
            "priority": "high",
            "description": "bad QR",
        },
        headers={"Idempotency-Key": "submission-key-0003"},
    ).status_code == 403

    technician_csrf = login(client, "tech", "test-password-tech-1")
    technician_logs = client.get("/api/notifications", headers=technician_csrf).json()
    assert any(item["ticket_number"] == first_data["ticket_number"] for item in technician_logs)
    assert all(item["recipient"] == "Test Technician" for item in technician_logs)

    admin_csrf = login(client, "admin", "test-password-admin-1")
    logs = client.get("/api/notifications", headers=admin_csrf).json()
    assert any(
        item["ticket_number"] == first_data["ticket_number"]
        and item["channel"] == "in_app"
        and item["recipient"] == "Test Technician"
        and item["recipient_role"] == "technician"
        for item in logs
    )
    assert any(item["status"] == "not_configured" for item in logs if item["channel"] == "email")
    email_log = next(item for item in logs if item["channel"] == "email")
    retry = client.post(f"/api/notifications/{email_log['id']}/retry", headers=admin_csrf)
    assert retry.status_code == 200
    assert retry.json()["status"] == "not_configured"
    refreshed_logs = client.get("/api/notifications", headers=admin_csrf).json()
    assert len([item for item in refreshed_logs if item["channel"] == "email"]) > len(
        [item for item in logs if item["channel"] == "email"]
    )
    assert client.get(f"/api/machines/{client.test_machine_id}/qr.svg").headers["content-type"].startswith("image/svg+xml")


def test_admin_can_edit_user_and_non_admin_cannot(client):
    admin_csrf = login(client, "admin", "test-password-admin-1")
    technician = next(user for user in client.get("/api/users", headers=admin_csrf).json() if user["username"] == "tech")
    updated = client.put(
        f"/api/users/{technician['id']}",
        json={
            "username": "tech-updated",
            "display_name": "Updated Technician",
            "password": None,
            "role": "technician",
            "email": "tech@example.test",
            "plant_id": None,
            "department_id": None,
            "notification_enabled": False,
        },
        headers=admin_csrf,
    )
    assert updated.status_code == 200, updated.text
    edited = next(user for user in client.get("/api/users", headers=admin_csrf).json() if user["id"] == technician["id"])
    assert edited["name"] == "Updated Technician"
    assert edited["email"] == "tech@example.test"
    assert edited["notification_enabled"] is False

    technician_csrf = login(client, "tech-updated", "test-password-tech-1")
    forbidden = client.put(
        f"/api/users/{technician['id']}",
        json={
            "username": "tech-updated",
            "display_name": "Updated Technician",
            "role": "technician",
            "email": "tech@example.test",
            "plant_id": None,
            "department_id": None,
            "notification_enabled": True,
        },
        headers=technician_csrf,
    )
    assert forbidden.status_code == 403


def test_attendance_closure_midnight_classification_and_stock_are_consistent(client):
    operator_csrf = login(client, "operator", "test-password-operator-1")
    tech_csrf = login(client, "tech", "test-password-tech-1")
    admin_csrf = login(client, "admin", "test-password-admin-1")

    part = SparePart(part_number="HOSE-01", name="Coolant hose", unit="each", current_stock=3, minimum_stock=1)
    with client.test_db_session() as db:
        db.add(part)
        db.commit()
        spare_id = part.id

    first = report(client, operator_csrf, "unplanned-ticket-0001").json()
    # Use a known past boundary so the handover crosses midnight without depending on test runtime.
    reported = (datetime.now(timezone.utc) - timedelta(days=3)).replace(hour=23, minute=30, second=0, microsecond=0)
    from app.models import Breakdown

    with client.test_db_session() as db:
        ticket = db.get(Breakdown, first["id"])
        ticket.reported_at = reported
        db.commit()

    attended = client.post(
        f"/api/breakdowns/{first['id']}/attend",
        json={"notes": "Damaged coolant hose confirmed."},
        headers=tech_csrf,
    )
    assert attended.status_code == 200, attended.text
    handover = reported + timedelta(minutes=75)
    restored = client.post(
        f"/api/breakdowns/{first['id']}/restore",
        json={
            "confirmed_reason": "Coolant hose damaged",
            "root_cause": "Hose worn through at clamp",
            "corrective_action": "Replaced the damaged hose",
            "preventive_action": "Inspect hose routing during PM",
            "discipline": "mechanical",
            "classification": "unplanned",
            "handover_at": handover.isoformat(),
            "remarks": "Test run passed",
            "spares": [{"spare_part_id": spare_id, "quantity": 2}],
        },
        headers=tech_csrf,
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["restoration_minutes"] == 75
    assert restored.json()["status"] == "restored"
    assert len(restored.json()["attendances"]) == 1
    assert restored.json()["spares"][0]["quantity"] == 2
    assert client.post(f"/api/breakdowns/{first['id']}/close", headers=admin_csrf).status_code == 200
    search = client.get("/api/search?q=Coolant%20hose", headers=admin_csrf)
    assert search.status_code == 200, search.text
    assert any(item["id"] == first["id"] for item in search.json()["breakdowns"])

    with client.test_db_session() as db:
        assert db.get(SparePart, spare_id).current_stock == 1

    second = report(client, operator_csrf, "small-ticket-00001").json()
    assert client.post(f"/api/breakdowns/{second['id']}/attend", json={}, headers=tech_csrf).status_code == 200
    small_handover = datetime.now(timezone.utc)
    small = client.post(
        f"/api/breakdowns/{second['id']}/restore",
        json={
            "confirmed_reason": "Loose connector",
            "root_cause": "Connector not fully seated",
            "corrective_action": "Reseated connector",
            "discipline": "electrical",
            "classification": "small",
            "handover_at": small_handover.isoformat(),
        },
        headers=tech_csrf,
    )
    assert small.status_code == 200, small.text
    assert small.json()["classification"] == "small"

    downtime = client.get("/api/reports/downtime", headers=admin_csrf).json()
    assert [row["ticket_number"] for row in downtime] == [first["ticket_number"]]
    history = client.get(f"/api/history/{client.test_machine_id}", headers=admin_csrf).json()
    assert [row["ticket_number"] for row in history] == [first["ticket_number"]]

    duplicate_restore = client.post(
        f"/api/breakdowns/{first['id']}/restore",
        json={
            "confirmed_reason": "duplicate",
            "root_cause": "duplicate",
            "corrective_action": "duplicate",
            "discipline": "mechanical",
            "classification": "unplanned",
            "handover_at": handover.isoformat(),
        },
        headers=tech_csrf,
    )
    assert duplicate_restore.status_code == 409
    with client.test_db_session() as db:
        assert db.get(SparePart, spare_id).current_stock == 1


def test_mutations_require_csrf_and_dashboard_reports_empty_data(client):
    client.get("/")
    response = client.post("/api/auth/login", json={"username": "admin", "password": "test-password-admin-1"})
    assert response.status_code == 403
    csrf = login(client, "admin", "test-password-admin-1")
    dashboard = client.get("/api/overview", headers=csrf)
    assert dashboard.status_code == 200
    assert dashboard.json()["machine_count"] == 1
    assert dashboard.json()["mtbf"] is None


def build_machine_workbook(rows):
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(
        [
            "Machine Number",
            "Machine Name",
            "Plant Code",
            "Department",
            "Manufacturer",
            "Model",
            "Serial Number",
            "Criticality",
        ]
    )
    for row in rows:
        worksheet.append(row)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def build_register_workbook():
    workbook = Workbook()
    old_sheet = workbook.active
    old_sheet.title = "ET 1 APR 26"
    latest_sheet = workbook.create_sheet("ET 1 NOV 26")
    et2_sheet = workbook.create_sheet("MACHINE LIST ET 02")
    for sheet, revision, machine_number, shop in (
        (old_sheet, 25, "ET 20", "TEST"),
        (latest_sheet, 26, "ET 22", "TEST"),
        (et2_sheet, 19, "ET 24", "DGS SHOP (ET 02)"),
    ):
        sheet.append(["", "", "", "", "", "", "Rev. No.", revision])
        sheet.append(["", "", "", "", "", "", "Rev. Date", datetime(2026, 11, 1)])
        sheet.append(["", "", "", "", "", "", "SHOP", shop])
        sheet.append(
            [
                "SR. NO.",
                "MACHINE NAME",
                "YEAR OF COMM.",
                "MACHINE NO.",
                "MAKE",
                "LOCATION",
                "RANKING",
            ]
        )
        sheet.append([1, "Vertical milling machine", 2008, machine_number, "Acme", "ALU. MACHINE SHOP", "B"])
        sheet.append(["UTILITY MACHINE", None, None, None, None, None, None])
        sheet.append(["PREPARED BY: Test", None, None, None, None, None, None])
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def test_machine_excel_import_is_validated_atomic_and_admin_only(client):
    admin_csrf = login(client, "admin", "test-password-admin-1")
    workbook_data = build_machine_workbook(
        [
            ["new-01", "New machine", "TEST", "Production", "Acme", "X1", "SN-1", "high"],
            ["new-02", "Second machine", "Test Plant", "", "", "", "", ""],
        ]
    )
    response = client.post(
        "/api/machines/import",
        files={"file": ("machines.xlsx", workbook_data, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=admin_csrf,
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"created": 2}

    with client.test_db_session() as db:
        first = db.query(Machine).filter_by(machine_number="NEW-01").one()
        second = db.query(Machine).filter_by(machine_number="NEW-02").one()
        assert first.department_id is not None
        assert first.criticality == "high"
        assert second.department_id is None
        assert second.criticality == "medium"

    invalid_workbook = build_machine_workbook(
        [
            ["uncommitted", "Valid row", "TEST", "", "", "", "", ""],
            ["ET-161", "Duplicate machine", "TEST", "", "", "", "", ""],
        ]
    )
    rejected = client.post(
        "/api/machines/import",
        files={"file": ("machines.xlsx", invalid_workbook, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=admin_csrf,
    )
    assert rejected.status_code == 422
    assert "ET-161 is already registered" in rejected.json()["detail"]
    with client.test_db_session() as db:
        assert db.query(Machine).filter_by(machine_number="UNCOMMITTED").count() == 0

    template = client.get("/api/machines/import-template.xlsx", headers=admin_csrf)
    assert template.status_code == 200
    template_workbook = load_workbook(BytesIO(template.content), read_only=True)
    assert list(next(template_workbook.active.iter_rows(values_only=True))) == [
        "SR. NO.",
        "MACHINE NAME",
        "YEAR OF COMM.",
        "MACHINE NO.",
        "MAKE",
        "LOCATION",
        "RANKING",
        "PLANT CODE",
    ]
    template_workbook.close()

    operator_csrf = login(client, "operator", "test-password-operator-1")
    denied = client.post(
        "/api/machines/import",
        files={"file": ("machines.xlsx", workbook_data)},
        headers=operator_csrf,
    )
    assert denied.status_code == 403


def test_native_machine_register_import_uses_latest_plant_revision_and_add_machine_schema(client):
    with client.test_db_session() as db:
        db.add(Plant(code="ET-2", name="ET 2"))
        db.commit()
    admin_csrf = login(client, "admin", "test-password-admin-1")
    upload = client.post(
        "/api/machines/import",
        files={"file": ("machine-register.xlsx", build_register_workbook())},
        headers=admin_csrf,
    )
    assert upload.status_code == 200, upload.text
    assert upload.json() == {"created": 2}

    with client.test_db_session() as db:
        machine = db.query(Machine).filter_by(machine_number="ET 22").one()
        assert machine.sr_no == 1
        assert machine.year_of_commissioning == "2008"
        assert machine.manufacturer == "Acme"
        assert machine.location == "ALU. MACHINE SHOP"
        assert machine.ranking == "B"
        et2_machine = db.query(Machine).filter_by(machine_number="ET 24").one()
        assert et2_machine.plant_id == db.query(Plant).filter_by(code="ET-2").one().id

    plant_id = client.get("/api/plants", headers=admin_csrf).json()[0]["id"]
    created = client.post(
        "/api/machines",
        json={
            "sr_no": 2,
            "name": "Manual machine",
            "year_of_commissioning": "2023-04-07",
            "machine_number": "ET 23",
            "plant_id": plant_id,
            "manufacturer": "Acme",
            "location": "PDC SHOP",
            "ranking": "A",
            "criticality": "high",
        },
        headers=admin_csrf,
    )
    assert created.status_code == 200, created.text
    assert created.json()["machine_number"] == "ET 23"
    assert created.json()["year_of_commissioning"] == "2023-04-07"
    assert created.json()["location"] == "PDC SHOP"
    assert created.json()["ranking"] == "A"
