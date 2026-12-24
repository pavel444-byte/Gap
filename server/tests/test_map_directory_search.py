"""Synthetic loopback PostgreSQL 18 regression. Run with FIXTURE_PG18_SERVER_BIN=/absolute/pg18/bin; optional FIXTURE_GAP_BASE_APP points to the original app for a byte comparison. No external requests."""
import importlib.util, os, pathlib, socket, subprocess, sys, tempfile
from urllib.parse import urlencode
import psycopg

root=pathlib.Path(__file__).resolve().parents[1]
server=pathlib.Path(os.environ['FIXTURE_PG18_SERVER_BIN']).resolve()
assert "18." in subprocess.check_output([server/"postgres","--version"],text=True)
os.environ.update(MAP_BACKEND="render",MAP_WRITE_FREEZE="true")
for k in ("DATABASE_URL","MAP_NEON_DATABASE_URL","MAP_NEON_EXPECTED_HOST"):
    os.environ.pop(k,None)
def load(name,file):
    spec=importlib.util.spec_from_file_location(name,root/file)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m
baseline=os.environ.get("FIXTURE_GAP_BASE_APP")
base=load("base_app",pathlib.Path(baseline).resolve()) if baseline else None
patch=load("search_app","app.py")
def no_network(*a,**kw):
    raise AssertionError("Argon must not be called")
patch.requests.post=no_network
with tempfile.TemporaryDirectory(prefix="gap-maps-qa-") as t:
    d=pathlib.Path(t)
    pg=d/"postgres"
    def command(*a):
        subprocess.run(a,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=30)
    command(server/"initdb","-D",pg,"-U","fixture_admin","-A","trust","--no-locale","--encoding=UTF8")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port=listener.getsockname()[1]
    command(server/"pg_ctl","-D",pg,"-o",f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
            "-l",d/"log","-w","start")
    try:
        os.environ["DATABASE_URL"]=f"host=127.0.0.1 port={port} user=fixture_reader dbname=postgres sslmode=disable"
        with psycopg.connect(host="127.0.0.1",port=port,user="fixture_admin",dbname="postgres") as c:
            c.execute(patch.SCHEMA.replace("43980711","900001").replace("PerfectPython5","InitialFixture"))
            with c.cursor() as cur:
                cur.executemany("INSERT INTO map_authors(account_id,username,display_name) VALUES (%s,%s,%s)",
                   [(1,"AlphaMaker","Cobalt Ruins"),(2,"alphaHidden",None),(3,"EchoPlayer",None),
                    (4,"Arcade","100% Literal_Underscore"),(5,"Quiet","Alpha Island"),(6,"OnlyLevel",None),
                    (7,"Curly","Quote's canyon")]+[(100+x,f"Batch{x}",f"Archive {x}") for x in range(30)])
            c.execute("INSERT INTO map_towers(name,author_id) VALUES ('Fixture Tower',3)")
            c.execute("INSERT INTO map_levels(gd_id,name,region,slot,author_id) VALUES (10,'Fixture Stage',1,1,6)")
            c.execute("CREATE ROLE fixture_reader LOGIN NOSUPERUSER")
            c.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO fixture_reader")
        before=base.app.test_client() if base else None
        after=patch.app.test_client()
        patch.initialize()
        legacy=after.get("/v1/maps")
        assert legacy.status_code==200
        assert [v["account_id"] for v in legacy.json["maps"]]==[1,3,4,5,6,7]+list(range(100,130))
        assert legacy.data==after.get("/v1/maps?source=legacy").data
        assert after.get("/health").status_code==200
        assert after.get("/v1/catalog").data==after.get(f"/v1/catalog?author={patch.OWNER_ID}").data
        assert after.get("/v1/catalog?author=3").json["towers"][0]["name"]=="Fixture Tower"
        assert after.get("/v1/catalog?author=001").json["name"]=="Cobalt Ruins"
        for value in ("", "oops", "7.5", "1_2", "0", "-1", "2147483648", "3&author=1"):
            response=after.get("/v1/catalog?author="+value)
            assert response.status_code==400 and response.json=={"error":"Invalid map author."},value
        if before:
            for path in ("/v1/maps","/v1/maps?source=legacy","/health","/v1/catalog?author=3"):
                assert before.get(path).data==after.get(path).data
        def search(term, cursor=None):
            params={"q":term}
            if cursor is not None:
                params["after"]=cursor
            r=after.get("/v1/maps?"+urlencode(params))
            assert r.status_code==200,(term,r.status_code,r.json)
            assert set(r.json)=={"maps"}
            return [i["account_id"] for i in r.json["maps"]]
        assert search(" aLpHa ")==[1,5]
        assert search("RuIns")==[1]
        assert search("alphaHidden")==[]
        assert search("ECHOPLAYER")==[3]
        assert search("onlylevel")==[6]
        assert search("%")==[4] and search("_")==[4]
        assert search("quote's")==[7]
        first=search(" Archive ")
        assert first==list(range(100,125))
        second=search(" Archive ",first[-1])
        assert first+second==list(range(100,130))
        # A direct next-page URL missing q must not fall back to the entire directory.
        for cursor in (str(first[-1]), "", "bad", "1&after=2"):
            response=after.get("/v1/maps?after="+cursor)
            assert response.status_code==400, (cursor, response.status_code)
            assert response.json=={"error":"Include a map search term (q) with after."}
        assert search("Archive",second[-1])==[]
        assert search("Archive",2147483647)==[]
        assert search("alpha",1)==[5]
        for cursor in ("","0","-1","abc","1.2","2147483648","12345678901","1&after=2"):
            assert after.get("/v1/maps?q=Archive&after="+cursor).status_code==400,cursor
        assert search("nonexistent")==[]
        for path in ("/v1/maps?q=", "/v1/maps?q=++", "/v1/maps?q=a&q=b",
                     "/v1/maps?q=%00", "/v1/maps?q=%09a","/v1/maps?q=a%0A",
                     "/v1/maps?q="+("x"*65)):
            assert after.get(path).status_code==400,path
        page=after.get("/maps?q=Archive")
        assert page.status_code==200 and b'q=Archive&amp;after=124' in page.data
        assert b'Archive 25' not in page.data
        last=after.get("/maps?q=Archive&after=124")
        assert b'Archive 25' in last.data and b'Next maps' not in last.data
        assert b'No maps found' in after.get("/maps?q=nonexistent").data
        assert b'id="discover"' in last.data
        for path in ("/maps?q=alphaHidden", "/maps?q=Archive&after=129", "/maps?ids=1"):
            assert b'id="discover"' not in after.get(path).data
        for path in ("/maps?q=a&q=b", "/maps?q="+"x"*65, "/maps?after=bad"):
            invalid_page=after.get(path)
            assert invalid_page.status_code==400 and b'Browse all maps' in invalid_page.data
            assert b'id="discover"' not in invalid_page.data
        broken=after.get("/maps?ids=1,")
        assert broken.status_code==400 and broken.mimetype=="text/html"
        assert b'comparison link is invalid' in broken.data and b'href="/maps">Open my shortlist</a>' in broken.data
        assert b'Cobalt Ruins' not in broken.data
        api=after.get("/v1/maps/compare?ids=1,")
        assert api.status_code==400 and api.json=={"error":"Choose one to three maps."}
        for path in ("/maps?ids=", "/v1/maps/compare?ids="):
            for invalid in ("", "1,1", "1,3,4,5", "0", "-1", "2147483648", "a", "1&ids=3"):
                assert after.get(path+invalid).status_code==400,invalid
            hidden=after.get(path+"2")
            unknown=after.get(path+"999")
            assert hidden.status_code==200 and hidden.data==unknown.data
            assert b"alphaHidden" not in hidden.data
        compared=after.get("/v1/maps/compare?ids=6,2,3").json["maps"]
        assert compared==[
            dict(account_id=6, username="OnlyLevel", display_name=None, levels=1, towers=0),
            dict(account_id=3, username="EchoPlayer", display_name=None, levels=0, towers=1)]
        assert after.post("/v1/map-name",json={"name":"Synthetic"}).status_code==503

        # Also prove search itself makes the transaction read-only with writes globally enabled.
        os.environ["MAP_WRITE_FREEZE"]="false"
        real_connect=patch.connect
        observed=[]
        class ObserveConnection:
            def __enter__(self):
                self.inner=real_connect()
                return self
            def __exit__(self,*args): self.inner.__exit__(*args)
            def execute(self,sql,args=None):
                if sql.lstrip().startswith("SELECT account_id"):
                    observed.append(self.inner.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"])
                    observed.append(self.inner.execute("SHOW statement_timeout").fetchone()["statement_timeout"])
                return self.inner.execute(sql,args)
        patch.connect=ObserveConnection
        assert search("alpha")==[1,5]
        assert observed==["on","2s"],observed
        patch.connect=real_connect
        assert legacy.data==after.get("/v1/maps").data
        if before:
            assert len(before.get("/v1/maps?q=nonexistent").json["maps"])>25
        # Optional real-browser checks using a Python interpreter with Playwright installed.
        if browser_python := os.environ.get("FIXTURE_BROWSER_PYTHON"):
            from threading import Thread
            from werkzeug.serving import make_server
            with psycopg.connect(host="127.0.0.1", port=port, user="fixture_admin", dbname="postgres") as c:
                c.execute("INSERT INTO map_authors(account_id, username, display_name) VALUES (8,%s,%s)",
                          ('<svg onload="alert(1)">', '<img src=x onerror="alert(2)">'))
            with make_server("127.0.0.1", 0, patch.app) as http:
                Thread(target=http.serve_forever, daemon=True).start()
                try:
                    subprocess.run([browser_python, root/"tests"/"shortlist_browser.py",
                                    str(http.server_port)], check=True, timeout=60)
                finally:
                    http.shutdown()
        print("PASS: real PG18 + exact Flask routes; legacy bytes unchanged, literal filters, hidden row excluded, limit 25, read-only transaction and 2s timeout, seven invalid queries rejected")
    finally:
        command(server/"pg_ctl","-D",pg,"-m","fast","-w","stop")
