"""Operator-owned HTTP checks for a generated JAR and a disposable PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import http.client
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit


HOST = "127.0.0.1"
CREATE_PATH = "/api/urls"
LOCK_TIMEOUT_MS = 250
SCHEDULING_MARGIN_SECONDS = 2


PSQL = ["psql", "-X", "--no-password", "-qAt", "-v", "ON_ERROR_STOP=1"]


def require_test_database():
    database = os.environ.get("SHORTENER_TEST_DATABASE")
    host = os.environ.get("PGHOST")
    port = os.environ.get("PGPORT")
    expected_url = f"jdbc:postgresql://{host}:{port}/{database}"
    if (not database or database != os.environ.get("PGDATABASE") or not port
            or host != HOST or os.environ.get("PGHOSTADDR", HOST) != HOST
            or os.environ.get("SPRING_DATASOURCE_URL") != expected_url):
        raise RuntimeError("Run acceptance through validation with an isolated PostgreSQL test database")


def stored_rows():
    result = subprocess.run(
        [*PSQL, "-c", "SELECT row_to_json(s) FROM public.short_links AS s ORDER BY code"],
        check=True, stdout=subprocess.PIPE, text=True, timeout=10,
    )
    return [json.loads(line) for line in result.stdout.splitlines()]


@contextmanager
def block_writes():
    # SHARE conflicts with INSERT and UPDATE. Keep one psql session in its transaction.
    take_lock = "BEGIN; SET LOCAL lock_timeout = '5s'; LOCK TABLE public.short_links IN SHARE MODE"
    with subprocess.Popen([*PSQL, "-c", take_lock, "-c", "SELECT 'locked'", "-f", "-"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as blocker:
        try:
            readable, _, _ = select.select([blocker.stdout], [], [], 10)
            if not readable or blocker.stdout.readline().strip() != "locked":
                raise RuntimeError("Could not acquire the test database lock")
            yield
        finally:
            # EOF ends the session and rolls back the transaction, releasing the lock.
            blocker.stdin.close()
            try:
                blocker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                blocker.kill()
                blocker.wait()
                raise


class GreenfieldContract(unittest.TestCase):
    def setUp(self):
        require_test_database()
        self.jar = Path(os.environ["URLSHORTENER_JAR"]).resolve(strict=True)
        directory = tempfile.TemporaryDirectory(dir=os.environ["URLSHORTENER_TEST_DIR"])
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            self.port = listener.getsockname()[1]
        self.origin = f"http://localhost:{self.port}"
        self.process = None
        self.addCleanup(self.stop_service)

    def start_service(self, lock_timeout_ms=None):
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("SHORTENER_")},
            "SERVER_ADDRESS": HOST,
            "SERVER_PORT": str(self.port),
            "SHORTENER_PUBLIC_BASE_URL": self.origin,
        }
        if lock_timeout_ms is not None:
            env["SHORTENER_LOCK_TIMEOUT_MS"] = str(lock_timeout_ms)
        log = self.directory / "service.log"
        with log.open("ab") as output:
            self.process = subprocess.Popen(
                ["java", "-jar", str(self.jar)], cwd=self.directory, env=env,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 45
        while self.process.poll() is None and time.monotonic() < deadline:
            try:
                self.request("GET", "/", timeout=1)
                return
            except (OSError, http.client.HTTPException):
                time.sleep(0.1)
        self.fail(f"Service did not start:\n{log.read_text(errors='replace')[-4000:]}")

    def stop_service(self):
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def request(self, method, path, body=None, headers=None, timeout=10, authority=None):
        # http.client returns the redirect itself and never follows Location.
        host = authority or f"{HOST}:{self.port}"
        with closing(http.client.HTTPConnection(host, timeout=timeout)) as client:
            client.request(method, path, body, headers or {})
            response = client.getresponse()
            return response.status, response.headers, response.read()

    def json_response(self, reply, expected_status):
        status, headers, body = reply
        self.assertEqual(status, expected_status, body)
        self.assertEqual(headers.get_content_type(), "application/json")
        result = json.loads(body)
        self.assertIsInstance(result, dict)
        return result

    def post_url(self, url, headers=None):
        return self.request("POST", CREATE_PATH, json.dumps({"url": url}),
                            {"Content-Type": "application/json", **(headers or {})})

    def assert_error(self, reply, status):
        error = self.json_response(reply, status).get("error")
        self.assertIsInstance(error, str)
        self.assertTrue(error.strip())

    def create(self, url, headers=None):
        result = self.json_response(self.post_url(url, headers), 201)
        self.assertEqual(result.get("url"), url)
        self.assertRegex(result["code"], r"\A[0-9A-Za-z]{8}\Z")
        return result

    def count(self, code):
        result = self.json_response(self.request("GET", f"{CREATE_PATH}/{code}/analytics"), 200)
        self.assertEqual(result.get("code"), code)
        self.assertIs(type(result.get("redirectCount")), int)
        return result["redirectCount"]

    def assert_redirect(self, reply, destination):
        status, headers, body = reply
        self.assertEqual(status, 302, body)
        self.assertEqual(headers.get("Location"), destination)
        directives = headers.get("Cache-Control", "").lower().split(",")
        self.assertIn("no-store", [directive.strip() for directive in directives])

    def test_returned_short_url_and_click_semantics(self):
        self.start_service()
        contacted = threading.Event()

        class Destination(socketserver.BaseRequestHandler):
            def handle(self):
                contacted.set()

        with socketserver.TCPServer((HOST, 0), Destination) as trap:
            thread = threading.Thread(target=trap.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                destination = f"http://{HOST}:{trap.server_address[1]}/item?q=first#details"
                link = self.create(destination, {"Host": "other.invalid",
                                                 "X-Forwarded-Host": "proxy.invalid"})
                code = link["code"]
                self.assertEqual(link.get("shortUrl"), f"{self.origin}/{code}")
                short_url = urlsplit(link["shortUrl"])
                self.assertEqual(self.count(code), 0)
                status, headers, _ = self.request("HEAD", short_url.path)
                self.assertEqual(status, 405)
                self.assertIn("GET", [method.strip() for method in headers.get("Allow", "").split(",")])
                self.assertEqual(self.count(code), 0)
                self.assert_redirect(self.request("GET", short_url.path, authority=short_url.netloc), destination)
                self.assert_redirect(self.request("GET", short_url.path + "?campaign=second"), destination)
                self.assertEqual(self.count(code), 2)
                self.stop_service()
                self.assertFalse(contacted.is_set(), "The service connected to the destination")
            finally:
                trap.shutdown()
                thread.join()

    def test_concurrent_redirects_survive_restart(self):
        self.start_service()
        destination = "https://example.invalid/article?edition=1#top"
        code = self.create(destination)["code"]
        path = f"/{code}"
        starting_count = self.count(code)
        with ThreadPoolExecutor(max_workers=8) as pool:
            replies = [pool.submit(self.request, "GET", path) for _ in range(32)]
            for reply in replies:
                self.assert_redirect(reply.result(), destination)
        self.assertEqual(self.count(code), starting_count + 32)
        self.stop_service()
        self.start_service()
        self.assertEqual(self.count(code), starting_count + 32)

    def test_writer_contention_preserves_data_then_recovers(self):
        self.start_service(lock_timeout_ms=LOCK_TIMEOUT_MS)
        original_url = "https://example.invalid/original"
        next_url = "https://example.invalid/next"
        code = self.create(original_url)["code"]
        path = f"/{code}"
        initial_count = self.count(code)
        before = stored_rows()
        self.assertIn((code, original_url, initial_count),
                      [(row["code"], row["destination"], row["redirect_count"]) for row in before])
        with block_writes():
            for operation, send in (("create", lambda: self.post_url(next_url)),
                                    ("redirect", lambda: self.request("GET", path))):
                with self.subTest(operation=operation):
                    started = time.monotonic()
                    reply = send()
                    elapsed = time.monotonic() - started
                    self.assert_error(reply, 503)
                    self.assertIsNone(reply[1].get("Location"))
                    self.assertLessEqual(elapsed, LOCK_TIMEOUT_MS / 1000 + SCHEDULING_MARGIN_SECONDS)
        self.assertEqual(stored_rows(), before)
        self.assertEqual(self.count(code), initial_count)
        recovered = self.create(next_url)
        self.assertEqual(self.count(recovered["code"]), 0)
        self.assert_redirect(self.request("GET", path), original_url)
        self.assertEqual(self.count(code), initial_count + 1)

    def test_invalid_create_requests_leave_no_row(self):
        self.start_service()
        self.create("https://example.invalid/control")
        before = stored_rows()
        bodies = [
            ("text/plain", '{"url":"https://example.invalid/a"}', 415),
            ("application/json", '{"url":"https://example.invalid/a","url":"https://example.invalid/b"}', 400),
        ]
        for media_type, body, status in bodies:
            with self.subTest(media_type=media_type):
                reply = self.request("POST", CREATE_PATH, body, {"Content-Type": media_type})
                self.assert_error(reply, status)
                self.assertEqual(stored_rows(), before)
