import os
import re
from contextlib import closing

import psycopg
from psycopg.rows import dict_row
import requests
from flask import Flask, abort, jsonify, request
from werkzeug.exceptions import HTTPException

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 4096
OWNER_ID = 43980711
OWNER_NAME = "PerfectPython5"
ARGON_VERIFY = "https://argon.globed.dev/v2/token/validate"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.'!-]{0,23}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS map_profiles (
    account_id integer PRIMARY KEY,
    gems integer NOT NULL CHECK (gems BETWEEN 0 AND 2147483647)
);
CREATE TABLE IF NOT EXISTS map_towers (
    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS map_levels (
    gd_id integer PRIMARY KEY CHECK (gd_id > 0),
    name text NOT NULL,
    region integer CHECK (region BETWEEN 0 AND 4),
    tower_id integer REFERENCES map_towers(id),
    slot integer NOT NULL CHECK (slot BETWEEN 0 AND 2),
    CHECK ((region IS NULL) <> (tower_id IS NULL)),
    UNIQUE (region, slot),
    UNIQUE (tower_id, slot)
);
"""


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10, row_factory=dict_row)


def initialize():
    with connect() as db:
        db.execute(SCHEMA)


@app.errorhandler(HTTPException)
def http_error(error):
    return jsonify(error=error.description), error.code


@app.errorhandler(psycopg.Error)
def database_error(_):
    return jsonify(error="The catalog database is temporarily unavailable."), 503


def verified_account():
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not token or len(token) > 2048:
        abort(401, "Sign in through Argon first.")
    try:
        # Disable redirects so an access token can only reach the official verifier.
        with closing(requests.post(ARGON_VERIFY, json={"token": token},
                                   timeout=(4, 8), allow_redirects=False)) as result:
            if result.status_code != 200:
                abort(503, "Argon verification is temporarily unavailable.")
            verification = result.json()
    except (requests.RequestException, ValueError):
        abort(503, "Argon verification is temporarily unavailable.")
    if not isinstance(verification, dict) or verification.get("valid") is not True:
        abort(401, "Argon could not verify this sign-in.")
    account = verification.get("account_data")
    account_id = account.get("account_id") if isinstance(account, dict) else None
    if type(account_id) is not int or not 1 <= account_id <= 2147483647:
        abort(401, "Argon did not return a valid account.")
    return account_id


def require_owner():
    if verified_account() != OWNER_ID:
        abort(403, "Only PerfectPython5 can edit the catalog.")


def read_name(data):
    name = data.get("name", "").strip() if isinstance(data.get("name"), str) else ""
    if not NAME.fullmatch(name):
        abort(400, "Enter a name of 1 to 24 letters, numbers or basic punctuation.")
    return name


@app.get("/health")
def health():
    with connect() as db:
        db.execute("SELECT 1 FROM map_towers LIMIT 1")
    return {"status": "ok"}


@app.get("/v1/catalog")
def catalog():
    with connect() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        towers = db.execute("SELECT id, name FROM map_towers ORDER BY id").fetchall()
        levels = db.execute("SELECT gd_id, name, region, tower_id, slot FROM map_levels ORDER BY slot").fetchall()
    return {"towers": towers, "levels": levels}


@app.post("/v1/towers")
def add_tower():
    require_owner()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Enter a tower name.")
    name = read_name(data)
    with connect() as db:
        db.execute("LOCK TABLE map_towers IN SHARE ROW EXCLUSIVE MODE")
        if db.execute("SELECT count(*) AS total FROM map_towers").fetchone()["total"] >= 30:
            abort(409, "The catalog already has 30 towers.")
        row = db.execute("INSERT INTO map_towers(name) VALUES (%s) ON CONFLICT DO NOTHING RETURNING id, name",
                         (name,)).fetchone()
        if row is None:
            abort(409, "A tower already has this name.")
    return row, 201


@app.post("/v1/levels")
def add_level():
    require_owner()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Enter the level details.")
    name = read_name(data)
    gd_id, region, tower_id = (data.get(key) for key in ("gd_id", "region", "tower_id"))
    if type(gd_id) is not int or not 1 <= gd_id <= 2147483647:
        abort(400, "Enter a positive Geometry Dash level ID.")
    if region is not None:
        if type(region) is not int or not 0 <= region < 5 or tower_id is not None:
            abort(400, "Choose a region or a tower.")
    elif type(tower_id) is not int or not 1 <= tower_id <= 2147483647:
        abort(400, "Choose a region or a tower.")
    with connect() as db:
        db.execute("LOCK TABLE map_levels IN SHARE ROW EXCLUSIVE MODE")
        if tower_id is not None:
            if db.execute("SELECT 1 FROM map_towers WHERE id = %s", (tower_id,)).fetchone() is None:
                abort(404, "This tower does not exist.")
            occupied = db.execute("SELECT slot FROM map_levels WHERE tower_id = %s", (tower_id,))
        else:
            occupied = db.execute("SELECT slot FROM map_levels WHERE region = %s", (region,))
        slots = {row["slot"] for row in occupied}
        slot = next((i for i in range(3) if i not in slots), None)
        if slot is None:
            abort(409, "This region or tower already has three levels.")
        row = db.execute("""
            INSERT INTO map_levels(gd_id, name, region, tower_id, slot)
            VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING gd_id
        """, (gd_id, name, region, tower_id, slot)).fetchone()
        if row is None:
            abort(409, "This level is already on the map.")
    return row, 201


def edit_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Invalid edit.")
    return data


@app.post("/v1/level-edit/<int:level_id>")
def edit_level(level_id):
    require_owner()
    data = edit_body()
    action = data.get("action")
    with connect() as db:
        db.execute("LOCK TABLE map_levels IN SHARE ROW EXCLUSIVE MODE")
        current = db.execute("SELECT * FROM map_levels WHERE gd_id = %s", (level_id,)).fetchone()
        if current is None:
            abort(404, "This level is no longer on the map.")
        if action == "remove":
            db.execute("DELETE FROM map_levels WHERE gd_id = %s", (level_id,))
        elif action == "rename":
            db.execute("UPDATE map_levels SET name = %s WHERE gd_id = %s", (read_name(data), level_id))
        elif action == "move":
            slot = data.get("slot")
            if type(slot) is not int or not 0 <= slot < 3:
                abort(400, "Choose position 1, 2, or 3.")
            if slot == current["slot"]:
                return {"ok": True}
            if current["tower_id"] is None:
                target = db.execute("SELECT * FROM map_levels WHERE region = %s AND slot = %s",
                                    (current["region"], slot)).fetchone()
            else:
                target = db.execute("SELECT * FROM map_levels WHERE tower_id = %s AND slot = %s",
                                    (current["tower_id"], slot)).fetchone()
            if target:
                db.execute("DELETE FROM map_levels WHERE gd_id = %s", (target["gd_id"],))
            db.execute("UPDATE map_levels SET slot = %s WHERE gd_id = %s", (slot, level_id))
            if target:
                db.execute("""
                    INSERT INTO map_levels (gd_id, name, region, tower_id, slot)
                    VALUES (%s, %s, %s, %s, %s)
                """, (target["gd_id"], target["name"], target["region"],
                      target["tower_id"], current["slot"]))
        else:
            abort(400, "Unknown edit.")
    return {"ok": True}


@app.post("/v1/tower-edit/<int:tower_id>")
def edit_tower(tower_id):
    require_owner()
    data = edit_body()
    with connect() as db:
        try:
            row = db.execute("UPDATE map_towers SET name = %s WHERE id = %s RETURNING id",
                             (read_name(data), tower_id)).fetchone()
        except psycopg.errors.UniqueViolation:
            abort(409, "A tower already has this name.")
        if row is None:
            abort(404, "This tower no longer exists.")
    return {"ok": True}


@app.get("/v1/profile/<int:account_id>")
def get_profile(account_id):
    with connect() as db:
        row = db.execute("SELECT gems FROM map_profiles WHERE account_id = %s", (account_id,)).fetchone()
    return {"gems": row["gems"] if row else None}


@app.post("/v1/profile")
def publish_profile():
    account_id = verified_account()
    gems = edit_body().get("gems")
    if type(gems) is not int or not 0 <= gems <= 2147483647:
        abort(400, "Invalid gem balance.")
    with connect() as db:
        db.execute("""
            INSERT INTO map_profiles(account_id, gems) VALUES (%s, %s)
            ON CONFLICT (account_id) DO UPDATE SET gems = EXCLUDED.gems
        """, (account_id, gems))
    return {"ok": True}
