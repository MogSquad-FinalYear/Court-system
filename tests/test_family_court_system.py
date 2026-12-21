"""Comprehensive regression & security suite for the Indian Family Court backend."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from werkzeug.security import generate_password_hash


@pytest.fixture()
def env(tmp_path, monkeypatch):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()

    import app.config as config
    import app.db as db
    import app.main as main
    import app.routers.auth as auth
    import app.security as security
    import app.services.storage as storage

    db_path = tmp_path / "family_court_test.db"
    blob_dir = tmp_path / "blobs"
    blob_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "DATABASE_URL", "")
    monkeypatch.setattr(config, "BLOB_DIR", blob_dir)
    monkeypatch.setattr(config, "JWT_PRIVATE_KEY", private_pem)
    monkeypatch.setattr(config, "JWT_PUBLIC_KEY", public_pem)
    monkeypatch.setattr(config, "AUTH_COOKIE_SECURE", False)
    monkeypatch.setattr(config, "AUTH_PROVISIONING_KEY", "secret-prov-key-123456")
    monkeypatch.setattr(config, "ENABLE_PRISON_ROLE", False)
    monkeypatch.setattr(config, "VISION_AGENT_API_KEY", "")

    monkeypatch.setattr(db, "DB_PATH", db_path)
    monkeypatch.setattr(db, "DATABASE_URL", "")
    monkeypatch.setattr(storage, "BLOB_DIR", blob_dir)
    monkeypatch.setattr(security, "JWT_PUBLIC_KEY", public_pem)
    monkeypatch.setattr(auth, "JWT_PRIVATE_KEY", private_pem)
    monkeypatch.setattr(auth, "AUTH_COOKIE_SECURE", False)
    monkeypatch.setattr(auth, "AUTH_PROVISIONING_KEY", "secret-prov-key-123456")

    db.init_db()
    now = datetime.now(timezone.utc).isoformat()
    with db.cursor() as cur:
        users = [
            ("judge-blr", "judge", "KA-BLR", None),
            ("judge-mys", "judge", "KA-MYS", None),
            ("reg-1", "registrar", "KA-BLR", None),
            ("clerk-blr", "clerk", "KA-BLR", None),
            ("clerk-mys", "clerk", "KA-MYS", None),
            ("adv-1", "advocate", "KA-BLR", "KA/FC/1001"),
            ("adv-2", "advocate", "KA-BLR", "KA/FC/1002"),
            ("lit-1", "litigant", "KA-BLR", None),
            ("lit-2", "litigant", "KA-BLR", None),
            ("pol-1", "police_officer", "KA-BLR", None),
            ("pol-2", "police_officer", "KA-BLR", None),
            ("prison-1", "prison_officer", "KA-BLR", None),
            ("public-1", "public", "KA-BLR", None),
        ]
        for uid, role, jur, bar_id in users:
            cur.execute(
                """INSERT INTO users
                   (id, password_hash, display_name, role, jurisdiction, bar_council_id, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', ?)""",
                (uid, generate_password_hash("StrongPass!123"), uid, role, jur, bar_id, now),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (?, ?)", (uid, role))
            cur.execute("INSERT INTO user_jurisdictions (user_id, jurisdiction) VALUES (?, ?)", (uid, jur))

        # Seed multi-role + multi-jurisdiction judge-registrar user
        cur.execute(
            """INSERT INTO users
               (id, password_hash, display_name, role, jurisdiction, bar_council_id, status, created_at)
               VALUES ('multi-1', ?, 'Multi User', 'clerk', 'KA-BLR', NULL, 'active', ?)""",
            (generate_password_hash("StrongPass!123"), now),
        )
        cur.execute("INSERT INTO user_roles (user_id, role) VALUES ('multi-1', 'clerk'), ('multi-1', 'judge')")
        cur.execute("INSERT INTO user_jurisdictions (user_id, jurisdiction) VALUES ('multi-1', 'KA-BLR'), ('multi-1', 'KA-MYS')")

        cur.execute(
            "INSERT INTO judges (id, name, court_id, sitting_start, sitting_end) "
            "VALUES ('j-1', 'Judge A', 'FAMILY-COURT-01', '10:30', '16:30'), "
            "('j-2', 'Judge B', 'FAMILY-COURT-01', '10:30', '16:30')"
        )
        cur.execute(
            "INSERT INTO courtrooms (id, name, court_id, capacity, video_link) "
            "VALUES ('r-1', 'Hall 1', 'FAMILY-COURT-01', 30, 1), "
            "('r-2', 'Hall 2', 'FAMILY-COURT-01', 30, 0)"
        )
        cur.execute(
            "INSERT INTO court_holidays (court_id, day, reason) VALUES ('FAMILY-COURT-01', '2026-12-25', 'Christmas')"
        )

    client = TestClient(main.app)

    def headers(user_id: str) -> dict[str, str]:
        resp = client.post("/api/auth/login", json={"user_id": user_id, "password": "StrongPass!123"})
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    def upload_doc(user_id: str, title: str, classification: str = "restricted", filename: str = "doc.pdf", content: bytes = b"%PDF-1.4 sample") -> str:
        resp = client.post(
            "/api/documents",
            headers=headers(user_id),
            data={"title": title, "jurisdiction": "KA-BLR", "classification": classification},
            files={"file": (filename, content, "application/pdf")},
        )
        assert resp.status_code == 201, resp.text
        return resp.json()["document_id"]

    return {"client": client, "headers": headers, "upload_doc": upload_doc, "db": db, "config": config}


def _file_divorce(env, filer="adv-1", title="Spouse A v. Spouse B", extra=None):
    client, headers, upload_doc = env["client"], env["headers"], env["upload_doc"]
    docs = [
        {"document_id": upload_doc(filer, f"petition-{title}"), "role": "petition"},
        {"document_id": upload_doc(filer, f"marriage-{title}"), "role": "marriage_proof"},
        {"document_id": upload_doc(filer, f"affidavit-{title}"), "role": "affidavit"},
        {"document_id": upload_doc(filer, f"vakalat-{title}"), "role": "vakalatnama"},
    ]
    payload = {
        "case_type": "DIVORCE",
        "title": title,
        "parties": [
            {"side": "petitioner", "name": "Spouse A", "email": "a@example.in",
             "advocate": "Adv One", "advocate_bar_council_id": "KA/FC/1001"},
            {"side": "respondent", "name": "Spouse B", "address_for_service": "Bengaluru"},
        ],
        "documents": docs,
        "filing_details": {
            "marriage_date": "2018-05-10",
            "marriage_location": "Bengaluru",
            "grounds": "Mutual incompatibility pleaded under applicable personal law",
            "relief_requested": "Dissolution of marriage",
        },
        "enforce_details": True,
    }
    if extra:
        payload.update(extra)
    resp = client.post("/api/filing", headers=headers(filer), json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_only_family_court_case_types_supported_and_legacy_rejected(env):
    client, headers = env["client"], env["headers"]
    cts = client.get("/api/filing/case-types", headers=headers("clerk-blr")).json()["case_types"]
    names = {c["case_type"] for c in cts}
    assert names == {
        "DIVORCE", "MUTUAL_DIVORCE", "JUDICIAL_SEPARATION", "RCR", "NULLITY",
        "MAINTENANCE", "CUSTODY", "VISITATION", "GUARDIANSHIP",
        "MARITAL_PROPERTY", "MARITAL_INJUNCTION", "LEGITIMACY",
    }
    for obsolete in ("CRL.A", "CRL.P", "W.P", "O.S", "M.A", "EXEC"):
        r = client.post(
            "/api/filing",
            headers=headers("clerk-blr"),
            json={"case_type": obsolete, "title": "Rejected Legacy", "parties": [], "documents": []},
        )
        assert r.status_code == 201
        assert r.json()["status"] == "rejected"
        assert r.json()["case_number"] is None
        assert r.json()["objections"][0]["code"] == "unknown_case_type"


def test_defective_filing_returns_all_objections_and_burns_no_case_number(env):
    client, headers = env["client"], env["headers"]
    before = {
        c["case_type"]: c["next_number"]
        for c in client.get("/api/filing/case-types", headers=headers("clerk-blr")).json()["case_types"]
    }["DIVORCE"]
    r = client.post(
        "/api/filing",
        headers=headers("adv-1"),
        json={
            "case_type": "DIVORCE",
            "title": "Defective Divorce",
            "enforce_details": True,
            "parties": [{"side": "petitioner", "name": "Only Petitioner"}],
            "documents": [],
            "filing_details": {"marriage_date": "2099-01-01"},
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "rejected"
    assert body["case_number"] is None
    codes = {o["code"] for o in body["objections"]}
    assert "missing_document" in codes
    assert "no_respondent" in codes
    assert "no_contact" in codes
    assert "missing_filing_detail" in codes
    assert "invalid_marriage_date" in codes

    after = {
        c["case_type"]: c["next_number"]
        for c in client.get("/api/filing/case-types", headers=headers("clerk-blr")).json()["case_types"]
    }["DIVORCE"]
    assert before == after


def test_fee_calculation_versioning_and_exemptions_marked_placeholder(env):
    client, headers = env["client"], env["headers"]
    h = headers("clerk-blr")
    r_2024 = client.post("/api/filing/fees/calculate", headers=h, json={"case_type": "DIVORCE", "filing_date": "2026-01-01"}).json()
    r_2020 = client.post("/api/filing/fees/calculate", headers=h, json={"case_type": "DIVORCE", "filing_date": "2021-01-01"}).json()
    assert r_2024["is_placeholder"] is True
    assert r_2024["total"] > r_2020["total"]
    exempt = client.post("/api/filing/fees/calculate", headers=h, json={"case_type": "DIVORCE", "exemptions": ["legal_aid"]}).json()
    assert exempt["total"] == 0.0


def test_advocate_representation_and_immediate_revocation(env):
    client, headers = env["client"], env["headers"]
    filed = _file_divorce(env, filer="adv-1")
    case_id = filed["case_id"]
    assert client.get(f"/api/cases/{case_id}", headers=headers("adv-1")).status_code == 200
    assert client.get(f"/api/cases/{case_id}", headers=headers("adv-2")).status_code == 404
    assert client.get(f"/api/cases/{case_id}", headers=headers("lit-2")).status_code == 404

    # Registrar revokes adv-1 representation -> immediate 404
    rev = client.delete(f"/api/cases/{case_id}/advocates/KA%2FFC%2F1001", headers=headers("reg-1"))
    assert rev.status_code == 200
    assert client.get(f"/api/cases/{case_id}", headers=headers("adv-1")).status_code == 404


def test_multi_role_and_multi_jurisdiction_user_not_limited_to_first_role(env):
    client, headers = env["client"], env["headers"]
    me = client.get("/api/auth/me", headers=headers("multi-1")).json()["user"]
    assert set(me["roles"]) == {"clerk", "judge"}
    assert set(me["jurisdictions"]) == {"KA-BLR", "KA-MYS"}
    assert "orders:create" in me["permissions"]
    assert "scheduling:write" in me["permissions"]


def test_police_officer_strictly_scoped_and_prison_disabled_by_default(env):
    client, headers = env["client"], env["headers"]
    filed = _file_divorce(env)
    case_id = filed["case_id"]

    # Police cannot view general cases
    assert client.get(f"/api/cases/{case_id}", headers=headers("pol-1")).status_code == 404

    # Registrar assigns direction to pol-1 only
    d = client.post(
        "/api/police/directions",
        headers=headers("reg-1"),
        json={"case_id": case_id, "officer_user_id": "pol-1", "direction_type": "notice_service", "instructions": "Serve summons"},
    )
    assert d.status_code == 201
    did = d.json()["id"]

    assert [x["id"] for x in client.get("/api/police/directions", headers=headers("pol-1")).json()["directions"]] == [did]
    assert client.get("/api/police/directions", headers=headers("pol-2")).json()["directions"] == []
    assert client.get(f"/api/cases/{case_id}", headers=headers("pol-1")).status_code == 200
    assert client.get(f"/api/cases/{case_id}", headers=headers("pol-2")).status_code == 404

    rep = client.post(f"/api/police/directions/{did}/report", headers=headers("pol-1"), json={"status": "served", "report_text": "Served personally"})
    assert rep.status_code == 200
    assert client.post(f"/api/police/directions/{did}/report", headers=headers("pol-2"), json={"status": "served"}).status_code == 404

    # Prison officer & connector disabled by default
    assert client.post("/api/auth/login", json={"user_id": "prison-1", "password": "StrongPass!123"}).status_code == 403
    assert client.post("/api/integrations/prison/invoke", headers=headers("reg-1"), json={"operation": "custody_status", "payload": {"party_id": "p1"}}).status_code == 403


def test_evidence_immutability_chain_of_custody_and_child_protection(env):
    client, headers, upload_doc = env["client"], env["headers"], env["upload_doc"]
    custody_filing = client.post(
        "/api/filing",
        headers=headers("adv-1"),
        json={
            "case_type": "CUSTODY",
            "title": "Minor Child Custody",
            "enforce_details": True,
            "filing_details": {
                "child_details": "Minor aged 8",
                "current_caregiver": "Parent A",
                "child_residence": "Bengaluru",
                "requested_arrangement": "Shared custody",
            },
            "parties": [
                {"side": "petitioner", "name": "Parent A", "email": "a@example.in",
                 "advocate": "Adv One", "advocate_bar_council_id": "KA/FC/1001"},
                {"side": "respondent", "name": "Parent B", "phone": "+919000000001"},
            ],
            "documents": [
                {"document_id": upload_doc("adv-1", "p"), "role": "petition"},
                {"document_id": upload_doc("adv-1", "b"), "role": "child_birth_proof"},
                {"document_id": upload_doc("adv-1", "a"), "role": "affidavit"},
                {"document_id": upload_doc("adv-1", "v"), "role": "vakalatnama"},
            ],
        },
    )
    assert custody_filing.status_code == 201
    case_id = custody_filing.json()["case_id"]

    ev = client.post(
        "/api/evidence",
        headers=headers("adv-1"),
        data={"case_id": case_id, "title": "School Record", "category": "document"},
        files={"file": ("school.pdf", b"%PDF-1.4 v1", "application/pdf")},
    )
    assert ev.status_code == 201
    ev_id = ev.json()["id"]
    assert ev.json()["is_child_sensitive"] == 1

    # Duplicate content rejected; new content adds v2
    assert client.post(
        f"/api/evidence/{ev_id}/versions",
        headers=headers("adv-1"),
        files={"file": ("school.pdf", b"%PDF-1.4 v1", "application/pdf")},
    ).status_code == 409
    assert client.post(
        f"/api/evidence/{ev_id}/versions",
        headers=headers("adv-1"),
        files={"file": ("school_v2.pdf", b"%PDF-1.4 v2", "application/pdf")},
    ).status_code == 200

    # Public and unassociated clerk cannot view child-sensitive evidence once assigned to another clerk
    client.post(f"/api/cases/{case_id}/assign", headers=headers("reg-1"), json={"assigned_clerk_id": "clerk-mys"})
    assert client.get(f"/api/evidence/{ev_id}", headers=headers("public-1")).status_code == 404
    assert client.get(f"/api/evidence/{ev_id}", headers=headers("clerk-blr")).status_code == 404
    assert client.get(f"/api/evidence/{ev_id}", headers=headers("judge-blr")).status_code == 200

    integrity = client.get(f"/api/evidence/{ev_id}/integrity", headers=headers("judge-blr")).json()
    assert integrity["intact"] is True
    assert "admissibility" in integrity["admissibility_note"].lower()
    assert len(client.get(f"/api/evidence/{ev_id}/custody", headers=headers("judge-blr")).json()["history"]) >= 2


def test_orders_judgments_and_mediation_confidentiality(env):
    client, headers = env["client"], env["headers"]
    case_id = _file_divorce(env)["case_id"]

    # Non-judge cannot create or sign orders
    assert client.post(
        "/api/orders",
        headers=headers("clerk-blr"),
        json={"case_id": case_id, "order_type": "interim_order", "title": "Bad", "body": "Nope"},
    ).status_code == 403

    created = client.post(
        "/api/orders",
        headers=headers("judge-blr"),
        json={"case_id": case_id, "order_type": "final_judgment", "title": "Decree", "body": "Decree text", "visibility": "public"},
    )
    assert created.status_code == 201
    oid = created.json()["id"]

    # Draft hidden from public & advocate
    assert client.get(f"/api/orders/{oid}", headers=headers("public-1")).status_code == 404
    assert client.post(f"/api/orders/{oid}/publish", headers=headers("reg-1")).status_code == 409

    signed = client.post(f"/api/orders/{oid}/sign", headers=headers("judge-blr"))
    assert signed.status_code == 200
    assert signed.json()["signature_status"] == "signed"
    assert "not legally verifiable pki" in signed.json()["signature_scheme_note"].lower()
    assert client.post(f"/api/orders/{oid}/sign", headers=headers("judge-blr")).status_code == 409

    sealed = client.post(f"/api/orders/{oid}/seal", headers=headers("reg-1"))
    assert sealed.status_code == 200
    published = client.post(f"/api/orders/{oid}/publish", headers=headers("reg-1"))
    assert published.status_code == 200

    # Published public judgment is readable by public
    assert client.get(f"/api/orders/{oid}", headers=headers("public-1")).status_code == 200

    # Mediation confidential notes hidden from advocate, visible to judge
    med = client.post(
        "/api/mediation",
        headers=headers("clerk-blr"),
        json={"case_id": case_id, "settlement_proposal": "Terms draft", "confidential_notes": "PRIVATE MEDIATOR NOTE"},
    )
    assert med.status_code == 201
    assert "confidential_notes" not in med.json()
    adv_med = client.get(f"/api/mediation?case_id={case_id}", headers=headers("adv-1")).json()["sessions"][0]
    assert "confidential_notes" not in adv_med
    judge_med = client.get(f"/api/mediation?case_id={case_id}", headers=headers("judge-blr")).json()["sessions"][0]
    assert judge_med["confidential_notes"] == "PRIVATE MEDIATOR NOTE"


def test_scheduling_conflicts_linked_adjournment_and_reminders_security(env):
    client, headers = env["client"], env["headers"]
    case1 = _file_divorce(env, title="Case 1")["case_id"]
    case2 = _file_divorce(env, title="Case 2")["case_id"]

    # Schedule hearing 1
    h1 = client.post(
        "/api/scheduling/hearings",
        headers=headers("clerk-blr"),
        json={"case_id": case1, "judge_id": "j-1", "courtroom_id": "r-1",
              "starts_at": "2026-12-22T11:00:00", "ends_at": "2026-12-22T11:30:00", "purpose": "counselling"},
    )
    assert h1.status_code == 201
    hid1 = h1.json()["hearing_id"]

    # Same judge/room/advocate conflict
    clash = client.post(
        "/api/scheduling/hearings",
        headers=headers("clerk-blr"),
        json={"case_id": case2, "judge_id": "j-2", "courtroom_id": "r-2",
              "starts_at": "2026-12-22T11:00:00", "ends_at": "2026-12-22T11:30:00"},
    )
    assert clash.status_code == 409
    assert any(c["kind"] == "advocate_double_listed" for c in clash.json()["detail"]["conflicts"])

    # Holiday + outside sitting hours + no video link
    bad = client.post(
        "/api/scheduling/hearings",
        headers=headers("clerk-blr"),
        json={"case_id": case1, "judge_id": "j-1", "courtroom_id": "r-2",
              "starts_at": "2026-12-25T09:00:00", "ends_at": "2026-12-25T09:30:00", "requires_video": True},
    )
    assert bad.status_code == 409
    kinds = {c["kind"] for c in bad.json()["detail"]["conflicts"]}
    assert {"court_holiday", "outside_sitting_hours", "no_video_link"} <= kinds

    # Linked adjournment preserves original hearing
    adj = client.post(
        f"/api/scheduling/hearings/{hid1}/adjourn",
        headers=headers("clerk-blr"),
        json={"reason": "Counselling rescheduled", "new_starts_at": "2026-12-23T11:00:00", "new_ends_at": "2026-12-23T11:30:00"},
    )
    assert adj.status_code == 200
    assert adj.json()["new_hearing_id"]
    orig = client.get(f"/api/scheduling/hearings/{hid1}", headers=headers("clerk-blr")).json()
    assert orig["status"] == "adjourned"
    assert orig["adjournment_reason"] == "Counselling rescheduled"
    assert orig["adjourned_to_hearing_id"] == adj.json()["new_hearing_id"]

    # SECURITY: reminders/due denied for public/litigant/advocate
    assert client.get("/api/scheduling/reminders/due", headers=headers("public-1")).status_code == 403
    assert client.get("/api/scheduling/reminders/due", headers=headers("lit-1")).status_code == 403
    assert client.get("/api/scheduling/reminders/due", headers=headers("clerk-blr")).status_code == 200


def test_integration_hub_redaction_and_user_scoped_idempotency(env):
    client, headers = env["client"], env["headers"]
    r1 = client.post(
        "/api/integrations/payments/invoke",
        headers={**headers("adv-1"), "Idempotency-Key": "shared-key"},
        json={"operation": "collect", "payload": {"amount": 400}},
    )
    r2 = client.post(
        "/api/integrations/payments/invoke",
        headers={**headers("lit-1"), "Idempotency-Key": "shared-key"},
        json={"operation": "collect", "payload": {"amount": 500}},
    )
    assert r1.status_code == 200 and r1.json()["replayed"] is False
    assert r2.status_code == 200 and r2.json()["replayed"] is False
    # Replaying user 1 STILL returns user 1's receipt (never overwritten by user 2!)
    r1_replay = client.post(
        "/api/integrations/payments/invoke",
        headers={**headers("adv-1"), "Idempotency-Key": "shared-key"},
        json={"operation": "collect", "payload": {"amount": 400}},
    )
    assert r1_replay.json()["replayed"] is True
    assert r1_replay.json()["result"]["receipt_no"] == r1.json()["result"]["receipt_no"]

    # Expanded PII redaction
    client.post(
        "/api/integrations/identity/invoke",
        headers=headers("clerk-blr"),
        json={"operation": "verify", "payload": {"identity_number": "123456789012", "aadhaar": "999988887777", "pan": "ABCDE1234F"}},
    )
    calls = client.get("/api/integrations/calls?connector_id=identity", headers=headers("reg-1")).json()["calls"]
    req_json = calls[0]["request_json"]
    assert "999988887777" not in req_json
    assert "ABCDE1234F" not in req_json
    assert "123456789012" not in req_json


def test_migration_preserves_existing_historical_sqlite_data(tmp_path, monkeypatch):
    src_db = Path("data/court.db")
    if not src_db.exists():
        pytest.skip("No local data/court.db present")
    copy_db = tmp_path / "court_copy.db"
    shutil.copy2(src_db, copy_db)

    import app.config as config
    import app.db as db
    from app.migrations.runner import run_migrations

    monkeypatch.setattr(config, "DB_BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(db, "DB_PATH", copy_db)
    monkeypatch.setattr(db, "DATABASE_URL", "")

    before = sqlite3.connect(copy_db)
    before_cases = before.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    before_docs = before.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    before_users = before.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    before.close()

    res = run_migrations(backup=True)
    assert res["backup_path"] and Path(res["backup_path"]).exists()
    assert res["verification"]["integrity"] == "ok"
    assert res["verification"]["foreign_key_issues"] == []

    after = sqlite3.connect(copy_db)
    assert after.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == before_cases
    assert after.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == before_docs
    assert after.execute("SELECT COUNT(*) FROM users").fetchone()[0] == before_users
    assert after.execute("SELECT COUNT(*) FROM user_roles").fetchone()[0] >= before_users
    assert after.execute("SELECT COUNT(*) FROM case_types").fetchone()[0] == 12
    after.close()
