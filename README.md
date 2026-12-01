# GateKeeper AI

A Flask and SQLite gate-management application for visitor and vehicle
registration, gate passes, guard verification, entry/exit logs, alerts, and
reports.

## Setup

Use a Python version supported by the pinned packages in `requirements.txt`.
From the project directory on Windows:

```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Create a `.env` file before deployment. At minimum, configure a stable,
private Flask secret:

```dotenv
SECRET_KEY=replace-with-a-long-random-secret
```

Optional configuration:

| Variable | Purpose | Default |
| --- | --- | --- |
| `SQLALCHEMY_DATABASE_URI` | SQLAlchemy database URI | `sqlite:///database/gatekeeper.db` |
| `DEFAULT_GATE` | Fallback gate name | `Main Gate` |
| `ANPR_MIN_CONFIDENCE` | Minimum ANPR confidence | `0.65` |
| `CAMERA_DEVICE_INDEX` | Local camera device index for camera integrations | `0` |
| `CAMERA_RTSP_URL` | Optional camera stream URL for integrations | unset |

Keep `.env` and production secrets out of source control. Configure
`SECRET_KEY` explicitly in production; the development fallback is
ephemeral and invalidates browser sessions when the process restarts.

## Database and administrator setup

The application uses SQLite by default and preserves the existing
`database/gatekeeper.db` file. On startup it creates missing tables and applies
only additive compatibility columns; it does not rebuild or clear existing
tables. Back up the database before deploying schema changes.

Create the first administrator interactively (no default credentials are
created):

```powershell
flask --app app:create_app create-admin
```

The command prompts for the administrator name, email, and a password of at
least 12 characters. Create additional administrators and guards from the
admin user-management page. Guard access can be limited by gate, permission,
account validity window, and QR scan allowance.

## Run

```powershell
flask --app app run
```

Open the displayed local URL and sign in with the administrator account.
Browser camera access requires HTTPS or `localhost`. The QR page uses the
browser `BarcodeDetector` API when available; browsers without QR detection
can still verify a pass by entering its pass number manually. Every entry
submission is independently verified by the server before it is logged.

## Verification and ANPR

The QR and manual pass APIs return an authorization decision but do not
themselves record entry. Use the guard entry workflow to confirm entry; it
revalidates the submitted credential and checks the assigned gate before
writing the log.

ANPR verification accepts uploaded images through the API. OpenCV and
EasyOCR are installed from `requirements.txt`; camera access, plate
recognition, and authorization remain subject to the configured hardware,
permissions, and confidence threshold. Detection results alone do not grant
entry.

## Tests

Run the integration suite against its isolated temporary SQLite database:

```powershell
python -m pytest -q tests\test_integration.py
```

The tests do not use or modify the checked-in application database.
