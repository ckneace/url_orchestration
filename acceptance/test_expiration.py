"""Packaged HTTP and PostgreSQL acceptance checks for operator-managed expiration."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import http.client
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import tempfile
import threading
import time
import unittest

from test_greenfield_contract import CREATE_PATH, HOST, PSQL, require_test_database
from test_shortener_limits import JSON_HEADERS, chunks, url_body


BEFORE = "2035-06-01T12:00:00.123455Z"
EXPIRY = "2035-06-01T12:00:00.123456Z"
DESTINATION = "https://example.invalid/expiration?edition=1#top"
CONTROL = "https://example.invalid/case-control"
NULL_BODY = b'{"expiresAt":null}'


class ExpirationAcceptance(unittest.TestCase):
    def setUp(self):
        require_test_database()
        self.jar = Path(os.environ["URLSHORTENER_JAR"]).resolve(strict=True)
        self.db_env = {**os.environ, "PGCONNECT_TIMEOUT": "3",
                       "PGOPTIONS": "-c statement_timeout=4000 -c lock_timeout=3000"}
        self.assertEqual(self.sql("SELECT current_database(), current_user, "
                                  "host(inet_server_addr()), inet_server_port()"), "|".join([
            os.environ["SHORTENER_TEST_DATABASE"], os.environ["SPRING_DATASOURCE_USERNAME"],
            HOST, os.environ["PGPORT"],
        ]))
        directory = tempfile.TemporaryDirectory(dir=os.environ["URLSHORTENER_TEST_DIR"])
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.clock = self.directory / "clock.txt"
        self.set_clock(BEFORE)
        self.token = secrets.token_urlsafe(32)
        self.process = None
        self.addCleanup(self.stop_service)

    def sql(self, statement):
        return subprocess.run([*PSQL, "-c", statement], env=self.db_env, check=True,
                              capture_output=True, text=True, timeout=7).stdout.strip()

    def set_clock(self, instant):
        staging = self.clock.with_suffix(".next")
        staging.write_text(instant + "\n", encoding="utf-8")
        staging.replace(self.clock)

    def start_service(self, *, management="configured", burst=64, lock_ms=5000):
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            self.port = listener.getsockname()[1]
        self.origin = f"http://{HOST}:{self.port}"
        env = {
            **{key: value for key, value in os.environ.items() if not key.startswith("SHORTENER_")},
            "SERVER_ADDRESS": HOST,
            "SERVER_PORT": str(self.port),
            "SHORTENER_PUBLIC_BASE_URL": self.origin,
            "SPRING_PROFILES_ACTIVE": "expiration-test",
            "SHORTENER_TEST_CLOCK_FILE": str(self.clock),
            "SHORTENER_CREATE_BURST": str(burst),
            "SHORTENER_CREATE_REFILL_PER_MINUTE": "1",
            "SHORTENER_READ_BURST": "64",
            "SHORTENER_READ_REFILL_PER_MINUTE": "1",
            "SHORTENER_LOCK_TIMEOUT_MS": str(lock_ms),
        }
        if management != "unset":
            env["SHORTENER_OPERATOR_TOKEN"] = self.token if management == "configured" else ""
        with (self.directory / "service.log").open("ab") as log:
            self.process = subprocess.Popen(
                ["java", "-jar", str(self.jar)], cwd=self.directory, env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 45
        while self.process.poll() is None and time.monotonic() < deadline:
            try:
                self.request("GET", "/__acceptance__/ready", timeout=1)
                return
            except (OSError, http.client.HTTPException):
                time.sleep(0.1)
        self.fail(f"Service did not become ready (exit={self.process.poll()})")

    def stop_service(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    def request(self, method, path, body=None, headers=None, *, chunked=False,
                duplicate_auth=False, timeout=12):
        with closing(http.client.HTTPConnection(HOST, self.port, timeout=timeout)) as client:
            if duplicate_auth:
                client.putrequest(method, path)
                for key, value in headers.items():
                    client.putheader(key, value)
                client.putheader("Authorization", headers["Authorization"])
                client.putheader("Content-Length", str(len(body)))
                client.endheaders(body)
            else:
                client.request(method, path, chunks(body) if chunked else body,
                               headers or {}, encode_chunked=chunked)
            with client.getresponse() as response:
                return response.status, response.headers, response.read()

    def patch(self, code, body=NULL_BODY, *, auth="valid", media="application/json", chunked=False):
        headers = {"Content-Type": media}
        if auth != "missing":
            headers["Authorization"] = {
                "malformed": "Bearer", "wrong": "Bearer " + secrets.token_urlsafe(32),
            }.get(auth, "Bearer " + self.token)
        return self.request("PATCH", f"{CREATE_PATH}/{code}", body, headers,
                            chunked=chunked, duplicate_auth=auth == "duplicate")

    def assert_json(self, reply, status, expected):
        self.assertEqual(reply[0], status)
        self.assertEqual(reply[1].get_content_type(), "application/json")
        self.assertEqual(json.loads(reply[2]), expected)

    def assert_error(self, reply, status, identifier):
        self.assert_json(reply, status, {"error": identifier})
        self.assertIsNone(reply[1].get("Location"))

    def assert_rate_limited(self, reply):
        self.assert_error(reply, 429, "rate_limited")
        seconds = reply[1].get("Retry-After", "")
        self.assertRegex(seconds, r"\A[0-9]+\Z")
        self.assertGreater(int(seconds), 0)

    def assert_no_store(self, reply):
        self.assertIn("no-store", [value.strip() for value in
                                  reply[1].get("Cache-Control", "").lower().split(",")])

    def assert_redirect(self, reply, destination=DESTINATION):
        self.assertEqual(reply[0], 302)
        self.assertEqual(reply[1].get("Location"), destination)
        self.assert_no_store(reply)

    def assert_expired(self, reply):
        self.assert_error(reply, 410, "expired")
        self.assert_no_store(reply)

    def assert_analytics(self, code, count):
        reply = self.request("GET", f"{CREATE_PATH}/{code}/analytics")
        self.assert_json(reply, 200, {"code": code, "redirectCount": count})
        self.assertIs(type(json.loads(reply[2])["redirectCount"]), int)

    def delete_codes(self, *codes):
        literals = ",".join(f"'{code}'" for code in codes)
        self.sql(f"DELETE FROM public.short_links WHERE code IN ({literals})")

    def create(self):
        reply = self.request("POST", CREATE_PATH, url_body(DESTINATION), JSON_HEADERS)
        self.assertEqual(reply[0], 201)
        code = json.loads(reply[2])["code"]
        self.assertRegex(code, r"\A[0-9A-Za-z]{8}\Z")
        self.addCleanup(self.delete_codes, code)
        self.assert_json(reply, 201, {"code": code, "url": DESTINATION,
                                      "shortUrl": f"{self.origin}/{code}"})
        self.assertEqual(self.state(code), ([{"code": code, "destination": DESTINATION,
                                             "redirect_count": 0}], []))
        return code

    def seed_pair(self):
        prefix = secrets.token_hex(4)[:7]
        upper, lower, absent = (prefix + suffix for suffix in "AaB")
        self.assertEqual(self.state(absent), ([], []))
        self.sql("INSERT INTO public.short_links(code, destination, redirect_count) VALUES "
                 f"('{upper}', '{DESTINATION}', 2), ('{lower}', '{CONTROL}', 0)")
        self.addCleanup(self.delete_codes, upper, lower)
        return upper, lower, absent

    def state(self, *codes):
        literals = ",".join(f"'{code}'" for code in codes)
        result = self.sql(f"""
            SELECT json_build_array(
              ARRAY(SELECT row_to_json(s) FROM public.short_links s
                    WHERE s.code IN ({literals}) ORDER BY s.code),
              ARRAY(SELECT json_build_array(code,
                           to_char(expires_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"'))
                    FROM public.short_link_expirations
                    WHERE code IN ({literals}) ORDER BY code))
        """)
        parents, expirations = json.loads(result)
        return parents, expirations

    def set_expiry(self, code, instant):
        reply = self.patch(code, json.dumps({"expiresAt": instant}).encode("ascii"))
        self.assert_json(reply, 200, {"code": code, "expiresAt": instant})

    @contextmanager
    def hold_parent(self, code):
        # Keep this psql session open after SELECT FOR UPDATE, then release with EOF.
        lock = ("BEGIN; SET LOCAL idle_in_transaction_session_timeout = '20s'; "
                f"SELECT code FROM public.short_links WHERE code = '{code}' FOR UPDATE")
        blocker = subprocess.Popen(
            [*PSQL, "-c", lock, "-c", "SELECT pg_backend_pid()", "-f", "-"],
            env=self.db_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        try:
            self.assertTrue(select.select([blocker.stdout], [], [], 5)[0], "No row-lock marker")
            self.assertEqual(blocker.stdout.readline().strip(), code)
            pid = int(blocker.stdout.readline().strip())
            self.assertGreater(pid, 0)
            yield pid
        finally:
            blocker.stdin.close()
            try:
                self.assertEqual(blocker.wait(timeout=5), 0)
            except subprocess.TimeoutExpired:
                blocker.kill()
                blocker.wait(timeout=5)
                raise
            finally:
                blocker.stdout.close()

    def test_management_authorization(self):
        for setting in ("unset", "empty"):
            with self.subTest(setting=setting):
                self.start_service(management=setting)
                try:
                    code, peer, absent = self.seed_pair()
                    before = self.state(code, peer, absent)
                    self.assert_error(self.patch(code, b"{"), 503, "management_unavailable")
                    self.assertEqual(self.state(code, peer, absent), before)
                    self.assert_error(self.request("POST", CREATE_PATH,
                                                    b'{"url":"https://example.invalid/","expiresAt":null}',
                                                    JSON_HEADERS), 400, "invalid_request")
                    created = self.create()
                    self.assert_redirect(self.request("GET", f"/{created}"))
                    self.assert_analytics(created, 1)
                    self.assertEqual(self.state(created)[0][0]["redirect_count"], 1)
                finally:
                    self.stop_service()
        self.start_service(burst=1)
        code, peer, absent = self.seed_pair()
        before = self.state(code, peer, absent)
        for target in (code, absent):
            for auth in ("missing", "malformed", "duplicate", "wrong"):
                with self.subTest(existing=target == code, auth=auth):
                    reply = self.patch(target, b"{", auth=auth)
                    self.assert_error(reply, 401, "unauthorized")
                    self.assertEqual(reply[1].get_all("WWW-Authenticate"), ["Bearer"])
        self.assertEqual(self.state(code, peer, absent), before)
        self.create()
        self.assert_rate_limited(self.request("POST", CREATE_PATH, url_body(DESTINATION), JSON_HEADERS))
        print("\nManagement: 2 disabled PATCH 503s and 8 rejected PATCH 401s preserved owned rows. "
              "Burst 1 still admitted POST 201, then returned 429. Both disabled launches "
              "served public POST 201, GET 302 and analytics 200 at count 1.", flush=True)

    def test_exact_case_set_replace_renew_and_clear(self):
        self.start_service()
        self.assertEqual(self.sql("""
            SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                   a.atthasdef, coalesce(c.collname, '')
            FROM pg_attribute a LEFT JOIN pg_collation c ON c.oid = a.attcollation
            WHERE a.attrelid = 'public.short_link_expirations'::regclass
              AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attname
        """).splitlines(), ["code|character varying(8)|t|f|C",
                             "expires_at|timestamp(6) with time zone|t|f|"])
        self.assertEqual(self.sql("""
            SELECT count(*), count(*) FILTER (WHERE contype = 'p' AND conkey = ARRAY[1]::smallint[]),
                   count(*) FILTER (WHERE contype = 'f' AND conkey = ARRAY[1]::smallint[]
                      AND confrelid = 'public.short_links'::regclass AND confkey = ARRAY[1]::smallint[]
                      AND confdeltype = 'c')
            FROM pg_constraint WHERE conrelid = 'public.short_link_expirations'::regclass
              AND contype IN ('p', 'f')
        """), "2|1|1")
        self.assertEqual(self.sql("SELECT count(*) FROM pg_index "
                                  "WHERE indrelid = 'public.short_link_expirations'::regclass"), "1")
        self.create()
        code, peer, absent = self.seed_pair()
        parents, children = self.state(code, peer, absent)
        self.assertEqual(children, [])
        for instant, stored in (
            (EXPIRY, EXPIRY),
            ("2036-01-02T03:04:05Z", "2036-01-02T03:04:05.000000Z"),
            ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00.000000Z"),
            ("9999-12-31T23:59:59.999999Z", "9999-12-31T23:59:59.999999Z"),
        ):
            with self.subTest(instant=instant):
                self.set_expiry(code, instant)
                self.assertEqual(self.state(code, peer, absent), (parents, [[code, stored]]))
                if instant.startswith("0001"):
                    self.assert_expired(self.request("GET", f"/{code}"))
                    self.assert_analytics(code, 2)
        for _ in range(2):
            self.set_expiry(code, None)
            self.assertEqual(self.state(code, peer, absent), (parents, []))
        print("\nExact case: 4 PATCH sets/replacements and 2 clears returned 200. "
              "One child at microsecond precision or no child was verified after each write. "
              "Both parent destinations and counts 2/0 were preserved. Past expiry returned 410.", flush=True)

    def test_patch_json_and_body_limits(self):
        self.start_service()
        code, peer, absent = self.seed_pair()
        self.set_expiry(code, EXPIRY)
        original = self.state(code, peer, absent)
        invalid = {
            "malformed": b'{"expiresAt":', "invalid UTF-8": b'{"expiresAt":"\xff"}',
            "missing": b'{}', "duplicate": b'{"expiresAt":null,"expiresAt":null}',
            "extra": b'{"expiresAt":null,"url":"https://example.invalid"}',
            "number": b'{"expiresAt":42}', "trailing": NULL_BODY + b' {}',
            "scalar": b'null',
        }
        for timestamp in (
            "0000-01-01T00:00:00Z", "10000-01-01T00:00:00Z", "2035-02-29T12:00:00Z",
            "2035-06-01T24:00:00Z", "2035-06-01T12:00:60Z", "2035-06-01T12:00:00+00:00",
            "2035-06-01T12:00:00.1234567Z", "2035-06-01T12:00:00", "2035-06-01T12:00:00z",
        ):
            invalid[timestamp] = json.dumps({"expiresAt": timestamp}).encode("ascii")
        for label, body in invalid.items():
            with self.subTest(case=label):
                self.assert_error(self.patch(code, body), 400, "invalid_request")
                self.assertEqual(self.state(code, peer, absent), original)
        self.assert_error(self.patch(code, media="text/plain"), 415, "unsupported_media_type")
        self.assertEqual(self.state(code, peer, absent), original)
        self.assert_error(self.patch(absent), 404, "not_found")
        self.assertEqual(self.state(code, peer, absent), original)
        limit = NULL_BODY.ljust(8192, b" ")
        for streamed in (False, True):
            with self.subTest(streamed=streamed):
                self.set_expiry(code, EXPIRY)
                self.assert_error(self.patch(code, limit + b" ", chunked=streamed), 413, "body_too_large")
                self.assertEqual(self.state(code, peer, absent), original)
                self.assert_json(self.patch(code, limit, chunked=streamed), 200,
                                 {"code": code, "expiresAt": None})
                self.assertEqual(self.state(code, peer, absent), (original[0], []))
        print(f"\nBody limits: {len(invalid)} rejected with 400, 1 with 415, 1 with 404. "
              "Both framing modes accepted 8192 bytes with 200 and rejected 8193 with 413. "
              "Rejected writes preserved parent counts 2/0 and the existing expiry.", flush=True)

    def test_patch_shares_post_quota_before_parsing_and_lookup(self):
        self.start_service(burst=2)
        code, peer, absent = self.seed_pair()
        created = self.create()
        before = self.state(code, peer, absent, created)
        self.assert_error(self.patch(code, b"{"), 400, "invalid_request")
        self.assertEqual(self.state(code, peer, absent, created), before)
        self.assert_rate_limited(self.patch(code, b"{"))
        self.assert_rate_limited(self.patch(absent))
        self.assert_rate_limited(self.request("POST", CREATE_PATH, url_body(DESTINATION), JSON_HEADERS))
        self.assertEqual(self.state(code, peer, absent, created), before)
        print("\nShared write burst 2: POST 201 and malformed authorized PATCH 400 spent the tokens. "
              "Three further writes returned 429 with Retry-After and no mutation.", flush=True)

    def test_patch_parent_lock_timeout_then_recovery(self):
        self.start_service(lock_ms=250)
        code, peer, _ = self.seed_pair()
        self.set_expiry(code, EXPIRY)
        before = self.state(code, peer)
        with self.hold_parent(code):
            started = time.monotonic()
            reply = self.patch(code)
            elapsed = time.monotonic() - started
            self.assert_error(reply, 503, "storage_busy")
            self.assertLessEqual(elapsed, 2.250)
            self.assertEqual(self.state(code, peer), before)
        self.set_expiry(code, None)
        self.assertEqual(self.state(code, peer), (before[0], []))
        print(f"\nPATCH lock timeout: 503 in {elapsed:.3f}s at 250 ms configured lock timeout, "
              "parents 2/0 and child unchanged. After release, PATCH 200 cleared child.", flush=True)

    def test_patch_child_mutation_failure_then_recovery(self):
        self.start_service()
        code, peer, _ = self.seed_pair()
        self.set_expiry(code, EXPIRY)
        before = self.state(code, peer)
        name = "acceptance_expiry_" + secrets.token_hex(8)
        self.sql(f"""
            CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'acceptance child mutation failure'; END;
            $$;
            CREATE TRIGGER {name} BEFORE DELETE ON public.short_link_expirations
                FOR EACH ROW WHEN (OLD.code = '{code}') EXECUTE FUNCTION public.{name}()
        """)
        try:
            started = time.monotonic()
            reply = self.patch(code)
            elapsed = time.monotonic() - started
            self.assert_error(reply, 500, "internal_error")
            self.assertEqual(self.state(code, peer), before)
        finally:
            self.sql(f"DROP TRIGGER {name} ON public.short_link_expirations; "
                     f"DROP FUNCTION public.{name}()")
        self.set_expiry(code, None)
        self.assertEqual(self.state(code, peer), (before[0], []))
        print(f"\nPATCH trigger refusal: 500 in {elapsed:.3f}s, parents 2/0 and child unchanged. "
              "After removing the row-scoped trigger, PATCH 200 cleared child.", flush=True)

    def test_patch_races_redirects(self):
        self.set_clock(EXPIRY)
        self.start_service(lock_ms=10000)
        code, peer, _ = self.seed_pair()
        before, children = self.state(code, peer)
        self.assertEqual(children, [])
        gate = threading.Barrier(9, timeout=5)

        def redirect(index):
            if index < 8:
                gate.wait()
            return self.request("GET", f"/{code}")

        def expire():
            gate.wait()
            return self.patch(code, json.dumps({"expiresAt": EXPIRY}).encode("ascii"))

        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=8) as readers, ThreadPoolExecutor(max_workers=1) as writer:
            reads = [readers.submit(redirect, i) for i in range(32)]
            write = writer.submit(expire)
            self.assert_json(write.result(), 200, {"code": code, "expiresAt": EXPIRY})
            live = 0
            for future in reads:
                reply = future.result()
                if reply[0] == 302:
                    self.assert_redirect(reply)
                    live += 1
                else:
                    self.assert_expired(reply)
        elapsed = time.monotonic() - started
        expected = [dict(row, redirect_count=2 + live) if row["code"] == code else row for row in before]
        self.assertEqual(self.state(code, peer), (expected, [[code, EXPIRY]]))
        self.assert_expired(self.request("GET", f"/{code}"))
        self.assert_analytics(code, 2 + live)
        self.assertEqual(self.state(code, peer), (expected, [[code, EXPIRY]]))
        print(f"\nRace at {EXPIRY}: PATCH 200 and 32 GETs with 8 readers/1 writer in {elapsed:.3f}s. "
              f"302={live}, 410={32 - live}, persisted count 2 -> {2 + live}. "
              "Later GET 410 and analytics 200 left that count unchanged.", flush=True)

    def test_redirect_waits_across_expiry(self):
        self.start_service(lock_ms=10000)
        code, peer, _ = self.seed_pair()
        self.set_expiry(code, EXPIRY)
        before = self.state(code, peer)
        with ThreadPoolExecutor(max_workers=1) as reader:
            with self.hold_parent(code) as blocker:
                started = time.monotonic()
                pending = reader.submit(self.request, "GET", f"/{code}")
                deadline = started + 5
                while time.monotonic() < deadline:
                    blocked = self.sql("SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                                       f"WHERE {blocker} = ANY(pg_blocking_pids(pid)))")
                    if blocked == "t":
                        break
                    self.assertFalse(pending.done(), "Redirect completed before lock wait was observed")
                    time.sleep(0.025)
                else:
                    self.fail("PostgreSQL did not report a redirect blocked by the fixture transaction")
                self.assertFalse(pending.done())
                self.set_clock(EXPIRY)
                observed = time.monotonic() - started
            released = time.monotonic() - started
            self.assertLess(released, 10)
            self.assert_expired(pending.result())
        elapsed = time.monotonic() - started
        self.assertEqual(self.state(code, peer), before)
        self.set_expiry(code, None)
        self.assertEqual(self.state(code, peer), (before[0], []))
        self.assert_redirect(self.request("GET", f"/{code}"))
        expected = [dict(row, redirect_count=3) if row["code"] == code else row for row in before[0]]
        self.assertEqual(self.state(code, peer), (expected, []))
        self.assert_analytics(code, 3)
        print(f"\nWait across expiry: PostgreSQL blocker confirmed and clock {BEFORE} -> {EXPIRY} "
              f"at {observed:.3f}s, lock released at {released:.3f}s, GET 410 after {elapsed:.3f}s "
              "left count 2. PATCH clear 200, then GET 302 committed count 3.", flush=True)
