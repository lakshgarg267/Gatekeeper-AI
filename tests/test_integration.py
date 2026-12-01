# tests/test_integration.py
"""
Integration tests for GateKeeper AI.

Run with:
    pytest -v tests/test_integration.py

The tests use an isolated temporary SQLite database, Flask's test client,
real SQLAlchemy persistence, and hashed test-user passwords.

The suite discovers existing routes and mapped model columns where practical,
but does not silently skip missing functionality. If the application uses
different route names or required model fields, adjust the candidate names
to match the application's actual implementation.
"""

import importlib
import inspect as python_inspect
import os
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from flask import Flask
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash


# ---------------------------------------------------------------------------
# Isolate the database BEFORE importing app.py.
# ---------------------------------------------------------------------------

TEST_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = TEST_ROOT.parent

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ["FLASK_ENV"] = "testing"
os.environ["TESTING"] = "1"
os.environ["WTF_CSRF_ENABLED"] = "0"

# app.py should read this variable if it supports environment-based database
# configuration. The fixture also overrides SQLALCHEMY_DATABASE_URI after
# importing the app factory/module.
_PREIMPORT_DB_DIR = TEST_ROOT / ".pytest_db"
_PREIMPORT_DB_DIR.mkdir(parents=True, exist_ok=True)
_PREIMPORT_DB_PATH = _PREIMPORT_DB_DIR / f"preimport_{uuid.uuid4().hex}.sqlite"
os.environ["DATABASE_URL"] = f"sqlite:///{_PREIMPORT_DB_PATH.as_posix()}"
os.environ["SQLALCHEMY_DATABASE_URI"] = os.environ["DATABASE_URL"]


# ---------------------------------------------------------------------------
# App and model loading
# ---------------------------------------------------------------------------

def _import_application_module():
    """
    Import the project's application module only after test DB environment
    variables have been installed.

    If the module has already been imported by another test, use the existing
    module and reconfigure its app before the test database is accessed.
    """
    if "app" in sys.modules:
        return sys.modules["app"]

    try:
        return importlib.import_module("app")
    except Exception as exc:
        pytest.fail(f"Unable to import the GateKeeper application: {exc!r}")


def _get_application(app_module):
    """Support the common app factory and module-level app patterns."""
    factory = getattr(app_module, "create_app", None)

    if callable(factory):
        try:
            application = factory("testing")
        except TypeError:
            try:
                application = factory()
            except Exception as exc:
                pytest.fail(f"create_app() failed: {exc!r}")
        except Exception as exc:
            pytest.fail(f"create_app('testing') failed: {exc!r}")

        if not isinstance(application, Flask):
            pytest.fail("create_app() did not return a Flask application.")

        return application

    application = getattr(app_module, "app", None)
    if not isinstance(application, Flask):
        pytest.fail(
            "app.py must expose either create_app() or a Flask instance named app."
        )

    return application


def _load_models():
    try:
        models_module = importlib.import_module("database.models")
        database_module = importlib.import_module("database.database")
    except Exception as exc:
        pytest.fail(f"Unable to import database models/db: {exc!r}")

    required_models = (
        "User",
        "Visitor",
        "Vehicle",
        "Pass",
        "GateLog",
        "Blacklist",
        "Alert",
    )

    models = {}
    for model_name in required_models:
        model = getattr(models_module, model_name, None)
        if model is None:
            pytest.fail(f"database.models is missing {model_name}.")
        models[model_name] = model

    db = getattr(database_module, "db", None)
    if db is None:
        pytest.fail("database.database does not expose db.")

    return db, models


@pytest.fixture(scope="session")
def app_module():
    return _import_application_module()


@pytest.fixture(scope="session")
def application(app_module):
    return _get_application(app_module)


@pytest.fixture(autouse=True)
def application_context(application):
    with application.app_context():
        yield


@pytest.fixture(scope="session")
def db_and_models(application):
    db, models = _load_models()

    database_path = TEST_ROOT / ".pytest_db" / f"integration_{uuid.uuid4().hex}.sqlite"
    database_path.parent.mkdir(parents=True, exist_ok=True)
    database_uri = f"sqlite:///{database_path.as_posix()}"

    # Reconfigure before the test engine is first used. This is a separate
    # file from the application's configured/default database.
    application.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False,
        WTF_CSRF_CHECK_DEFAULT=False,
        SECRET_KEY="gatekeeper-integration-test-secret",
        SQLALCHEMY_DATABASE_URI=database_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        LOGIN_DISABLED=False,
    )

    with application.app_context():
        try:
            db.session.remove()
            db.engine.dispose()
        except Exception:
            # No session/engine may have been initialized yet.
            pass

        application.extensions.pop("sqlalchemy", None)
        db.init_app(application)

        try:
            db.create_all()
        except Exception as exc:
            pytest.fail(
                "Unable to initialize schema in the temporary test database. "
                f"Check model relationships and app database configuration: {exc!r}"
            )

        inspector = sqlalchemy_inspect(db.engine)
        actual_tables = set(inspector.get_table_names())
        expected_tables = {
            model.__table__.name for model in models.values()
            if hasattr(model, "__table__")
        }

        missing = expected_tables - actual_tables
        if missing:
            pytest.fail(
                "The temporary SQLite database is missing model tables: "
                + ", ".join(sorted(missing))
            )

    yield db, models, database_path

    with application.app_context():
        db.session.remove()
        db.drop_all()
        db.engine.dispose()

    try:
        if database_path.exists():
            database_path.unlink()
    except OSError:
        pass


@pytest.fixture()
def client(application, db_and_models):
    db, _models, _database_path = db_and_models

    with application.app_context():
        # Clear rows in reverse dependency order for test isolation.
        _clear_database(db)
        with application.test_client() as test_client:
            yield test_client


def _clear_database(db):
    """Delete existing test rows without dropping the schema."""
    try:
        tables = list(reversed(db.metadata.sorted_tables))
        with db.engine.begin() as connection:
            for table in tables:
                connection.execute(table.delete())
    except SQLAlchemyError:
        db.session.rollback()
        raise


# ---------------------------------------------------------------------------
# SQLAlchemy helpers
# ---------------------------------------------------------------------------

def _columns(model):
    return {
        column.key: column
        for column in sqlalchemy_inspect(model).columns
    }


def _column_names(model):
    return set(_columns(model))


def _first_column(model, candidates):
    mapped = _columns(model)
    for name in candidates:
        if name in mapped:
            return name
    return None


def _required_columns(model):
    """Return required, non-primary-key fields without server defaults."""
    mapper = sqlalchemy_inspect(model)
    result = []

    for column in mapper.columns:
        if column.primary_key:
            continue
        if column.nullable:
            continue
        if column.default is not None or column.server_default is not None:
            continue
        if column.autoincrement is True:
            continue
        result.append(column)

    return result


def _sample_value(column, index=1):
    """Produce a deterministic value suitable for a required mapped column."""
    name = column.key.lower()
    type_name = column.type.__class__.__name__.lower()

    if "password" in name:
        return generate_password_hash("GateKeeper-Test-Pass-123!")

    if "role" in name:
        return "admin"

    if "email" in name:
        return f"qa_{index}_{uuid.uuid4().hex[:8]}@example.test"

    if "phone" in name or "mobile" in name:
        return f"98765{index:05d}"[-10:]

    if "vehicle" in name and ("number" in name or "plate" in name):
        return f"UP14QA{index:04d}"

    if "number" in name and ("pass" in name or "permit" in name):
        return f"PASS-QA-{index:04d}"

    if "qr" in name and "token" in name:
        return f"TEST-QR-{uuid.uuid4().hex}"

    if "name" in name:
        return f"QA Test {column.key.title()} {index}"

    if "gate" in name:
        return "Main Gate"

    if "action" in name:
        return "entry"

    if "status" in name:
        return "active"

    if "verification_method" in name or name == "method":
        return "MANUAL"

    if "severity" in name or "priority" in name:
        return "medium"

    if "description" in name or "reason" in name or "message" in name:
        return "Integration test record"

    if "address" in name:
        return "QA Test Address"

    if "company" in name or "organization" in name:
        return "QA Test Organization"

    if "purpose" in name:
        return "Integration testing"

    if "confidence" in name:
        return 0.99

    if "count" in name or "quantity" in name:
        return 1

    if "is_" in name or name.startswith("has_") or type_name == "boolean":
        return False

    if "datetime" in type_name or "timestamp" in type_name:
        return datetime.utcnow()

    if type_name == "date":
        return date.today()

    if "integer" in type_name:
        return 1

    if "float" in type_name or "numeric" in type_name or "decimal" in type_name:
        return 1.0

    if "string" in type_name or "text" in type_name or "enum" in type_name:
        return f"QA-{column.key}-{index}"

    if "binary" in type_name:
        return b"qa"

    # Last-resort string for an unknown required type; the database insert
    # will expose an incompatible schema rather than silently skipping it.
    return f"QA-{column.key}-{index}"


def _model_payload(model, overrides=None, index=1):
    """Build model kwargs from the real mapped schema."""
    overrides = dict(overrides or {})
    known = _column_names(model)
    payload = {}

    for column in _required_columns(model):
        payload[column.key] = _sample_value(column, index=index)

    for key, value in overrides.items():
        if key in known:
            payload[key] = value

    return payload


def _new_model_record(db, model, overrides=None, index=1):
    payload = _model_payload(model, overrides=overrides, index=index)
    try:
        record = model(**payload)
        db.session.add(record)
        db.session.flush()
        return record
    except Exception:
        db.session.rollback()
        raise


def _record_id(record):
    for name in ("id", "user_id", "visitor_id", "vehicle_id", "pass_id"):
        if hasattr(record, name):
            value = getattr(record, name)
            if value is not None:
                return value

    mapper = sqlalchemy_inspect(record.__class__)
    if mapper.primary_key:
        return getattr(record, mapper.primary_key[0].key)

    return None


def _commit_record(db, record):
    db.session.add(record)
    db.session.commit()
    return record


# ---------------------------------------------------------------------------
# Route discovery and request helpers
# ---------------------------------------------------------------------------

def _route_map(application):
    return [
        {
            "rule": rule.rule,
            "endpoint": rule.endpoint,
            "methods": set(rule.methods or ()),
        }
        for rule in application.url_map.iter_rules()
    ]


def _find_route(application, candidates, method="GET", required=True):
    """Find a matching existing route by endpoint or path."""
    routes = _route_map(application)
    method = method.upper()

    for candidate in candidates:
        for route in routes:
            if method not in route["methods"]:
                continue

            if route["endpoint"] == candidate:
                return route["rule"]

            if route["endpoint"].endswith("." + candidate):
                return route["rule"]

            if route["rule"].rstrip("/") == candidate.rstrip("/"):
                return route["rule"]

    if required:
        pytest.fail(
            f"Required {method} route not found. Candidates: {candidates}. "
            f"Registered routes: "
            f"{[(r['rule'], r['endpoint'], sorted(r['methods'])) for r in routes]}"
        )

    return None


def _find_route_containing(application, fragments, method="GET", required=True):
    routes = _route_map(application)
    method = method.upper()

    for route in routes:
        if method not in route["methods"]:
            continue

        text = (route["rule"] + " " + route["endpoint"]).lower()
        if all(fragment.lower() in text for fragment in fragments):
            return route["rule"]

    if required:
        pytest.fail(
            f"Required route containing {fragments} was not found for {method}."
        )

    return None


def _login_path(application):
    return _find_route(
        application,
        (
            "auth.login",
            "login",
            "/auth/login",
            "/login",
        ),
        method="GET",
    )


def _post_login(client, application, username, password):
    """Submit common login field variants to the actual login endpoint."""
    path = _login_path(application)

    payloads = [
        {"username": username, "password": password},
        {"email": username, "password": password},
        {"user_name": username, "password": password},
    ]

    last_response = None
    for payload in payloads:
        last_response = client.post(
            path,
            data=payload,
            follow_redirects=False,
        )

        if last_response.status_code in (301, 302, 303, 307, 308):
            return last_response

        if last_response.status_code == 200:
            # A 200 may be either successful login or a form re-render.
            location = last_response.headers.get("Location", "")
            if location:
                return last_response

    return last_response


def _logout(client, application):
    path = _find_route(
        application,
        ("auth.logout", "logout", "/auth/logout", "/logout"),
        method="GET",
        required=False,
    )
    if path:
        client.get(path, follow_redirects=False)


def _create_user(db, User, role, username, password):
    columns = _column_names(User)

    username_field = _first_column(
        User,
        ("username", "user_name", "email", "login", "login_id"),
    )
    password_field = _first_column(
        User,
        ("password_hash", "password", "hashed_password", "password_digest"),
    )
    role_field = _first_column(User, ("role", "user_role", "account_type"))

    if not username_field:
        pytest.fail("User model has no supported username/email field.")
    if not password_field:
        pytest.fail("User model has no password/hash field.")
    if not role_field:
        pytest.fail("User model has no role field.")

    overrides = {
        username_field: username,
        password_field: generate_password_hash(password),
        role_field: role,
    }

    active_field = _first_column(User, ("is_active", "active", "enabled"))
    if active_field:
        overrides[active_field] = True

    verified_field = _first_column(
        User,
        ("is_verified", "email_verified", "verified"),
    )
    if verified_field:
        overrides[verified_field] = True

    user = _new_model_record(db, User, overrides=overrides)
    _commit_record(db, user)

    stored_hash = getattr(user, password_field)
    assert stored_hash != password
    assert check_password_hash(stored_hash, password)

    return user


@pytest.fixture()
def users(application, db_and_models):
    db, models, _ = db_and_models
    suffix = uuid.uuid4().hex[:8]
    admin_username = f"admin_{suffix}@example.test"
    guard_username = f"guard_{suffix}@example.test"
    password = "GateKeeper-Test-Pass-123!"

    with application.app_context():
        admin = _create_user(
            db, models["User"], "admin", admin_username, password
        )
        guard = _create_user(
            db, models["User"], "guard", guard_username, password
        )

        return {
            "admin": admin,
            "guard": guard,
            "admin_username": admin_username,
            "guard_username": guard_username,
            "password": password,
        }


def _login_as(client, application, users, role):
    username = users[f"{role}_username"]
    password = users["password"]

    response = _post_login(client, application, username, password)

    # Accept a redirect after successful login, or a successful page response
    # if the application renders its dashboard without redirecting.
    assert response is not None
    assert response.status_code in (200, 301, 302, 303, 307, 308), (
        f"{role} login returned HTTP {response.status_code}"
    )

    return response


def _json_or_empty(response):
    try:
        return response.get_json(silent=True) or {}
    except Exception:
        return {}


def _find_json_route(application, fragments, method="POST", required=True):
    return _find_route_containing(
        application,
        fragments,
        method=method,
        required=required,
    )


def _request_payload_for_model(model, overrides=None):
    """Construct a request payload using known model field names."""
    payload = {}
    for column in _required_columns(model):
        payload[column.key] = _sample_value(column)

    payload.update(overrides or {})
    return payload


# ---------------------------------------------------------------------------
# Core application and schema tests
# ---------------------------------------------------------------------------

def test_app_initializes(application):
    assert isinstance(application, Flask)
    assert application.config["TESTING"] is True
    assert application.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///")


def test_sqlite_tables_initialize(application, db_and_models):
    db, models, database_path = db_and_models

    assert database_path.exists()

    with application.app_context():
        inspector = sqlalchemy_inspect(db.engine)
        actual_tables = set(inspector.get_table_names())

    for model_name, model in models.items():
        assert model.__table__.name in actual_tables, (
            f"Missing table for {model_name}: {model.__table__.name}"
        )


def test_login_page_responds(client, application):
    response = client.get(_login_path(application))
    assert response.status_code == 200
    assert response.data


# ---------------------------------------------------------------------------
# Authentication tests
# ---------------------------------------------------------------------------

def test_valid_admin_login(client, application, users):
    response = _login_as(client, application, users, "admin")

    assert response.status_code in (200, 301, 302, 303, 307, 308)

    dashboard_path = _find_route(
        application,
        ("admin.dashboard", "dashboard", "/admin/dashboard"),
        method="GET",
    )
    dashboard_response = client.get(dashboard_path)
    assert dashboard_response.status_code == 200


def test_valid_guard_login(client, application, users):
    response = _login_as(client, application, users, "guard")

    assert response.status_code in (200, 301, 302, 303, 307, 308)


def test_admin_can_configure_guard_access(client, application, users, db_and_models):
    db, models, _ = db_and_models
    _login_as(client, application, users, "admin")
    User = models["User"]
    user_list = _find_route(
        application,
        ("admin.users",),
        method="GET",
    )
    assert client.get(user_list).status_code == 200

    start = datetime.now(timezone.utc) - timedelta(minutes=5)
    end = datetime.now(timezone.utc) + timedelta(days=1)
    email = f"configured_guard_{uuid.uuid4().hex[:8]}@example.test"

    add_path = _find_route(
        application,
        ("admin.add_user",),
        method="POST",
    )
    response = client.post(
        add_path,
        data={
            "name": "Configured Guard",
            "email": email,
            "password": "GateKeeper-Guard-Password-123!",
            "role": "guard",
            "assigned_gate": "North Gate",
            "permissions": ["qr_scanning", "entry_recording"],
            "valid_from": start.strftime("%Y-%m-%dT%H:%M"),
            "valid_until": end.strftime("%Y-%m-%dT%H:%M"),
            "max_scans": "4",
            "is_active": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code in (302, 303)

    guard = User.query.filter_by(email=email).one()
    assert guard.assigned_gate == "North Gate"
    assert guard.has_permission("qr_scanning")
    assert guard.has_permission("entry_recording")
    assert not guard.has_permission("reports")
    assert guard.valid_from is not None
    assert guard.valid_until is not None
    assert guard.max_scans == 4
    assert guard.is_active

    edit_template = _find_route(
        application,
        ("admin.edit_user",),
        method="POST",
    )
    edit_path = edit_template.replace("<int:user_id>", str(guard.id))
    response = client.post(
        edit_path,
        data={
            "name": guard.name,
            "email": guard.email,
            "role": "guard",
            "assigned_gate": "East Gate",
            "permissions": ["exit_recording"],
            "valid_from": "",
            "valid_until": "",
            "max_scans": "",
            "is_active": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code in (302, 303)
    db.session.refresh(guard)
    assert guard.assigned_gate == "East Gate"
    assert guard.has_permission("exit_recording")
    assert not guard.has_permission("qr_scanning")
    assert guard.valid_from is None
    assert guard.valid_until is None
    assert guard.max_scans is None


def test_guard_qr_page_uses_server_verification(client, application, users):
    _login_as(client, application, users, "guard")
    scan_page = _find_route(
        application,
        ("guard.scan",),
        method="GET",
    )
    response = client.get(scan_page)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "BarcodeDetector" in html
    assert "/api/verify-qr" in html
    assert "/api/verify-pass" in html
    assert "/guard/entry" in html

    guard_dashboard = _find_route(
        application,
        ("guard.dashboard", "/guard/dashboard"),
        method="GET",
    )
    dashboard_response = client.get(guard_dashboard)
    assert dashboard_response.status_code == 200


def test_wrong_password_is_rejected(client, application, users):
    path = _login_path(application)

    response = client.post(
        path,
        data={
            "username": users["admin_username"],
            "email": users["admin_username"],
            "password": "Definitely-Wrong-Password",
        },
        follow_redirects=False,
    )

    assert response.status_code in (200, 400, 401, 403, 422)
    assert response.status_code not in (301, 302, 303, 307, 308), (
        "Wrong-password login unexpectedly redirected as if successful."
    )

    admin_dashboard = _find_route(
        application,
        ("admin.dashboard", "dashboard", "/admin/dashboard"),
        method="GET",
    )
    dashboard_response = client.get(admin_dashboard)
    assert dashboard_response.status_code in (302, 401, 403)


def test_unauthorized_dashboard_access_rejected(client, application):
    admin_dashboard = _find_route(
        application,
        ("admin.dashboard", "dashboard", "/admin/dashboard"),
        method="GET",
    )
    response = client.get(admin_dashboard, follow_redirects=False)

    assert response.status_code in (302, 401, 403)


def test_admin_dashboard_responds(client, application, users):
    _login_as(client, application, users, "admin")

    dashboard = _find_route(
        application,
        ("admin.dashboard", "dashboard", "/admin/dashboard"),
        method="GET",
    )
    response = client.get(dashboard)

    assert response.status_code == 200
    assert response.data


def test_guard_dashboard_responds(client, application, users):
    _login_as(client, application, users, "guard")

    dashboard = _find_route(
        application,
        ("guard.dashboard", "/guard/dashboard"),
        method="GET",
    )
    response = client.get(dashboard)

    assert response.status_code == 200
    assert response.data


# ---------------------------------------------------------------------------
# Visitor, vehicle, and pass integration tests
# ---------------------------------------------------------------------------

def test_visitor_registration(client, application, users, db_and_models):
    db, models, _ = db_and_models
    _login_as(client, application, users, "admin")

    Visitor = models["Visitor"]
    columns = _column_names(Visitor)

    visitor_name_field = _first_column(
        Visitor, ("name", "full_name", "visitor_name")
    )
    assert visitor_name_field, "Visitor model needs a name field."

    email_field = _first_column(Visitor, ("email", "visitor_email"))
    phone_field = _first_column(Visitor, ("phone", "phone_number", "mobile"))
    payload = _request_payload_for_model(
        Visitor,
        overrides={
            visitor_name_field: f"QA Visitor {uuid.uuid4().hex[:8]}",
        },
    )

    if email_field:
        payload[email_field] = f"visitor_{uuid.uuid4().hex[:8]}@example.test"
    if phone_field:
        payload[phone_field] = f"98765{uuid.uuid4().int % 100000:05d}"

    path = _find_route(
        application,
        (
            "visitors.create_visitor",
            "visitors.add_visitor",
            "visitors.index",
            "/visitors",
            "/visitors/add",
            "/visitors/create",
        ),
        method="POST",
    )

    before = db.session.query(Visitor).count()
    response = client.post(path, data=payload, follow_redirects=False)

    assert response.status_code in (200, 201, 302, 303)
    db.session.expire_all()
    after = db.session.query(Visitor).count()

    assert after > before, (
        "Visitor registration request succeeded but no visitor row was persisted."
    )


def test_visitor_photo_route_is_confined_to_upload_folder(
    client,
    application,
    users,
    db_and_models,
    tmp_path,
    monkeypatch,
):
    _login_as(client, application, users, "guard")
    db, models, _ = db_and_models
    Visitor = models["Visitor"]
    monkeypatch.setitem(
        application.config,
        "VISITOR_UPLOAD_FOLDER",
        str(tmp_path),
    )

    visitor = Visitor(
        name="Photo Route Visitor",
        phone="9876543210",
        purpose="Photo delivery test",
        photo="visitor.png",
    )
    db.session.add(visitor)
    db.session.commit()
    (tmp_path / "visitor.png").write_bytes(b"test image")

    response = client.get(f"/visitors/{visitor.id}/photo")
    assert response.status_code == 200
    assert response.mimetype == "image/png"

    visitor.photo = "../outside.png"
    db.session.commit()
    response = client.get(f"/visitors/{visitor.id}/photo")
    assert response.status_code == 404


def test_vehicle_registration(client, application, users, db_and_models):
    db, models, _ = db_and_models
    _login_as(client, application, users, "admin")

    Vehicle = models["Vehicle"]
    plate_field = _first_column(
        Vehicle,
        ("vehicle_number", "registration_number", "plate_number", "number_plate"),
    )
    assert plate_field, "Vehicle model needs a registration/plate number field."

    plate = f"UP14QA{uuid.uuid4().hex[:4].upper()}"
    payload = _request_payload_for_model(
        Vehicle,
        overrides={plate_field: plate},
    )

    path = _find_route(
        application,
        (
            "vehicles.create_vehicle",
            "vehicles.add_vehicle",
            "vehicles.index",
            "/vehicles",
            "/vehicles/add",
            "/vehicles/create",
        ),
        method="POST",
    )

    before = db.session.query(Vehicle).count()
    response = client.post(path, data=payload, follow_redirects=False)

    assert response.status_code in (200, 201, 302, 303)
    db.session.expire_all()

    saved = db.session.query(Vehicle).filter(
        getattr(Vehicle, plate_field) == plate
    ).first()

    assert saved is not None, (
        "Vehicle registration returned an accepted response but the plate "
        "was not found in the database."
    )
    assert db.session.query(Vehicle).count() >= before + 1


def test_pass_creation(client, application, users, db_and_models):
    db, models, _ = db_and_models
    _login_as(client, application, users, "admin")

    PassModel = models["Pass"]
    Visitor = models["Visitor"]
    pass_number_field = _first_column(
        PassModel, ("pass_number", "number", "pass_code", "code")
    )
    assert pass_number_field, "Pass model needs a pass number/code field."

    pass_number = f"QA-PASS-{uuid.uuid4().hex[:10].upper()}"
    visitor = Visitor(
        name=f"QA Pass Visitor {uuid.uuid4().hex[:8]}",
        phone=f"98765{uuid.uuid4().int % 100000:05d}",
        email=None,
        purpose="Integration testing",
    )
    db.session.add(visitor)
    db.session.commit()

    now = datetime.now(timezone.utc)
    payload = _request_payload_for_model(
        PassModel,
        overrides={
            pass_number_field: pass_number,
            "visitor_id": visitor.id,
            "valid_from": (now - timedelta(minutes=5)).isoformat(),
            "valid_until": (now + timedelta(days=1)).isoformat(),
        },
    )

    path = _find_route(
        application,
        (
            "passes.create_pass",
            "passes.add_pass",
            "passes.index",
            "/passes",
            "/passes/create",
            "/passes/add",
        ),
        method="POST",
    )

    before = db.session.query(PassModel).count()
    response = client.post(path, data=payload, follow_redirects=True)

    assert response.status_code in (200, 201, 302, 303)

    db.session.expire_all()
    saved = db.session.query(PassModel).filter(
        getattr(PassModel, pass_number_field) == pass_number
    ).first()

    assert saved is not None, (
        "Pass creation returned an accepted response but no matching pass "
        f"was persisted. Saved numbers: "
        f"{[item.pass_number for item in PassModel.query.all()]}; "
        f"submitted fields: {payload!r}"
    )
    assert db.session.query(PassModel).count() >= before + 1


# ---------------------------------------------------------------------------
# Security verification tests
# ---------------------------------------------------------------------------

def test_invalid_qr_is_denied(client, application, users):
    _login_as(client, application, users, "guard")

    path = _find_json_route(
        application,
        ("verify-qr",),
        method="POST",
    )

    response = client.post(
        path,
        json={"qr_payload": "INVALID-QA-QR-NOT-A-REAL-PASS"},
    )

    assert response.status_code in (200, 400, 401, 403, 422)
    data = _json_or_empty(response)

    if response.is_json and "decision" in data:
        assert data["decision"] in ("DENY", "REVIEW_REQUIRED", None)
        assert data["decision"] != "ALLOW"
    else:
        # Existing HTML-based verification endpoints must still reject the
        # invalid payload instead of treating it as authorized.
        assert response.status_code in (400, 401, 403, 422)


def test_qr_verification_and_confirmed_entry_are_server_enforced(
    client,
    application,
    users,
    db_and_models,
):
    from services.pass_service import create_pass
    from services.qr_service import build_qr_payload

    db, models, _ = db_and_models
    Visitor = models["Visitor"]
    PassModel = models["Pass"]
    GateLog = models["GateLog"]
    visitor = Visitor(
        name="QR Entry Visitor",
        phone="9876543210",
        purpose="QR entry test",
    )
    db.session.add(visitor)
    db.session.commit()

    now = datetime.now(timezone.utc)
    created = create_pass(
        visitor_id=visitor.id,
        valid_from=now - timedelta(minutes=5),
        valid_until=now + timedelta(days=1),
        gate="Main Gate",
        entry_limit=1,
    )
    assert created["success"]
    gate_pass = db.session.get(PassModel, created["pass_id"])
    assert gate_pass is not None
    qr_payload = build_qr_payload(gate_pass.qr_code)

    _login_as(client, application, users, "guard")
    verification = client.post(
        "/api/verify-qr",
        json={"qr_payload": qr_payload},
    )
    assert verification.status_code == 200
    assert verification.get_json()["decision"] == "ALLOW", verification.get_json()

    assert client.get("/guard/entry").status_code == 200
    with client.session_transaction() as session_data:
        submission_token = session_data["guard_entry_submission_token"]

    response = client.post(
        "/guard/entry",
        data={
            "verification_method": "QR",
            "qr_payload": qr_payload,
            "gate": "Main Gate",
            "confirm_entry": "1",
            "submission_token": submission_token,
        },
    )
    assert response.status_code == 200

    db.session.refresh(gate_pass)
    assert gate_pass.entries_used == 1
    log = GateLog.query.filter_by(pass_id=gate_pass.id).first()
    assert log is not None
    assert str(log.action).lower() == "entry"
    assert log.user_id == users["guard"].id


def test_expired_pass_is_denied(client, application, users, db_and_models):
    db, models, _ = db_and_models
    _login_as(client, application, users, "guard")

    PassModel = models["Pass"]
    columns = _column_names(PassModel)

    pass_number_field = _first_column(
        PassModel, ("pass_number", "number", "pass_code", "code")
    )
    expiry_field = _first_column(
        PassModel,
        ("expiry_date", "expires_at", "valid_until", "end_date", "expiry"),
    )

    assert pass_number_field, "Pass model needs a pass number/code field."
    assert expiry_field, "Pass model needs an expiry field to test expiration."

    expired_number = f"QA-EXPIRED-{uuid.uuid4().hex[:8]}"
    expiry_column = _columns(PassModel)[expiry_field]
    expiry_type = expiry_column.type.__class__.__name__.lower()
    expired_value = (
        datetime.utcnow() - timedelta(days=3)
        if "datetime" in expiry_type or "timestamp" in expiry_type
        else date.today() - timedelta(days=3)
    )

    overrides = {
        pass_number_field: expired_number,
        expiry_field: expired_value,
    }

    status_field = _first_column(PassModel, ("status", "state"))
    if status_field:
        overrides[status_field] = "expired"

    pass_record = _new_model_record(db, PassModel, overrides=overrides)
    _commit_record(db, pass_record)

    # Try the application's real pass verification endpoint first.
    path = _find_json_route(
        application,
        ("verify-pass",),
        method="POST",
    )
    response = client.post(path, json={"pass_number": expired_number})

    assert response.status_code in (200, 400, 401, 403, 422)
    result = _json_or_empty(response)

    if "decision" in result:
        assert result["decision"] != "ALLOW"
        assert result["decision"] in ("DENY", "REVIEW_REQUIRED", None)
    else:
        assert response.status_code in (400, 401, 403, 422)


def test_blacklisted_vehicle_is_denied(
    client, application, users, db_and_models
):
    db, models, _ = db_and_models
    _login_as(client, application, users, "guard")

    Vehicle = models["Vehicle"]
    Blacklist = models["Blacklist"]

    plate_field = _first_column(
        Vehicle,
        ("vehicle_number", "registration_number", "plate_number", "number_plate"),
    )
    assert plate_field, "Vehicle model needs a plate-number field."

    plate = f"UP14BL{uuid.uuid4().hex[:4].upper()}"

    vehicle = _new_model_record(
        db,
        Vehicle,
        overrides={plate_field: plate},
    )
    _commit_record(db, vehicle)

    blacklist_columns = _column_names(Blacklist)
    blacklist_plate_field = _first_column(
        Blacklist,
        ("vehicle_number", "registration_number", "plate_number", "number_plate"),
    )
    blacklist_vehicle_id = _first_column(
        Blacklist, ("vehicle_id", "vehicle_ref_id")
    )

    overrides = {}
    if blacklist_plate_field:
        overrides[blacklist_plate_field] = plate
    elif blacklist_vehicle_id:
        overrides[blacklist_vehicle_id] = _record_id(vehicle)
    else:
        pytest.fail(
            "Blacklist model must identify a vehicle by number or vehicle ID."
        )

    reason_field = _first_column(Blacklist, ("reason", "description", "notes"))
    if reason_field:
        overrides[reason_field] = "Integration test blacklist"

    status_field = _first_column(Blacklist, ("status", "is_active", "active"))
    if status_field:
        overrides[status_field] = True if "is_active" in status_field or status_field == "active" else "active"

    blacklist_record = _new_model_record(
        db,
        Blacklist,
        overrides=overrides,
    )
    _commit_record(db, blacklist_record)

    path = _find_json_route(
        application,
        ("verify-vehicle",),
        method="POST",
    )
    response = client.post(path, json={"vehicle_number": plate})

    assert response.status_code in (200, 400, 401, 403, 422)
    result = _json_or_empty(response)

    if "decision" in result:
        assert result["decision"] != "ALLOW"
        assert result["decision"] in ("DENY", "REVIEW_REQUIRED", None)
    else:
        assert response.status_code in (400, 401, 403, 422)


# ---------------------------------------------------------------------------
# Gate logs and alert persistence
# ---------------------------------------------------------------------------

def test_entry_log_persisted(db_and_models):
    db, models, _ = db_and_models
    GateLog = models["GateLog"]

    columns = _column_names(GateLog)
    action_field = _first_column(GateLog, ("action", "event", "event_type"))
    assert action_field, "GateLog model needs an action/event field."

    before = db.session.query(GateLog).count()
    overrides = {action_field: "entry"}

    entry_time_field = _first_column(GateLog, ("entry_time", "created", "created_at"))
    if entry_time_field:
        overrides[entry_time_field] = datetime.utcnow()

    status_field = _first_column(GateLog, ("status", "state"))
    if status_field:
        overrides[status_field] = "allowed"

    log = _new_model_record(db, GateLog, overrides=overrides)
    _commit_record(db, log)

    db.session.expire_all()
    saved = db.session.get(GateLog, _record_id(log))

    assert saved is not None
    assert str(getattr(saved, action_field)).lower() == "entry"
    assert db.session.query(GateLog).count() == before + 1


def test_exit_log_persisted(db_and_models):
    db, models, _ = db_and_models
    GateLog = models["GateLog"]

    action_field = _first_column(GateLog, ("action", "event", "event_type"))
    assert action_field, "GateLog model needs an action/event field."

    before = db.session.query(GateLog).count()
    overrides = {action_field: "exit"}

    exit_time_field = _first_column(GateLog, ("exit_time",))
    if exit_time_field:
        overrides[exit_time_field] = datetime.utcnow()

    created_field = _first_column(GateLog, ("created", "created_at"))
    if created_field and created_field != exit_time_field:
        overrides[created_field] = datetime.utcnow()

    log = _new_model_record(db, GateLog, overrides=overrides)
    _commit_record(db, log)

    db.session.expire_all()
    saved = db.session.get(GateLog, _record_id(log))

    assert saved is not None
    assert str(getattr(saved, action_field)).lower() == "exit"
    assert db.session.query(GateLog).count() == before + 1


def test_security_alert_persisted(db_and_models):
    db, models, _ = db_and_models
    Alert = models["Alert"]

    before = db.session.query(Alert).count()
    title_field = _first_column(Alert, ("title", "name", "alert_type"))
    message_field = _first_column(Alert, ("message", "description", "details"))
    severity_field = _first_column(Alert, ("severity", "level", "priority"))

    overrides = {}
    if title_field:
        overrides[title_field] = f"QA Security Alert {uuid.uuid4().hex[:8]}"
    if message_field:
        overrides[message_field] = "Integration test security alert"
    if severity_field:
        overrides[severity_field] = "high"

    alert = _new_model_record(db, Alert, overrides=overrides)
    _commit_record(db, alert)

    db.session.expire_all()
    saved = db.session.get(Alert, _record_id(alert))

    assert saved is not None
    assert db.session.query(Alert).count() == before + 1

    if message_field:
        assert getattr(saved, message_field) == "Integration test security alert"


# ---------------------------------------------------------------------------
# Reporting and role enforcement
# ---------------------------------------------------------------------------

def test_report_export_returns_file(client, application, users):
    _login_as(client, application, users, "admin")

    export_path = _find_route(
        application,
        (
            "reports.export_report",
            "export_report",
            "/reports/export",
        ),
        method="GET",
    )

    # Try a documented supported export query first.
    response = client.get(
        export_path,
        query_string={"type": "gate_logs", "format": "csv"},
        follow_redirects=False,
    )

    assert response.status_code == 200, (
        f"Report export failed with HTTP {response.status_code}: "
        f"{response.get_data(as_text=True)[:300]}"
    )
    assert response.data
    assert (
        "attachment" in response.headers.get("Content-Disposition", "").lower()
    ), "Report response is not marked as a downloadable attachment."
    assert response.mimetype in (
        "text/csv",
        "application/octet-stream",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def test_guards_cannot_perform_admin_only_actions(
    client, application, users
):
    _login_as(client, application, users, "guard")

    admin_dashboard = _find_route(
        application,
        ("admin.dashboard", "dashboard", "/admin/dashboard"),
        method="GET",
    )
    response = client.get(admin_dashboard, follow_redirects=False)
    assert response.status_code in (302, 401, 403)

    report_path = _find_route(
        application,
        ("reports.index", "/reports/"),
        method="GET",
    )
    response = client.get(report_path, follow_redirects=False)
    assert response.status_code in (302, 401, 403)

    export_path = _find_route(
        application,
        ("reports.export_report", "export_report", "/reports/export"),
        method="GET",
    )
    response = client.get(
        export_path,
        query_string={"type": "visitors", "format": "csv"},
        follow_redirects=False,
    )
    assert response.status_code in (302, 401, 403)


# ---------------------------------------------------------------------------
# Additional integration invariants
# ---------------------------------------------------------------------------

def test_api_requires_authentication(client, application):
    """API endpoints must not disclose verification results to anonymous users."""
    route = _find_json_route(
        application,
        ("verify-qr",),
        method="POST",
    )

    with application.test_client() as anonymous_client:
        response = anonymous_client.post(
            route,
            json={"qr_payload": "anonymous-test-payload"},
        )
    assert response.status_code in (302, 401, 403)


def test_report_chart_data_is_admin_only(client, application, users):
    _login_as(client, application, users, "guard")

    route = _find_route(
        application,
        (
            "reports.chart_data",
            "chart_data",
            "/reports/chart-data",
        ),
        method="GET",
    )
    response = client.get(route, follow_redirects=False)

    assert response.status_code in (302, 401, 403)


def test_model_password_is_stored_as_hash(db_and_models):
    db, models, _ = db_and_models
    User = models["User"]

    username_field = _first_column(
        User, ("username", "user_name", "email", "login", "login_id")
    )
    password_field = _first_column(
        User, ("password_hash", "password", "hashed_password", "password_digest")
    )

    assert username_field
    assert password_field

    username = f"hashcheck_{uuid.uuid4().hex[:8]}@example.test"
    raw_password = "GateKeeper-Hash-Test-456!"
    user = _create_user(
        db,
        User,
        "admin",
        username,
        raw_password,
    )

    stored_value = getattr(user, password_field)
    assert stored_value != raw_password
    assert check_password_hash(stored_value, raw_password)
    assert not check_password_hash(stored_value, "incorrect-password")


def test_unknown_report_type_is_rejected(client, application, users):
    _login_as(client, application, users, "admin")

    route = _find_route(
        application,
        ("reports.export_report", "export_report", "/reports/export"),
        method="GET",
    )
    response = client.get(
        route,
        query_string={"type": "not-a-real-report", "format": "csv"},
    )

    assert response.status_code == 400
    payload = _json_or_empty(response)
    assert payload.get("success") is False


def test_invalid_report_date_is_rejected(client, application, users):
    _login_as(client, application, users, "admin")

    route = _find_route(
        application,
        ("reports.export_report", "export_report", "/reports/export"),
        method="GET",
    )
    response = client.get(
        route,
        query_string={
            "type": "gate_logs",
            "format": "csv",
            "start_date": "not-a-date",
        },
    )

    assert response.status_code == 400
    payload = _json_or_empty(response)
    assert payload.get("success") is False