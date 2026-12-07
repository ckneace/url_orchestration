"""Upgrade and failed-migration recovery using authentic v1 rows.

By default the validation role creates three disposable databases on its
loopback cluster. Without CREATEDB, supply three empty, dedicated databases via
SHORTENER_UPGRADE_SOURCE_DB, SHORTENER_UPGRADE_SUCCESS_DB and
SHORTENER_UPGRADE_RECOVERY_DB. The fixture never drops supplied databases.
"""

from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.parse import quote

from test_greenfield_contract import CREATE_PATH, HOST, PSQL, require_test_database


BASELINE_REQUIRED = True
BASELINE_REVISION = "ebcdaa338d084b3e56145a2a70b0977a500f95bc"
BEFORE = "2035-01-02T03:04:05.123455Z"
EXPIRY = "2035-01-02T03:04:05.123456Z"
DESTINATIONS = ("https://example.invalid/expiring?q=old#top",
                "https://example.invalid/control?q=old#end")
PARENT_RELATIONS = [["short_links", "r"], ["short_links_pkey", "i"]]
UPGRADED_RELATIONS = [["short_link_expirations", "r"],
                      ["short_link_expirations_pkey", "i"], *PARENT_RELATIONS]


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def evidence(label, value):
    print(f"\nUpgrade {label}: {json.dumps(value, sort_keys=True)}", flush=True)


class UpgradeFixture:
    def __init__(self, stack):
        require_test_database()
        self.stack = stack
        self.directory = Path(stack.enter_context(tempfile.TemporaryDirectory(
            dir=os.environ["URLSHORTENER_TEST_DIR"], prefix="upgrade-")))
        self.baseline = Path(os.environ["URLSHORTENER_BASELINE_JAR"]).resolve(strict=True)
        self.candidate = Path(os.environ["URLSHORTENER_JAR"]).resolve(strict=True)
        self.shared_db = os.environ["SHORTENER_TEST_DATABASE"]
        self.role = os.environ["SPRING_DATASOURCE_USERNAME"]
        self.password = os.environ["SPRING_DATASOURCE_PASSWORD"]
        self.port = os.environ["PGPORT"]
        require(bool(self.role) and os.environ.get("PGUSER") == self.role
                and os.environ.get("PGPASSWORD", self.password) == self.password
                and re.fullmatch(r"[0-9]{1,5}", self.port)
                and 0 < int(self.port) <= 65535,
                "JDBC and libpq user, password and loopback port must match")
        self.token = secrets.token_urlsafe(32)
        self.clock = self.directory / "clock.txt"
        self.set_clock(BEFORE)
        self.jul = self.directory / "startup-errors.properties"
        # Enable SQLSTATE in pgjdbc's exception text, without enabling wire logs.
        self.jul.write_text(".level=INFO\norg.postgresql.util.ServerErrorMessage.level=FINEST\n",
                            encoding="utf-8")
        validation_env = {"baseline": "URLSHORTENER_BASELINE_REVISION",
                          "candidate": "URLSHORTENER_CANDIDATE_REVISION"}
        artifacts = {}
        for label, jar in (("baseline", self.baseline), ("candidate", self.candidate)):
            with jar.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            revision = os.environ.get(validation_env[label])
            if revision is not None:
                require(re.fullmatch(r"[0-9a-f]{40}", revision), "Invalid validation revision")
            artifacts[label] = {"jar_sha256": digest, "validation_revision": revision}
        require(artifacts["baseline"]["validation_revision"] in (None, BASELINE_REVISION),
                "The baseline validation revision is not the approved v1 revision")
        require(artifacts["baseline"]["jar_sha256"] != artifacts["candidate"]["jar_sha256"],
                "Baseline and candidate JARs must be different artifacts")
        evidence("artifacts", {"expected_baseline_revision": BASELINE_REVISION, **artifacts})

    def pg_env(self, database):
        # Pin all connection fields and discard ambient libpq service/host overrides.
        return {
            **{key: value for key, value in os.environ.items() if not key.startswith("PG")},
            "PGHOST": HOST, "PGHOSTADDR": HOST, "PGPORT": self.port,
            "PGDATABASE": database, "PGUSER": self.role, "PGPASSWORD": self.password,
            "PGCONNECT_TIMEOUT": "5", "PGCLIENTENCODING": "UTF8", "LC_ALL": "C",
            "PGOPTIONS": "-c statement_timeout=10000 -c lock_timeout=3000 "
                         "-c idle_in_transaction_session_timeout=60000 -c search_path=pg_catalog",
        }

    def pg(self, database, argv):
        result = subprocess.run(argv, env=self.pg_env(database), capture_output=True,
                                text=True, timeout=25, stdin=subprocess.DEVNULL)
        require(result.returncode == 0,
                f"{argv[0]} failed on {database} (exit {result.returncode}). "
                "Provision three empty dedicated databases if the role cannot create databases.")
        return result.stdout.strip()

    def sql(self, database, statement):
        return self.pg(database, [*PSQL, "-c", statement])

    identity_sql = ("SELECT json_build_array(current_database(), current_user, "
                    "host(inet_server_addr()), inet_server_port())")

    def check_identity(self, database, observed=None):
        if observed is None:
            observed = self.sql(database, self.identity_sql)
        identity = json.loads(observed)
        require(identity == [database, self.role, HOST, int(self.port)],
                "PostgreSQL connection identity did not match the exact expected target")
        return identity

    def provision(self):
        labels = ("source", "success", "recovery")
        supplied = tuple(os.environ.get(f"SHORTENER_UPGRADE_{label.upper()}_DB")
                         for label in labels)
        require(all(supplied) or all(name is None for name in supplied),
                "Supply all three upgrade database names or none")
        prefix = f"expiry_upgrade_{secrets.token_hex(8)}"
        names = supplied if all(supplied) else tuple(f"{prefix}_{label}" for label in labels)
        require(all(re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name) for name in names)
                and len({self.shared_db, *names}) == 4
                and not {"postgres", "template0", "template1"}.intersection(names),
                "Upgrade databases must be distinct disposable databases outside the shared suite")
        self.check_identity(self.shared_db)
        self.source, self.success, self.recovery = names
        for label, database in zip(labels, names):
            if not all(supplied):
                self.sql(self.shared_db, f'CREATE DATABASE "{database}" TEMPLATE template0')
                self.stack.callback(self.sql, self.shared_db, f'DROP DATABASE "{database}"')
            evidence(f"database {label}", self.check_identity(database))
            self.assert_empty(database)

    def assert_empty(self, database):
        # A fresh database may have the standard public schema and plpgsql extension.
        require(self.sql(database, """
            SELECT NOT EXISTS (SELECT FROM pg_stat_activity
                WHERE datname = current_database() AND pid <> pg_backend_pid())
              AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname <> 'public'
                AND nspname <> 'information_schema' AND nspname !~ '^pg_')
              AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace)
              AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace = 'public'::regnamespace)
              AND NOT EXISTS (SELECT FROM pg_type WHERE typnamespace = 'public'::regnamespace)
              AND NOT EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql')
            """) == "t", f"Expected {database} to be empty and disconnected")

    def relations(self, database):
        return json.loads(self.sql(database, """
            SELECT coalesce(json_agg(json_build_array(c.relname, c.relkind)
                                     ORDER BY c.relname COLLATE "C"), '[]'::json)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
            """))

    def columns(self, database, table):
        return json.loads(self.sql(database, f"""
            SELECT json_agg(json_build_array(a.attname, format_type(a.atttypid, a.atttypmod),
                       col.collname, a.attnotnull, pg_get_expr(d.adbin, d.adrelid)) ORDER BY a.attnum)
            FROM pg_attribute a LEFT JOIN pg_collation col ON col.oid = a.attcollation
            LEFT JOIN pg_attrdef d ON (d.adrelid, d.adnum) = (a.attrelid, a.attnum)
            WHERE a.attrelid = 'public.{table}'::regclass AND a.attnum > 0 AND NOT a.attisdropped
            """))

    def constraints(self, database, table):
        return json.loads(self.sql(database, f"""
            SELECT json_agg(json_build_array(contype, pg_get_constraintdef(oid))
                            ORDER BY contype, pg_get_constraintdef(oid))
            FROM pg_constraint WHERE conrelid = 'public.{table}'::regclass AND contype <> 'n'
            """))

    def schema(self, database, upgraded=False):
        relations = self.relations(database)
        require(relations == (UPGRADED_RELATIONS if upgraded else PARENT_RELATIONS),
                f"Unexpected tables or indexes on {database}: {relations}")
        parent = self.columns(database, "short_links")
        require(parent == [["code", "character varying(8)", "C", True, None],
                           ["destination", "text", "default", True, None],
                           ["redirect_count", "bigint", None, True, "0"]],
                f"Unexpected v1 columns on {database}: {parent}")
        constraints = self.constraints(database, "short_links")
        canonical = {(kind, re.sub(r"[()\s]", "", definition.replace("::text", "")))
                     for kind, definition in constraints}
        require(len(constraints) == 3 and canonical == {
            ("c", "CHECKcode~'^[0-9A-Za-z]{8}$'"),
            ("c", "CHECKredirect_count>=0"), ("p", "PRIMARYKEYcode"),
        }, f"Unexpected v1 constraints on {database}: {constraints}")
        snapshot = {"database": database, "relations": relations, "parent_columns": parent,
                    "parent_constraints": constraints}
        if upgraded:
            child = self.columns(database, "short_link_expirations")
            require(child == [["code", "character varying(8)", "C", True, None],
                              ["expires_at", "timestamp(6) with time zone", None, True, None]],
                    f"Unexpected expiration columns on {database}: {child}")
            child_constraints = self.constraints(database, "short_link_expirations")
            require(child_constraints == [
                ["f", "FOREIGN KEY (code) REFERENCES public.short_links(code) ON DELETE CASCADE"],
                ["p", "PRIMARY KEY (code)"],
            ], f"Unexpected expiration constraints on {database}: {child_constraints}")
            snapshot.update(child_columns=child, child_constraints=child_constraints)
        else:
            require(self.sql(database, "SELECT to_regclass('public.short_link_expirations') IS NULL")
                    == "t", "Unexpected expiration table")
        evidence("schema", snapshot)

    def rows(self, database):
        return json.loads(self.sql(database, """
            SELECT coalesce(json_object_agg(code, json_build_array(destination, redirect_count)),
                            '{}'::json) FROM public.short_links
            """))

    def expirations(self, database):
        return json.loads(self.sql(database, """
            SELECT coalesce(json_object_agg(code, to_char(expires_at AT TIME ZONE 'UTC',
                      'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')), '{}'::json)
            FROM public.short_link_expirations
            """))

    def expected_rows(self, counts):
        return {code: [url, count] for code, url, count in zip(self.codes, DESTINATIONS, counts)}

    def check_rows(self, database, counts):
        rows = self.rows(database)
        require(rows == self.expected_rows(counts), f"Unexpected stored rows on {database}: {rows}")
        evidence("stored rows", {"database": database, "rows": rows})

    def set_clock(self, value):
        replacement = self.clock.with_suffix(".new")
        replacement.write_text(value + "\n", encoding="utf-8")
        replacement.replace(self.clock)

    @staticmethod
    def request(port, method, path, payload=None, bearer=None, timeout=5):
        headers = {} if payload is None else {"Content-Type": "application/json"}
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        with closing(http.client.HTTPConnection(HOST, port, timeout=timeout)) as connection:
            connection.request(method, path, body=body, headers=headers)
            with connection.getresponse() as response:
                return response.status, response.headers, response.read()

    @contextmanager
    def launch(self, database, *, candidate=False, fail_migration=False):
        self.check_identity(database)
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            port = listener.getsockname()[1]
        origin = f"http://{HOST}:{port}"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("SPRING_", "SHORTENER_", "SERVER_", "PG"))}
        env.update(SERVER_ADDRESS=HOST, SERVER_PORT=str(port), SHORTENER_PUBLIC_BASE_URL=origin,
                   SPRING_DATASOURCE_URL=f"jdbc:postgresql://{HOST}:{self.port}/{quote(database)}",
                   SPRING_DATASOURCE_USERNAME=self.role, SPRING_DATASOURCE_PASSWORD=self.password)
        if candidate:
            env.update(SPRING_PROFILES_ACTIVE="expiration-test",
                       SHORTENER_TEST_CLOCK_FILE=str(self.clock), SHORTENER_OPERATOR_TOKEN=self.token)
        jvm_args = []
        if fail_migration:
            env["SHORTENER_LOCK_TIMEOUT_MS"] = "250"
            jvm_args.append(f"-Djava.util.logging.config.file={self.jul}")
        jar = self.candidate if candidate else self.baseline
        with tempfile.TemporaryDirectory(dir=self.directory, prefix="launch-") as directory:
            log = Path(directory) / "service.log"
            started = time.monotonic()
            with log.open("wb") as output:
                process = subprocess.Popen(["java", *jvm_args, "-jar", str(jar)], cwd=directory,
                                           env=env, stdin=subprocess.DEVNULL, stdout=output,
                                           stderr=subprocess.STDOUT)
            try:
                deadline = started + (30 if fail_migration else 45)
                ready = False
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        self.request(port, "GET", "/__acceptance__/ready", timeout=0.5)
                        ready = True
                        break
                    except (OSError, http.client.HTTPException):
                        time.sleep(0.05)
                elapsed = round(time.monotonic() - started, 3)
                if fail_migration:
                    require(not ready and process.poll() not in (None, 0),
                            "Blocked migration must exit unsuccessfully without HTTP readiness")
                    with log.open("rb") as output:
                        transcript = output.read(2_000_000).decode("utf-8", errors="replace")
                    require("schema-expiration.sql" in transcript
                            and "lock timeout" in transcript.lower()
                            and re.search(r"(?:SQLState|SQLSTATE|SQL state)\s*:?\s*55P03\b", transcript),
                            "Candidate startup did not report the expiration DDL lock timeout (55P03)")
                    evidence("refused migration", {"database": database, "lock": "SHARE",
                             "lock_timeout_ms": 250, "sqlstate": "55P03", "http_ready": False,
                             "exit_code": process.returncode, "seconds": elapsed})
                else:
                    require(ready, f"{'Candidate' if candidate else 'v1'} did not become ready on {database}")
                    evidence("readiness", {"database": database, "artifact": "candidate" if candidate
                             else "baseline", "seconds": elapsed})
                yield port, origin
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)

    @contextmanager
    def hold_share(self, database):
        with subprocess.Popen([*PSQL, "-c", "BEGIN; LOCK TABLE public.short_links IN SHARE MODE",
                               "-c", self.identity_sql, "-f", "-"], env=self.pg_env(database),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True) as blocker:
            try:
                readable, _, _ = select.select([blocker.stdout], [], [], 8)
                require(bool(readable), "Timed out acquiring the recovery target's SHARE lock")
                identity = blocker.stdout.readline().strip()
                require(bool(identity), "Could not acquire the recovery target's SHARE lock")
                self.check_identity(database, identity)
                yield
                require(blocker.poll() is None, "The SHARE lock session exited prematurely")
            finally:
                blocker.stdin.close()  # EOF rolls back the lock holder's transaction.
                try:
                    blocker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    blocker.kill()
                    blocker.wait(timeout=5)

    @staticmethod
    def json_response(reply, status):
        require(reply[0] == status, f"Expected HTTP {status}, got {reply[0]}")
        require(reply[1].get_content_type() == "application/json", "Expected application/json")
        return json.loads(reply[2])

    @staticmethod
    def no_store(headers):
        require("no-store" in [item.strip().lower() for item in
                              headers.get("Cache-Control", "").split(",")], "Expected no-store")

    def redirect(self, port, code, destination):
        status, headers, _ = self.request(port, "GET", f"/{code}")
        require(status == 302 and headers.get_all("Location") == [destination],
                f"Expected 302 to original destination for {code}, got {status}")
        self.no_store(headers)
        evidence("redirect response", {"status": status, "code": code, "location": destination,
                                       "cache_control": headers["Cache-Control"]})

    def analytics(self, port, counts):
        for code, count in zip(self.codes, counts):
            actual = self.json_response(self.request(port, "GET", f"{CREATE_PATH}/{code}/analytics"), 200)
            require(actual == {"code": code, "redirectCount": count}
                    and type(actual["redirectCount"]) is int, "Unexpected analytics response")
            evidence("analytics response", {"status": 200, "body": actual})

    def prepare_restores(self):
        with self.launch(self.source) as (port, origin):
            self.schema(self.source)
            require(self.rows(self.source) == {}, "Expected zero rows after v1 initialization")
            evidence("v1 initialized rows", {})
            self.codes = []
            for destination in DESTINATIONS:
                result = self.json_response(self.request(port, "POST", CREATE_PATH, {"url": destination}), 201)
                code = result.get("code", "")
                require(isinstance(code, str) and re.fullmatch(r"[0-9A-Za-z]{8}", code)
                        and code not in self.codes and result == {
                            "code": code, "url": destination, "shortUrl": f"{origin}/{code}",
                        }, "Unexpected v1 create response")
                self.codes.append(code)
                evidence("v1 create response", {"status": 201, "body": result})
            for _ in range(2):
                self.redirect(port, self.codes[0], DESTINATIONS[0])
            self.analytics(port, (2, 0))
            self.check_rows(self.source, (2, 0))

        dump = self.directory / "pre-upgrade.dump"
        self.check_identity(self.source)
        self.pg(self.source, ["pg_dump", "--no-password", "--format=custom", "--file", str(dump)])
        evidence("backup after v1 shutdown", {"source": self.source, "format": "custom",
                                                "bytes": dump.stat().st_size})
        for database in (self.success, self.recovery):
            self.check_identity(database)
            self.assert_empty(database)
            self.pg(database, ["pg_restore", "--no-password", "--exit-on-error", "--no-owner",
                               "--no-privileges", "--dbname", database, str(dump)])
            evidence("pre-upgrade restore", {"source": self.source, "target": database})
            self.schema(database)
            self.check_rows(database, (2, 0))


class ExpirationUpgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from contextlib import ExitStack

        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.fixture = UpgradeFixture(stack)
        cls.fixture.provision()
        cls.fixture.prepare_restores()

    def test_upgrade_preserves_links_and_expiration_across_restart(self):
        f = self.fixture
        code, control = f.codes
        f.set_clock(BEFORE)
        with f.launch(f.success, candidate=True) as (port, _):
            f.schema(f.success, upgraded=True)
            f.check_rows(f.success, (2, 0))
            self.assertEqual(f.expirations(f.success), {})
            patched = f.json_response(f.request(port, "PATCH", f"{CREATE_PATH}/{code}",
                                               {"expiresAt": EXPIRY}, bearer=f.token), 200)
            self.assertEqual(patched, {"code": code, "expiresAt": EXPIRY})
            evidence("PATCH response", {"status": 200, "body": patched, "clock": BEFORE})
            f.check_rows(f.success, (2, 0))
            self.assertEqual(f.expirations(f.success), {code: EXPIRY})
            f.redirect(port, code, DESTINATIONS[0])
            f.check_rows(f.success, (3, 0))

        f.set_clock(EXPIRY)
        evidence("candidate restart on same restored database", {"database": f.success,
                                                                  "before": BEFORE, "at": EXPIRY})
        with f.launch(f.success, candidate=True) as (port, _):
            f.check_rows(f.success, (3, 0))
            self.assertEqual(f.expirations(f.success), {code: EXPIRY})
            evidence("persisted expirations after restart", f.expirations(f.success))
            expired = f.request(port, "GET", f"/{code}")
            body = f.json_response(expired, 410)
            self.assertEqual(body, {"error": "expired"})
            self.assertIsNone(expired[1].get("Location"))
            f.no_store(expired[1])
            evidence("deadline response", {"status": 410, "body": body, "location": None,
                                           "cache_control": expired[1]["Cache-Control"], "clock": EXPIRY})
            f.check_rows(f.success, (3, 0))
            f.redirect(port, control, DESTINATIONS[1])
            f.analytics(port, (3, 1))
        f.schema(f.success, upgraded=True)
        f.check_rows(f.success, (3, 1))
        self.assertEqual(f.expirations(f.success), {code: EXPIRY})
        f.check_rows(f.source, (2, 0))

    def test_failed_upgrade_rolls_back_and_v1_recovers(self):
        f = self.fixture
        f.set_clock(BEFORE)
        with f.hold_share(f.recovery):
            with f.launch(f.recovery, candidate=True, fail_migration=True):
                pass
        started = time.monotonic()
        f.schema(f.recovery)
        f.check_rows(f.recovery, (2, 0))
        with f.launch(f.recovery) as (port, _):
            f.analytics(port, (2, 0))
            for code, destination in zip(f.codes, DESTINATIONS):
                f.redirect(port, code, destination)
            f.analytics(port, (3, 1))
        f.schema(f.recovery)
        f.check_rows(f.recovery, (3, 1))
        f.check_rows(f.source, (2, 0))
        evidence("tested recovery", {"database": f.recovery, "initial_counts": [2, 0],
                 "final_counts": [3, 1], "seconds_after_lock_release": round(time.monotonic() - started, 3),
                 "path": "PostgreSQL statement rollback followed by old-JAR restart on second restore",
                 "additional_restore_after_failure": False})
