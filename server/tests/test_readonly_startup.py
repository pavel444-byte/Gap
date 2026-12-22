"""Native local startup verification against disposable loopback PostgreSQL 18 only."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

import psycopg

here=Path(__file__).resolve().parents[1]
server=Path(os.environ["FIXTURE_PG18_SERVER_BIN"]).resolve()
baseline=Path(os.environ["FIXTURE_GAP_PR_HEAD_APP"]).resolve()
for key in ("DATABASE_URL","MAP_NEON_DATABASE_URL","MAP_NEON_EXPECTED_HOST"):
    os.environ.pop(key,None)
os.environ.update(MAP_BACKEND="render",MAP_WRITE_FREEZE="false")

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    result=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

base=load("base_app",baseline)
app=load("app",here/"app.py")
sys.modules["app"]=app
migrate=load("migrate_catalog",here/"migrate_catalog.py")
app.requests.post=lambda *a,**kw: (_ for _ in ()).throw(AssertionError("Unexpected external auth"))

def command(*args):
    subprocess.run(args,check=True,timeout=30,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

with tempfile.TemporaryDirectory(prefix="gap-readonly-startup-test-") as tmp:
    d=Path(tmp)
    cluster=d/"pg"
    command(server/"initdb","-D",cluster,"-U","fixture_admin","-A","trust","--no-locale","--encoding=UTF8")
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1",0))
        port=port_probe.getsockname()[1]
    command(server/"pg_ctl","-D",cluster,"-o",f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
            "-l",d/"pg.log","-w","start")
    try:
        common=f"host=127.0.0.1 port={port} sslmode=disable"
        admin=common+" user=fixture_admin dbname=postgres"
        os.environ["DATABASE_URL"]=admin
        # Require a target and explicit write flag before invoking migration connect.
        real_migrate_connect=migrate.connect
        migrate.connect=lambda: (_ for _ in ()).throw(AssertionError("Migration connect not authorized"))
        for argv,frozen in ([["--backend","render"],False],[["--backend","neon","--apply-schema"],False],
                            [["--backend","render","--apply-schema"],True]):
            os.environ["MAP_WRITE_FREEZE"]="true" if frozen else "false"
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    migrate.main(argv)
            except SystemExit as exc:
                assert exc.code==2
            else:
                raise AssertionError("Missing migration guard")
        os.environ["MAP_WRITE_FREEZE"]="false"
        migrate.connect=real_migrate_connect
        migrate.SCHEMA=app.SCHEMA.replace("43980711","900001").replace("PerfectPython5","SyntheticInitial")
        try:
            app.initialize()
        except psycopg.errors.UndefinedTable:
            pass
        else:
            raise AssertionError("Routine startup unexpectedly initialized missing schema")
        # Exercise the explicit path only on this new, empty local synthetic database.
        with contextlib.redirect_stdout(io.StringIO()):
            migrate.main(["--backend","render","--apply-schema"])
        with psycopg.connect(admin) as db:
            db.execute("DELETE FROM map_authors WHERE account_id=900001")
            db.execute("INSERT INTO map_authors(account_id,username,display_name) VALUES (900002,'Fixture','Synthetic Map')")
            db.execute("INSERT INTO map_towers(name,author_id) VALUES ('Synthetic Tower',900002)")
            db.execute("CREATE ROLE fixture_reader LOGIN NOSUPERUSER")
            db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO fixture_reader")
        os.environ["DATABASE_URL"]=common+" user=fixture_reader dbname=postgres"
        try:
            base.initialize()
        except psycopg.errors.InsufficientPrivilege:
            pass
        else:
            raise AssertionError("Legacy startup negative control did not attempt writes")
        old,new=base.app.test_client(),app.app.test_client()
        endpoint_bodies=("/health","/v1/maps","/v1/maps?q=synthetic","/v1/catalog?author=900002","/v1/profile/900002")
        posts=("/v1/towers","/v1/levels","/v1/level-edit/1","/v1/tower-edit/1","/v1/profile","/v1/map-name")
        for frozen in (False,True):
            os.environ["MAP_WRITE_FREEZE"]="true" if frozen else "false"
            app.initialize()
            for path in endpoint_bodies:
                x,y=old.get(path),new.get(path)
                assert (x.status_code,x.data,x.headers)==(y.status_code,y.data,y.headers),path
            for path in posts:
                x,y=old.post(path,json={}),new.post(path,json={})
                assert x.status_code==y.status_code==(503 if frozen else 401),path
                assert (x.data,x.headers)==(y.data,y.headers),path
        with psycopg.connect(admin) as db:
            assert db.execute("SELECT account_id FROM map_authors ORDER BY account_id").fetchall()==[(900002,)]
            db.execute("ALTER TABLE map_authors DROP COLUMN display_name")
        try:
            app.initialize()
        except psycopg.errors.UndefinedColumn:
            pass
        else:
            raise AssertionError("Incomplete schema unexpectedly passed startup")
        print("PASS: plain startup read-only with SELECT-only role, local explicit build schema, empty/missing-column fail, 5 GET/6 POST parity in both modes and no seed on boot")
    finally:
        command(server/"pg_ctl","-D",cluster,"-m","fast","-w","stop")
