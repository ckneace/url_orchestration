"""Supplemental HTTP and PostgreSQL checks for the packaged shortener."""

from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import unittest

from test_greenfield_contract import (
    CREATE_PATH, HOST, PSQL, require_test_database, stored_rows,
)


JSON_HEADERS = {"Content-Type": "application/json"}


def url_body(url):
    return json.dumps({"url": url}, ensure_ascii=False).encode("utf-8")


def chunks(body):
    return (body[offset:offset + 1024] for offset in range(0, len(body), 1024))


class ShortenerLimits(unittest.TestCase):
    def start_service(self, create_burst=32, read_burst=32):
        require_test_database()
        jar = Path(os.environ["URLSHORTENER_JAR"]).resolve(strict=True)
        directory = tempfile.TemporaryDirectory(dir=os.environ["URLSHORTENER_TEST_DIR"])
        self.addCleanup(directory.cleanup)
        with socket.socket() as listener:
            listener.bind((HOST, 0))
            self.port = listener.getsockname()[1]
        self.origin = f"http://localhost:{self.port}"
        env = {
            **{key: value for key, value in os.environ.items() if not key.startswith("SHORTENER_")},
            "SERVER_ADDRESS": HOST,
            "SERVER_PORT": str(self.port),
            "SHORTENER_PUBLIC_BASE_URL": self.origin,
            "SHORTENER_CREATE_BURST": str(create_burst),
            "SHORTENER_CREATE_REFILL_PER_MINUTE": "1",
            "SHORTENER_READ_BURST": str(read_burst),
            "SHORTENER_READ_REFILL_PER_MINUTE": "1",
        }
        log = Path(directory.name) / "service.log"
        with log.open("wb") as output:
            process = subprocess.Popen(
                ["java", "-jar", str(jar)], cwd=directory.name, env=env,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            )
        self.addCleanup(self.stop_service, process)
        deadline = time.monotonic() + 45
        while process.poll() is None and time.monotonic() < deadline:
            try:
                # Probe outside both quota groups.
                self.request("GET", "/__acceptance__/ready", timeout=1)
                return
            except (OSError, http.client.HTTPException):
                time.sleep(0.1)
        self.fail(f"Service did not start:\n{log.read_text(errors='replace')[-4000:]}")

    @staticmethod
    def stop_service(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def request(self, method, path, body=None, headers=None, *, chunked=False, timeout=10):
        with closing(http.client.HTTPConnection(HOST, self.port, timeout=timeout)) as client:
            client.request(method, path, body, headers or {}, encode_chunked=chunked)
            with client.getresponse() as response:
                return response.status, response.headers, response.read()

    def post(self, body, *, chunked=False, headers=None):
        return self.request(
            "POST", CREATE_PATH, chunks(body) if chunked else body,
            {**JSON_HEADERS, **(headers or {})}, chunked=chunked,
        )

    def assert_json(self, reply, status, expected):
        self.assertEqual(reply[0], status)
        self.assertEqual(reply[1].get_content_type(), "application/json")
        self.assertEqual(json.loads(reply[2]), expected)

    def assert_rejected(self, reply, status, error, before):
        self.assertEqual(stored_rows(), before)
        self.assert_json(reply, status, {"error": error})
        self.assertIsNone(reply[1].get("Location"))

    def assert_created(self, reply, destination):
        self.assertEqual(reply[0], 201)
        code = json.loads(reply[2])["code"]
        self.assertRegex(code, r"\A[0-9A-Za-z]{8}\Z")
        self.assert_json(reply, 201, {
            "code": code, "url": destination, "shortUrl": f"{self.origin}/{code}",
        })
        self.assertIn({"code": code, "destination": destination, "redirect_count": 0},
                      stored_rows())
        return code

    def assert_analytics(self, code, count):
        reply = self.request("GET", f"{CREATE_PATH}/{code}/analytics")
        self.assert_json(reply, 200, {"code": code, "redirectCount": count})
        self.assertIs(type(json.loads(reply[2])["redirectCount"]), int)

    def assert_redirect(self, code, destination):
        status, headers, _ = self.request("GET", f"/{code}?short_link_query=ignored")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("Location"), destination)
        directives = headers.get("Cache-Control", "").lower().split(",")
        self.assertIn("no-store", [directive.strip() for directive in directives])

    def seed_case_pair(self):
        prefix = secrets.token_hex(4)[:7]
        rows = {
            prefix + "A": "https://example.invalid/upper?version=1#top",
            prefix + "a": "https://example.invalid/lower?version=2#end",
        }
        # Codes are generated from hex and fixed suffixes. Destinations are test constants.
        values = ", ".join(f"('{code}', '{url}')" for code, url in rows.items())
        subprocess.run(
            [*PSQL, "-c", f"INSERT INTO public.short_links (code, destination) VALUES {values}"],
            check=True, timeout=10,
        )
        return rows, prefix + "B"

    def test_input_limits_and_invalid_destinations(self):
        self.start_service()
        prefix = "https://example.invalid/"
        remaining = 2048 - len(prefix.encode("utf-8"))
        destination = prefix + "é" * (remaining // 2) + "a" * (remaining % 2)
        self.assertEqual(len(destination.encode("utf-8")), 2048)
        self.assert_created(self.post(url_body(destination)), destination)

        small_url = prefix + "body-boundary"
        small_body = url_body(small_url)
        limit_body = small_body + b" " * (8192 - len(small_body))
        self.assertEqual(len(limit_body), 8192)
        for chunked in (False, True):
            with self.subTest(chunked=chunked):
                self.assert_created(self.post(limit_body, chunked=chunked), small_url)

        invalid = [
            ("2049 destination bytes", url_body(destination + "a")),
            ("missing field", b"{}"),
            ("non-string field", b'{"url":42}'),
            ("malformed JSON", b'{"url":'),
            ("malformed URI", url_body(prefix + "%ZZ")),
            ("relative URI", url_body("/relative")),
            ("unsupported scheme", url_body("ftp://example.invalid/file")),
            ("missing host", url_body("https:///file")),
            ("credentials", url_body("https://user:pass@example.invalid/file")),
        ]
        before = stored_rows()
        for label, body in invalid:
            with self.subTest(case=label):
                self.assert_rejected(self.post(body), 400, "invalid_request", before)
        for chunked in (False, True):
            with self.subTest(chunked=chunked, body_bytes=8193):
                self.assert_rejected(self.post(limit_body + b" ", chunked=chunked),
                                     413, "body_too_large", before)
        print(f"\nInput limits verified for 3 accepted and {len(invalid) + 2} rejected requests. "
              "Destination boundary was 2048 UTF-8 bytes. Declared and chunked body "
              "boundaries were 8192 and 8193 bytes. Create burst was 32.", flush=True)

    def test_create_and_shared_read_quotas(self):
        self.start_service(create_burst=1, read_burst=3)
        destinations, absent = self.seed_case_pair()
        code, destination = next(iter(destinations.items()))
        analytics = f"{CREATE_PATH}/{code}/analytics"
        before = stored_rows()
        self.assert_rejected(self.post(b"{}"), 400, "invalid_request", before)
        for forwarded_ip in ("192.0.2.1", "192.0.2.2"):
            with self.subTest(forwarded_ip=forwarded_ip):
                reply = self.post(url_body(destination), headers={
                    "X-Forwarded-For": forwarded_ip, "Forwarded": f"for={forwarded_ip}",
                })
                self.assert_rate_limited(reply, before)

        self.assert_rejected(self.request("GET", f"{CREATE_PATH}/{absent}/analytics"),
                             404, "not_found", before)
        self.assert_analytics(code, 0)
        self.assertEqual(stored_rows(), before)
        self.assert_redirect(code, destination)
        after = [dict(row, redirect_count=1) if row["code"] == code else row for row in before]
        self.assertEqual(stored_rows(), after)
        for path in (analytics, f"/{code}"):
            with self.subTest(path=path):
                self.assert_rate_limited(self.request("GET", path), after)
        print("\nQuotas verified with create burst 1, read burst 3, and refill 1/minute each. "
              "One invalid create spent the create token. A lookup miss, analytics read, "
              "and redirect spent the three read tokens. Four denials preserved rows and counts.",
              flush=True)

    def assert_rate_limited(self, reply, before):
        self.assert_rejected(reply, 429, "rate_limited", before)
        retry_after = reply[1].get("Retry-After", "")
        self.assertRegex(retry_after, r"\A[0-9]+\Z")
        self.assertGreater(int(retry_after), 0)

    def test_exact_case_routes_and_response_fields(self):
        self.start_service()
        self.assert_created(self.post(url_body("https://example.invalid/created"), headers={
            "Host": "different.invalid", "X-Forwarded-Host": "forwarded.invalid",
        }), "https://example.invalid/created")
        destinations, absent = self.seed_case_pair()
        upper, lower = destinations
        for code in (upper, lower, upper):
            self.assert_redirect(code, destinations[code])
        expected_counts = {upper: 2, lower: 1}
        for code, count in expected_counts.items():
            self.assert_analytics(code, count)
        before = stored_rows()
        self.assertEqual({row["code"]: (row["destination"], row["redirect_count"])
                          for row in before if row["code"] in destinations},
                         {code: (destinations[code], count)
                          for code, count in expected_counts.items()})
        for path in (f"/{absent}", f"{CREATE_PATH}/{absent}/analytics"):
            with self.subTest(path=path):
                self.assert_rejected(self.request("GET", path), 404, "not_found", before)
        print("\nExact-case routing verified for 2 seeded rows, 3 redirects, 2 analytics reads, "
              "and 2 lookup misses. PostgreSQL retained counts of 2 and 1.", flush=True)
