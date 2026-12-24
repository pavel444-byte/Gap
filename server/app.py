import os
import re
from contextlib import closing

import psycopg
from psycopg.rows import dict_row
import requests
from flask import Flask, abort, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, HTTPException

app = Flask(__name__, root_path=os.path.dirname(os.path.abspath(__file__)))
app.config["MAX_CONTENT_LENGTH"] = 4096
OWNER_ID = 43980711
OWNER_NAME = "PerfectPython5"
ARGON_VERIFY = "https://argon.globed.dev/v2/token/validate"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.'!-]{0,23}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS map_authors (
    account_id integer PRIMARY KEY,
    username text NOT NULL
);
INSERT INTO map_authors(account_id, username) VALUES (43980711, 'PerfectPython5') ON CONFLICT DO NOTHING;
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
ALTER TABLE map_authors ADD COLUMN IF NOT EXISTS display_name text;
ALTER TABLE map_towers ADD COLUMN IF NOT EXISTS author_id integer NOT NULL DEFAULT 43980711;
ALTER TABLE map_towers DROP CONSTRAINT IF EXISTS map_towers_name_key;
CREATE UNIQUE INDEX IF NOT EXISTS map_towers_author_name ON map_towers(author_id, name);
ALTER TABLE map_levels ADD COLUMN IF NOT EXISTS author_id integer NOT NULL DEFAULT 43980711;
ALTER TABLE map_levels DROP CONSTRAINT IF EXISTS map_levels_region_slot_key;
CREATE UNIQUE INDEX IF NOT EXISTS map_levels_author_region_slot ON map_levels(author_id, region, slot);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'map_levels_author_level' AND conrelid = 'map_levels'::regclass) THEN
        ALTER TABLE map_levels DROP CONSTRAINT map_levels_pkey;
        ALTER TABLE map_levels ADD CONSTRAINT map_levels_author_level PRIMARY KEY (author_id, gd_id);
    END IF;
END $$;
"""


def writes_frozen():
    # Fail closed on new deployment until an operator explicitly opens writes.
    return os.environ.get("MAP_WRITE_FREEZE", "true").lower() != "false"


def catalog_backend():
    backend = os.environ.get("MAP_BACKEND", "render")
    if backend not in ("render", "neon"):
        raise RuntimeError("Invalid catalog backend configuration")
    return backend


def connect():
    backend = catalog_backend()
    if backend == "render":
        url = os.environ["DATABASE_URL"]
        tls = {}
    else:
        url = os.environ["MAP_NEON_DATABASE_URL"]
        params = psycopg.conninfo.conninfo_to_dict(url)
        host = os.environ.get("MAP_NEON_EXPECTED_HOST", "")
        if not host.endswith(".neon.tech") or params.get("host") != host or params.get("dbname") != "neondb":
            raise RuntimeError("Unexpected Neon catalog destination")
        tls = {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/certs/ca-certificates.crt"}
    db = psycopg.connect(url, connect_timeout=10, row_factory=dict_row, **tls)
    if writes_frozen():
        db.read_only = True
    return db


def initialize():
    """Validate the existing catalog database without modifying it."""
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SET LOCAL statement_timeout = '5s'")
        # LIMIT 0 resolves the required relations and columns and checks read
        # privileges, without fetching rows or running DDL / seed statements.
        db.execute("""
            SELECT a.account_id, a.username, a.display_name,
                   p.account_id, p.gems,
                   t.id, t.name, t.author_id,
                   l.gd_id, l.name, l.region, l.tower_id, l.slot, l.author_id
            FROM map_authors AS a CROSS JOIN map_profiles AS p
            CROSS JOIN map_towers AS t CROSS JOIN map_levels AS l
            LIMIT 0
        """)


@app.before_request
def freeze_catalog_writes():
    if writes_frozen() and request.url_rule is not None and request.method not in ("GET", "HEAD", "OPTIONS"):
        response = jsonify(error="The catalog is temporarily read-only for database maintenance.")
        response.status_code = 503
        response.headers["Cache-Control"] = "no-store"
        return response


@app.after_request
def catalog_health_headers(response):
    if request.endpoint == "health":
        response.headers["X-Map-Write-Freeze"] = "1" if writes_frozen() else "0"
        response.headers["X-Map-Catalog-Backend"] = catalog_backend()
        response.headers["Cache-Control"] = "no-store"
    return response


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
    username = account.get("username")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,24}", username):
        username = f"Player {account_id}"
    return account_id, username


def register_author(db, author_id, username):
    db.execute("""
        INSERT INTO map_authors(account_id, username) VALUES (%s, %s)
        ON CONFLICT (account_id) DO UPDATE SET username = EXCLUDED.username
    """, (author_id, username))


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
    authors = request.args.getlist("author")
    author_id = OWNER_ID
    if authors:
        if len(authors) != 1 or not re.fullmatch(r"[0-9]{1,10}", authors[0]):
            abort(400, "Invalid map author.")
        author_id = int(authors[0])
        if not 1 <= author_id <= 2147483647:
            abort(400, "Invalid map author.")
    with connect() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        towers = db.execute(
            "SELECT id, name FROM map_towers WHERE author_id = %s ORDER BY id", (author_id,)).fetchall()
        levels = db.execute(
            "SELECT gd_id, name, region, tower_id, slot FROM map_levels WHERE author_id = %s ORDER BY slot",
            (author_id,)).fetchall()
        author = db.execute("SELECT display_name FROM map_authors WHERE account_id = %s", (author_id,)).fetchone()
    return {"towers": towers, "levels": levels, "name": author["display_name"] if author else None}


PUBLIC_MAP = """
    (a.display_name IS NOT NULL
     OR EXISTS (SELECT 1 FROM map_levels WHERE author_id = a.account_id)
     OR EXISTS (SELECT 1 FROM map_towers WHERE author_id = a.account_id))
"""


def directory_filters(*, browse=False):
    queries = request.args.getlist("q")
    cursors = request.args.getlist("after")
    if cursors and not queries and not browse:
        abort(400, "Include a map search term (q) with after.")
    if not queries and not cursors:
        return None, None
    if queries and (len(queries) != 1 or len(queries[0]) > 64):
        abort(400, "Enter one map search term (1–64 characters).")
    query = queries[0].strip() if queries else None
    if queries and (not query or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in queries[0])):
        abort(400, "Enter one map search term (1–64 characters).")
    after = None
    if cursors:
        if len(cursors) != 1 or not re.fullmatch(r"[1-9][0-9]{0,9}", cursors[0]):
            abort(400, "Enter one valid account ID for after.")
        after = int(cursors[0])
        if after > 2147483647:
            abort(400, "Enter one valid account ID for after.")
    return query, after


def directory(query, after, limit):
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        if limit:
            db.execute("SET LOCAL statement_timeout = '2s'")
        return db.execute(f"""
            SELECT account_id, username, display_name FROM map_authors AS a
            WHERE (%s OR account_id > %s)
              AND (%s OR strpos(lower(username), lower(%s)) > 0
                   OR strpos(lower(display_name), lower(%s)) > 0)
              AND {PUBLIC_MAP}
            ORDER BY account_id
            LIMIT %s
        """, (after is None, after, query is None, query, query, limit)).fetchall()


@app.get("/v1/maps")
def maps():
    """For search, repeat q with after=<last account_id> to get the next 25 matches."""
    query, after = directory_filters()
    return {"maps": directory(query, after, 25 if query else None)}


def comparison():
    values = request.args.getlist("ids")
    if len(values) != 1 or not re.fullmatch(r"[1-9][0-9]{0,9}(?:,[1-9][0-9]{0,9}){0,2}", values[0]):
        abort(400, "Choose one to three maps.")
    ids = [int(value) for value in values[0].split(",")]
    if len(set(ids)) != len(ids) or max(ids) > 2147483647:
        abort(400, "Choose distinct valid maps.")
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SET LOCAL statement_timeout = '2s'")
        rows = db.execute(f"""
            SELECT account_id, username, display_name,
                (SELECT count(*) FROM map_levels WHERE author_id = a.account_id) AS levels,
                (SELECT count(*) FROM map_towers WHERE author_id = a.account_id) AS towers
            FROM map_authors AS a
            WHERE a.account_id = ANY(%s::integer[]) AND {PUBLIC_MAP}
        """, (ids,)).fetchall()
    return sorted(rows, key=lambda row: ids.index(row["account_id"]))


@app.get("/v1/maps/compare")
def compare_maps():
    return {"maps": comparison()}, {"Cache-Control": "no-store"}


@app.get("/maps")
def workspace():
    headers = {
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; base-uri 'none'; frame-ancestors 'none'",
    }
    try:
        query, after = directory_filters(browse=True)
        shared = comparison() if "ids" in request.args else None
    except BadRequest as error:
        if "ids" not in request.args:
            return render_template("maps.html", rows=[], shared=None,
                                   search_error=error.description), 400, headers
        return render_template("maps.html", shared=[], invalid_link=True), 400, headers
    rows = directory(query, after, 26) if shared is None else []
    return render_template("maps.html", rows=rows[:25], query=query, after=after,
                           more=len(rows) > 25, shared=shared), headers


@app.post("/v1/towers")
def add_tower():
    author_id, username = verified_account()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "Enter a tower name.")
    name = read_name(data)
    with connect() as db:
        db.execute("LOCK TABLE map_towers IN SHARE ROW EXCLUSIVE MODE")
        register_author(db, author_id, username)
        if db.execute("SELECT count(*) AS total FROM map_towers WHERE author_id = %s", (author_id,)).fetchone()["total"] >= 30:
            abort(409, "The catalog already has 30 towers.")
        row = db.execute("INSERT INTO map_towers(name, author_id) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING id, name",
                         (name, author_id)).fetchone()
        if row is None:
            abort(409, "A tower already has this name.")
    return row, 201


@app.post("/v1/levels")
def add_level():
    author_id, username = verified_account()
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
        register_author(db, author_id, username)
        if tower_id is not None:
            if db.execute("SELECT 1 FROM map_towers WHERE id = %s AND author_id = %s",
                          (tower_id, author_id)).fetchone() is None:
                abort(404, "This tower does not exist.")
            occupied = db.execute("SELECT slot FROM map_levels WHERE tower_id = %s", (tower_id,))
        else:
            occupied = db.execute("SELECT slot FROM map_levels WHERE region = %s AND author_id = %s", (region, author_id))
        slots = {row["slot"] for row in occupied}
        slot = next((i for i in range(3) if i not in slots), None)
        if slot is None:
            abort(409, "This region or tower already has three levels.")
        row = db.execute("""
            INSERT INTO map_levels(gd_id, name, region, tower_id, slot, author_id)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING gd_id
        """, (gd_id, name, region, tower_id, slot, author_id)).fetchone()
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
    author_id, username = verified_account()
    data = edit_body()
    action = data.get("action")
    with connect() as db:
        db.execute("LOCK TABLE map_levels IN SHARE ROW EXCLUSIVE MODE")
        current = db.execute("SELECT * FROM map_levels WHERE gd_id = %s AND author_id = %s", (level_id, author_id)).fetchone()
        if current is None:
            abort(404, "This level is no longer on the map.")
        if action == "remove":
            db.execute("DELETE FROM map_levels WHERE gd_id = %s AND author_id = %s", (level_id, author_id))
        elif action == "rename":
            db.execute("UPDATE map_levels SET name = %s WHERE gd_id = %s AND author_id = %s", (read_name(data), level_id, author_id))
        elif action == "move":
            slot = data.get("slot")
            if type(slot) is not int or not 0 <= slot < 3:
                abort(400, "Choose position 1, 2, or 3.")
            if slot == current["slot"]:
                return {"ok": True}
            if current["tower_id"] is None:
                target = db.execute("SELECT * FROM map_levels WHERE region = %s AND slot = %s AND author_id = %s",
                                    (current["region"], slot, author_id)).fetchone()
            else:
                target = db.execute("SELECT * FROM map_levels WHERE tower_id = %s AND slot = %s",
                                    (current["tower_id"], slot)).fetchone()
            if target:
                db.execute("DELETE FROM map_levels WHERE gd_id = %s AND author_id = %s", (target["gd_id"], author_id))
            db.execute("UPDATE map_levels SET slot = %s WHERE gd_id = %s AND author_id = %s", (slot, level_id, author_id))
            if target:
                db.execute("""
                    INSERT INTO map_levels (gd_id, name, region, tower_id, slot, author_id)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (target["gd_id"], target["name"], target["region"],
                      target["tower_id"], current["slot"], author_id))
        else:
            abort(400, "Unknown edit.")
    return {"ok": True}


@app.post("/v1/tower-edit/<int:tower_id>")
def edit_tower(tower_id):
    author_id, username = verified_account()
    data = edit_body()
    with connect() as db:
        try:
            row = db.execute("UPDATE map_towers SET name = %s WHERE id = %s AND author_id = %s RETURNING id",
                             (read_name(data), tower_id, author_id)).fetchone()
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
    account_id, _ = verified_account()
    gems = edit_body().get("gems")
    if type(gems) is not int or not 0 <= gems <= 2147483647:
        abort(400, "Invalid gem balance.")
    with connect() as db:
        db.execute("""
            INSERT INTO map_profiles(account_id, gems) VALUES (%s, %s)
            ON CONFLICT (account_id) DO UPDATE SET gems = EXCLUDED.gems
        """, (account_id, gems))
    return {"ok": True}


@app.post("/v1/map-name")
def rename_map():
    author_id, username = verified_account()
    name = read_name(edit_body())
    with connect() as db:
        register_author(db, author_id, username)
        db.execute("UPDATE map_authors SET display_name = %s WHERE account_id = %s",
                   (name, author_id))
    return {"ok": True}
