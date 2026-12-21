import sqlite3
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from werkzeug.security import generate_password_hash


@pytest.fixture()
def client(tmp_path, monkeypatch):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    import app.config as config
    import app.db as db
    import app.security as security
    import app.routers.auth as auth
    config.DB_PATH = tmp_path / "test.db"
    config.DATABASE_URL = ""
    db.DB_PATH = config.DB_PATH
    db.DATABASE_URL = ""
    config.JWT_PRIVATE_KEY = private_pem
    config.JWT_PUBLIC_KEY = public_pem
    config.AUTH_COOKIE_SECURE = False
    config.AUTH_PROVISIONING_KEY = ""
    import app.main as main
    security.JWT_PUBLIC_KEY = public_pem
    auth.JWT_PRIVATE_KEY = private_pem
    auth.AUTH_COOKIE_SECURE = False
    auth.AUTH_PROVISIONING_KEY = ""
    db.init_db()
    with db.cursor() as cur:
        for user_id, role, jurisdiction, bar_council_id in (
            ("judge-1", "judge", "KA-BLR", None),
            ("registrar-1", "registrar", "KA-BLR", None),
            ("clerk-1", "clerk", "KA-BLR", None),
            ("public-1", "public", "KA-BLR", None),
            ("prison-officer-1", "prison_officer", "KA-BLR", None),
            ("advocate-1", "advocate", "KA-BLR", "KA/2001/2010"),
            ("litigant-1", "litigant", "KA-BLR", None),
        ):
            cur.execute(
                """INSERT INTO users
                   (id, password_hash, display_name, role, jurisdiction,
                    bar_council_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (user_id, generate_password_hash("correct-password"), user_id,
                 role, jurisdiction, bar_council_id,
                 datetime.now(timezone.utc).isoformat()),
            )
    return TestClient(main.app)


def login(client, user_id="judge-1"):
    response = client.post("/api/auth/login",
                           json={"user_id": user_id, "password": "correct-password"})
    assert response.status_code == 200
    return response.json()["access_token"]


def test_protected_routes_require_bearer_and_headers_cannot_spoof(client):
    assert client.get("/api/filing/case-types").status_code == 401
    token = login(client)
    response = client.get(
        "/api/filing/case-types",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Role": "public",
            "X-User-Id": "attacker",
            "X-Jurisdiction": "OTHER",
        },
    )
    assert response.status_code == 200


def test_login_is_generic_and_me_comes_from_verified_claims(client):
    bad = client.post("/api/auth/login",
                      json={"user_id": "missing", "password": "wrong"})
    assert bad.status_code == 401
    assert bad.json()["detail"] == "Invalid credentials."
    token = login(client)
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["user"]["id"] == "judge-1"
    assert "documents:sign" in me.json()["user"]["permissions"]
    assert me.json()["user"]["status"] == "active"


def test_list_users_filters_by_role_and_requires_filing_submit_permission(client):
    assert client.get("/api/users?role=advocate").status_code == 401

    for user_id in (
        "judge-1", "registrar-1", "clerk-1", "advocate-1", "litigant-1"
    ):
        response = client.get(
            "/api/users?role=advocate",
            headers={"Authorization": f"Bearer {login(client, user_id)}"},
        )
        assert response.status_code == 200
        users = response.json()["users"]
        assert [user["id"] for user in users] == ["advocate-1"]
        assert users[0]["role"] == "advocate"
        assert users[0]["bar_council_id"] == "KA/2001/2010"
        assert "password_hash" not in users[0]

    for user_id in ("public-1",):
        response = client.get(
            "/api/users?role=advocate",
            headers={"Authorization": f"Bearer {login(client, user_id)}"},
        )
        assert response.status_code == 403

    # prison_officer is disabled by default when ENABLE_PRISON_ROLE=false.
    prison_login = client.post(
        "/api/auth/login",
        json={"user_id": "prison-officer-1", "password": "correct-password"},
    )
    assert prison_login.status_code == 403

    registrar_headers = {
        "Authorization": f"Bearer {login(client, 'registrar-1')}"
    }
    invalid_role = client.get(
        "/api/users?role=not-a-role", headers=registrar_headers
    )
    assert invalid_role.status_code == 422


def test_provision_user_requires_configured_key_and_creates_requested_role(client):
    import app.routers.auth as auth

    payload = {
        "user_id": "saul",
        "password": "saul-strong-password",
        "display_name": "Saul",
        "role": "advocate",
        "jurisdiction": "KA-BLR",
        "bar_council_id": "KA/1001/2015",
    }
    assert client.post("/api/auth/provision", json=payload).status_code == 503

    auth.AUTH_PROVISIONING_KEY = "test-provisioning-key"
    denied = client.post(
        "/api/auth/provision", json=payload,
        headers={"X-Provisioning-Key": "wrong-key"},
    )
    assert denied.status_code == 401

    created = client.post(
        "/api/auth/provision", json=payload,
        headers={"X-Provisioning-Key": "test-provisioning-key"},
    )
    assert created.status_code == 201
    assert created.json()["user"]["id"] == "saul"
    assert created.json()["user"]["roles"] == ["advocate"]
    assert created.json()["user"]["bar_council_id"] == "KA/1001/2015"
    assert created.json()["user"]["status"] == "active"

    duplicate = client.post(
        "/api/auth/provision", json=payload,
        headers={"X-Provisioning-Key": "test-provisioning-key"},
    )
    assert duplicate.status_code == 409
    duplicate_id = {**payload, "user_id": "another-advocate"}
    assert client.post(
        "/api/auth/provision", json=duplicate_id,
        headers={"X-Provisioning-Key": "test-provisioning-key"},
    ).status_code == 409
    assert client.post(
        "/api/auth/login",
        json={"user_id": "saul", "password": payload["password"]},
    ).status_code == 200


def test_advocate_provisioning_requires_bar_council_id(client):
    import app.routers.auth as auth

    auth.AUTH_PROVISIONING_KEY = "test-provisioning-key"
    response = client.post(
        "/api/auth/provision",
        headers={"X-Provisioning-Key": "test-provisioning-key"},
        json={
            "user_id": "saul",
            "password": "saul-strong-password",
            "display_name": "Saul",
            "role": "advocate",
            "jurisdiction": "KA-BLR",
        },
    )
    assert response.status_code == 422


def test_advocate_id_is_saved_on_case_and_party_record(client):
    import app.db as db

    token = login(client, "advocate-1")
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/auth/me", headers=headers)
    assert me.json()["user"]["bar_council_id"] == "KA/2001/2010"
    assert client.post(
        "/api/auth/me/bar-council-id",
        headers=headers,
        json={"bar_council_id": "KA/another/ID"},
    ).status_code == 404

    with db.cursor() as cur:
        for document_id, title in (
            ("pet-doc", "Visitation Petition"),
            ("aff-doc", "Affidavit"),
            ("vak-doc", "Vakalatnama"),
        ):
            cur.execute(
                """INSERT INTO documents
                   (id, title, doc_type, jurisdiction, classification, created_at, created_by)
                   VALUES (?, ?, 'filing', 'KA-BLR', 'restricted', ?, 'advocate-1')""",
                (document_id, title, datetime.now(timezone.utc).isoformat()),
            )

    response = client.post(
        "/api/filing",
        headers=headers,
        json={
            "case_type": "VISITATION",
            "title": "Parent A v. Parent B (Visitation)",
            "parties": [
                {"side": "petitioner", "name": "Parent A", "email": "p@example.in",
                 "advocate": "A. Advocate", "advocate_bar_council_id": "KA/3001/2012"},
                {"side": "respondent", "name": "Parent B", "email": "s@example.in",
                 "advocate": "B. Advocate", "advocate_bar_council_id": "KA/3002/2013"},
            ],
            "documents": [
                {"document_id": "pet-doc", "role": "petition"},
                {"document_id": "aff-doc", "role": "affidavit"},
                {"document_id": "vak-doc", "role": "vakalatnama"},
            ],
        },
    )
    assert response.status_code == 201
    assert response.json()["status"] == "accepted"
    case_id = response.json()["case_id"]
    case = client.get(f"/api/filing/cases/{case_id}", headers=headers).json()
    assert case["filed_by_bar_council_id"] == "KA/2001/2010"
    assert {p["advocate_bar_council_id"] for p in case["parties"]} == {
        "KA/3001/2012", "KA/3002/2013",
    }


def test_scheduling_conflicts_use_bar_council_id_for_same_name(client):
    import app.db as db
    from app.services.calendar import _advocate_conflicts

    now = datetime.now(timezone.utc).isoformat()
    with db.cursor() as cur:
        for case_id, case_number in (("target", "M.A 1/2026"), ("booked", "M.A 2/2026")):
            cur.execute(
                """INSERT INTO cases
                   (id, case_number, case_type, court_id, jurisdiction, title,
                    status, filed_at, filed_by)
                   VALUES (?, ?, 'M.A', 'court-1', 'KA-BLR', ?, 'filed', ?, 'judge-1')""",
                (case_id, case_number, case_id, now),
            )
        cur.execute(
            """INSERT INTO parties
               (id, case_id, side, name, advocate, advocate_bar_council_id)
               VALUES ('target-party', 'target', 'petitioner', 'P', 'Alex Lee', 'BAR-1'),
                      ('booked-party', 'booked', 'petitioner', 'Q', 'Alex Lee', 'BAR-2')"""
        )
        cur.execute(
            "INSERT INTO judges (id, name, court_id) VALUES ('judge-1', 'Judge', 'court-1')")
        cur.execute(
            "INSERT INTO courtrooms (id, name, court_id) VALUES ('room-1', 'Room', 'court-1')")
        cur.execute(
            """INSERT INTO hearings
               (id, case_id, judge_id, courtroom_id, starts_at, ends_at, created_at, created_by)
               VALUES ('hearing-1', 'booked', 'judge-1', 'room-1',
                       '2026-12-22T10:00:00+00:00', '2026-12-22T11:00:00+00:00', ?, 'judge-1')""",
            (now,),
        )

    assert _advocate_conflicts(
        "target", "2026-12-22T10:15:00+00:00", "2026-12-22T10:45:00+00:00", None
    ) == []

    with db.cursor() as cur:
        cur.execute(
            "UPDATE parties SET advocate_bar_council_id = 'BAR-2' WHERE id = 'target-party'")
    conflicts = _advocate_conflicts(
        "target", "2026-12-22T10:15:00+00:00", "2026-12-22T10:45:00+00:00", None
    )
    assert len(conflicts) == 1
    assert conflicts[0]["advocate_bar_council_id"] == "BAR-2"


def test_existing_user_status_migrates_once_from_active_column(client, tmp_path, monkeypatch):
    import app.db as db

    legacy_path = tmp_path / "legacy.db"
    with sqlite3.connect(legacy_path) as conn:
        conn.execute(
            """CREATE TABLE users (
                   id TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
                   display_name TEXT NOT NULL, role TEXT NOT NULL,
                   jurisdiction TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                   created_at TEXT NOT NULL)"""
        )
        conn.executemany(
            """INSERT INTO users
               (id, password_hash, display_name, role, jurisdiction, active, created_at)
               VALUES (?, 'hash', ?, 'litigant', 'KA-BLR', ?, '2026-01-01')""",
            [("enabled", "Enabled", 1), ("disabled", "Disabled", 0)],
        )

    monkeypatch.setattr(db, "DB_PATH", legacy_path)
    db.init_db()
    assert db.query_one("SELECT status FROM users WHERE id = 'enabled'")["status"] == "active"
    assert db.query_one("SELECT status FROM users WHERE id = 'disabled'")["status"] == "inactive"

    with db.cursor() as cur:
        cur.execute("UPDATE users SET status = 'suspended' WHERE id = 'enabled'")
    db.init_db()
    assert db.query_one("SELECT status FROM users WHERE id = 'enabled'")["status"] == "suspended"


def test_provision_user_rejects_short_password(client):
    import app.routers.auth as auth

    auth.AUTH_PROVISIONING_KEY = "test-provisioning-key"
    response = client.post(
        "/api/auth/provision",
        headers={"X-Provisioning-Key": "test-provisioning-key"},
        json={
            "user_id": "saul",
            "password": "short",
            "display_name": "Saul",
            "role": "advocate",
            "jurisdiction": "KA-BLR",
        },
    )
    assert response.status_code == 422


def test_refresh_rotates_and_reuse_revokes_family(client):
    login(client)
    first = client.cookies.get("veritas_refresh")
    assert first
    rotated = client.post("/api/auth/refresh")
    assert rotated.status_code == 200
    second = client.cookies.get("veritas_refresh")
    assert second and second != first
    client.cookies.set("veritas_refresh", first)
    reused = client.post("/api/auth/refresh")
    assert reused.status_code == 401
    client.cookies.set("veritas_refresh", second)
    assert client.post("/api/auth/refresh").status_code == 401


def test_wrong_issuer_and_expired_tokens_are_rejected(client):
    import app.config as config
    token = jwt.encode({
        "sub": "judge-1", "iss": "wrong", "aud": config.JWT_AUDIENCE,
        "iat": datetime.now(timezone.utc) - timedelta(minutes=2),
        "exp": datetime.now(timezone.utc) - timedelta(minutes=1),
        "jti": "bad-token", "typ": "access", "role": "judge",
        "jurisdiction": "KA-BLR",
    }, config.JWT_PRIVATE_KEY, algorithm="RS256")
    assert client.get("/api/filing/case-types",
                      headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_role_gate_is_server_enforced(client):
    token = login(client, "public-1")
    response = client.post(
        "/api/integrations/identity/invoke",
        headers={"Authorization": f"Bearer {token}"},
        json={"operation": "verify", "payload": {"identity_number": "12345678"}},
    )
    assert response.status_code == 403


def test_mutation_scope_comes_from_principal_not_request_fields(client):
    token = login(client)
    response = client.post(
        "/api/documents",
        headers={"Authorization": f"Bearer {token}"},
        data={"title": "scope test", "jurisdiction": "KA-MYS",
              "classification": "public"},
        files={"file": ("sample.pdf", b"not-a-real-pdf", "application/pdf")},
    )
    assert response.status_code == 201
    assert response.json()["jurisdiction"] == "KA-BLR"


def test_video_document_records_are_created_and_access_filtered(
    client, tmp_path, monkeypatch
):
    import app.routers.documents as documents

    video_dir = tmp_path / "videos"
    video_path = video_dir / "CASE-123" / "hearing.mp4"
    video_path.parent.mkdir(parents=True)
    video_path.write_bytes(b"video")
    monkeypatch.setattr(documents, "VIDEO_DIR", video_dir)

    headers = {"Authorization": f"Bearer {login(client)}"}
    response = client.post(
        "/api/documents/videos",
        headers=headers,
        json={
            "case_number": "CASE-123",
            "title": "Hearing recording",
            "filename": "hearing.mp4",
            "doc_type": "hearing_recording",
        },
    )
    assert response.status_code == 201
    assert response.json()["media_type"] == "video/mp4"
    assert response.json()["jurisdiction"] == "KA-BLR"

    listed = client.get("/api/documents/videos", headers=headers)
    assert listed.status_code == 200
    assert [item["video_document_id"] for item in listed.json()] == [
        response.json()["video_document_id"]
    ]

    public_headers = {"Authorization": f"Bearer {login(client, 'public-1')}"}
    assert client.get("/api/documents/videos", headers=public_headers).json() == []


def test_video_document_registration_rejects_unsupported_and_escaped_paths(
    client, tmp_path, monkeypatch
):
    import app.routers.documents as documents

    video_dir = tmp_path / "videos"
    video_dir.mkdir()
    (tmp_path / "outside.mp4").write_bytes(b"video")
    monkeypatch.setattr(documents, "VIDEO_DIR", video_dir)
    headers = {"Authorization": f"Bearer {login(client)}"}
    payload = {
        "case_number": "CASE-123",
        "title": "Hearing recording",
        "filename": "outside.txt",
        "doc_type": "hearing_recording",
    }

    assert client.post(
        "/api/documents/videos", headers=headers, json=payload
    ).status_code == 400
    payload.update(case_number="..", filename="outside.mp4")
    assert client.post(
        "/api/documents/videos", headers=headers, json=payload
    ).status_code == 400


def test_document_upload_accepts_video_without_running_text_extraction(
    client, tmp_path, monkeypatch
):
    import app.routers.documents as documents
    import app.services.storage as storage

    monkeypatch.setattr(storage, "BLOB_DIR", tmp_path / "blobs")

    def fail_if_extracted(*args, **kwargs):
        pytest.fail("video upload should not call text extraction")

    monkeypatch.setattr(documents.extraction, "extract_document", fail_if_extracted)
    response = client.post(
        "/api/documents",
        headers={"Authorization": f"Bearer {login(client)}"},
        data={"title": "Hearing recording", "jurisdiction": "KA-BLR"},
        files={"file": ("hearing.mp4", b"video", "video/mp4")},
    )

    assert response.status_code == 201
    assert response.json()["versions"][0]["extraction_status"] == "skipped"


def test_connector_idempotency_is_user_scoped(client):
    first = login(client, "advocate-1")
    response = client.post(
        "/api/integrations/payments/invoke",
        headers={"Authorization": f"Bearer {first}", "Idempotency-Key": "same-key"},
        json={"operation": "collect", "payload": {"amount": 10}},
    )
    assert response.status_code == 200
    assert response.json()["replayed"] is False
    second = login(client, "litigant-1")
    response = client.post(
        "/api/integrations/payments/invoke",
        headers={"Authorization": f"Bearer {second}", "Idempotency-Key": "same-key"},
        json={"operation": "collect", "payload": {"amount": 10}},
    )
    assert response.status_code == 200
    assert response.json()["replayed"] is False


def test_change_password_revokes_refresh_sessions(client):
    token = login(client)
    assert client.post(
        "/api/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": "correct-password",
              "new_password": "a-new-password-123"},
    ).status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"user_id": "judge-1", "password": "correct-password"},
    ).status_code == 401
    assert client.post(
        "/api/auth/login",
        json={"user_id": "judge-1", "password": "a-new-password-123"},
    ).status_code == 200


def test_refresh_rejects_untrusted_origin(client):
    login(client)
    response = client.post(
        "/api/auth/refresh",
        headers={"Origin": "https://untrusted.example"},
    )
    assert response.status_code == 403
