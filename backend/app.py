import base64
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from datetime import datetime, timezone

import bcrypt
from flask import Flask, abort, g, request
from waitress import serve
from werkzeug.exceptions import HTTPException
from webauthn import base64url_to_bytes
from webauthn.helpers import bytes_to_base64url

import ceremonies as wa

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 1 << 20
DB_PATH = os.getenv("DB_PATH", "zerotap.db")
MEMORY_URI = "file:zerotap?mode=memory&cache=shared"


def now_ms():
    return time.time_ns() // 1_000_000


def connect():
    memory = DB_PATH in ("", ":memory:")
    db = sqlite3.connect(MEMORY_URI if memory else DB_PATH, uri=memory)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def database():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_connection(_error):
    if db := g.pop("db", None):
        db.close()


def validate_account(username, password):
    if len(username.encode()) < 3 or not 8 <= len(password) <= 72:
        raise ValueError("Username needs at least 3 bytes and password needs 8 to 72 bytes")


def insert_account(db, username, password):
    user_id = secrets.token_bytes(32)
    db.execute(
        "INSERT INTO users (id, username, display_name, password_hash, created_at) VALUES (?,?,?,?,?)",
        (user_id, username, username, bcrypt.hashpw(password, bcrypt.gensalt()), now_ms()),
    )
    return db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def initialize(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8-sig"))
    seed = os.getenv("SEED_DEMO_USER", "demo:demo-password").strip()
    if seed.lower() not in ("", "off", "none", "-"):
        name, _, secret = seed.partition(":")
        name, password = name.strip(), secret.strip().encode()
        validate_account(name, password)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone():
                insert_account(db, name, password)


@app.errorhandler(HTTPException)
def http_error(error):
    return {"error": error.description}, error.code


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Expected a JSON object")
    return data


def field(data, name):
    value = data.get(name)
    if not isinstance(value, str):
        abort(400, f"Expected a string for {name}")
    return value


def bearer():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        abort(401, "Missing bearer token")
    return header[7:].strip()


def current_user():
    user = database().execute(
        "SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token=? AND s.expires_at>?",
        (bearer(), now_ms()),
    ).fetchone()
    if user is None:
        abort(401, "Invalid or expired session")
    return user


def view(user):
    rows = database().execute(
        "SELECT id,kind,created_at FROM credentials WHERE user_id=? ORDER BY created_at",
        (user["id"],),
    )
    return dict(username=user["username"], displayName=user["display_name"], credentials=[
        dict(id=r["id"], kind=r["kind"], createdAt=datetime.fromtimestamp(
            r["created_at"] / 1000, timezone.utc).isoformat().replace("+00:00", "Z")) for r in rows
    ])


def issue_session(user, method):
    db = database()
    issued = now_ms()
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (issued,))
    db.execute("INSERT INTO sessions (token,user_id,method,issued_at,expires_at) VALUES (?,?,?,?,?)",
               (token, user["id"], method, issued, issued + 86_400_000))
    return dict(token=token, method=method, user=view(user))


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/.well-known/assetlinks.json")
def asset_links():
    return [{"relation": ["delegate_permission/common.handle_all_urls",
                          "delegate_permission/common.get_login_creds"],
             "target": {"namespace": "android_app", "package_name": wa.PACKAGE,
                        "sha256_cert_fingerprints": [c.hex(":").upper() for c in wa.CERTS]}}]


@app.post("/api/signup")
def signup():
    data = body()
    name, password = field(data, "username").strip(), field(data, "password").encode()
    try:
        validate_account(name, password)
        with database() as db:
            return issue_session(insert_account(db, name, password), "password")
    except ValueError as exc:
        abort(400, str(exc))
    except sqlite3.IntegrityError:
        abort(409, "Username already taken")


@app.post("/api/login/password")
def password_login():
    data = body()
    name, password = field(data, "username").strip(), field(data, "password").encode()
    with database() as db:
        user = db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        if user is None or len(password) > 72 or not bcrypt.checkpw(password, user["password_hash"]):
            abort(401, "Invalid username or password")
        return issue_session(user, "password")


@app.get("/api/me")
def me():
    return view(current_user())


@app.post("/api/logout")
def logout():
    with database() as db:
        current_user()
        db.execute("DELETE FROM sessions WHERE token=?", (bearer(),))
    return {"ok": True}


@app.post("/api/restore/revoke")
def revoke():
    with database() as db:
        db.execute("DELETE FROM credentials WHERE user_id=? AND kind='restore'", (current_user()["id"],))
    return {"ok": True}


@app.post("/api/<any(passkey,restore):kind>/<any(register,login):action>/begin")
def begin(kind, action):
    user = current_user() if action == "register" else None
    with database() as db:
        excluded = []
        if user and kind == "passkey":
            excluded = [r["id"] for r in db.execute(
                "SELECT id FROM credentials WHERE user_id=? AND kind='passkey'", (user["id"],))]
        options = wa.begin(kind, user, excluded)
        ceremony_id = secrets.token_urlsafe(24)
        db.execute("DELETE FROM ceremonies WHERE expires_at<=?", (now_ms(),))
        db.execute("INSERT INTO ceremonies (id,kind,user_id,session,expires_at) VALUES (?,?,?,?,?)",
                   (ceremony_id, kind, user["id"] if user else None,
                    json.dumps({"action": action, "challenge": options["challenge"]}), now_ms() + 300_000))
    return {"ceremonyId": ceremony_id, "requestJson": options}


@app.post("/api/<any(passkey,restore):kind>/<any(register,login):action>/finish")
def finish(kind, action):
    user = current_user() if action == "register" else None
    data = body()
    db = database()
    # Commit consumption even if verification subsequently fails.
    with db:
        row = db.execute("DELETE FROM ceremonies WHERE id=? RETURNING *",
                         (field(data, "ceremonyId"),)).fetchone()
    owner = user["id"] if user else None
    if not row or row["kind"] != kind or row["user_id"] != owner or row["expires_at"] <= now_ms():
        abort(400, "Unknown or expired ceremony")
    session = json.loads(row["session"])
    if session.get("action") != action:
        abort(400, "Unexpected ceremony type")
    credential = data.get("credential")
    if not isinstance(credential, dict):
        abort(400, "Expected a credential object")
    challenge = base64url_to_bytes(session["challenge"])
    with db:
        db.execute("BEGIN IMMEDIATE")
        if action == "register":
            return finish_registration(db, current_user(), kind, challenge, credential)
        return finish_login(db, kind, challenge, credential)


def finish_registration(db, user, kind, challenge, credential):
    try:
        result = wa.register(kind, challenge, credential)
    except Exception:
        abort(400, "Credential registration verification failed")
    credential_id = bytes_to_base64url(result.credential_id)
    if db.execute("SELECT 1 FROM credentials WHERE id=?", (credential_id,)).fetchone():
        abort(409, "Credential already registered")
    if kind == "restore":
        db.execute("DELETE FROM credentials WHERE user_id=? AND kind='restore'", (user["id"],))
    record = dict(id=base64.b64encode(result.credential_id).decode(),
                  publicKey=base64.b64encode(result.credential_public_key).decode(),
                  authenticator={"signCount": result.sign_count},
                  flags={"backupEligible": result.credential_device_type == "multi_device"})
    db.execute("INSERT INTO credentials (id,user_id,kind,credential,created_at) VALUES (?,?,?,?,?)",
               (credential_id, user["id"], kind, json.dumps(record), now_ms()))
    return dict(credentialId=credential_id, user=view(user))


def finish_login(db, kind, challenge, credential):
    credential_id = field(credential, "id")
    stored = db.execute("SELECT * FROM credentials WHERE id=? AND kind=?", (credential_id, kind)).fetchone()
    if stored is None:
        abort(401, "Unknown credential")
    record = json.loads(stored["credential"])
    try:
        count = wa.authenticate(kind, challenge, credential, stored["user_id"],
                                base64.b64decode(record["publicKey"]),
                                record.get("authenticator", {}).get("signCount", 0),
                                record.get("flags", {}).get("backupEligible", False))
    except Exception:
        abort(401, "Credential assertion verification failed")
    if kind == "restore":
        db.execute("DELETE FROM credentials WHERE id=?", (credential_id,))
    else:
        record.setdefault("authenticator", {})["signCount"] = count
        db.execute("UPDATE credentials SET credential=? WHERE id=?", (json.dumps(record), credential_id))
    user = db.execute("SELECT * FROM users WHERE id=?", (stored["user_id"],)).fetchone()
    reply = issue_session(user, kind)
    if kind == "restore":
        reply["revokedCredentialId"] = credential_id
    return reply


if __name__ == "__main__":
    # Keep the connection alive for shared in-memory mode as well.
    keeper = connect()
    initialize(keeper)
    host, port = os.getenv("ADDR", ":8080").rsplit(":", 1)
    serve(app, host=host or "0.0.0.0", port=int(port), max_request_body_size=1 << 20)
