"""Daily analytics checks against the packaged service and disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, timedelta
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

import test_expiration as expiration
from test_greenfield_contract import CREATE_PATH, HOST, PSQL


TODAY = '2035-06-08'
MIDNIGHT = TODAY + 'T00:00:00Z'
BEFORE_MIDNIGHT = '2035-06-07T23:59:59.999999Z'
DAILY_TABLE = 'public.short_link_daily_redirects'


def analytics_path(code):
    return f'{CREATE_PATH}/{code}/analytics'


def assert_analytics(test, reply, code, lifetime, today, counts):
    end = date.fromisoformat(today)
    dates = [(end - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]
    test.assertEqual(reply[0], 200)
    test.assertEqual(reply[1].get_content_type(), 'application/json')
    actual = json.loads(reply[2])
    test.assertEqual(actual, {
        'code': code,
        'redirectCount': lifetime,
        'days': [{'date': day, 'redirectCount': counts.get(day, 0)} for day in dates],
    })
    test.assertIs(type(actual['redirectCount']), int)
    for day in actual['days']:
        test.assertIs(type(day['redirectCount']), int)


@contextmanager
def packaged_service(directory, jar, request, settings, *, failed_migration=False):
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        port = listener.getsockname()[1]
    origin = f'http://{HOST}:{port}'
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('SPRING_', 'SHORTENER_', 'SERVER_', 'PG'))}
    env.update(settings, SERVER_ADDRESS=HOST, SERVER_PORT=str(port),
               SHORTENER_PUBLIC_BASE_URL=origin)
    with tempfile.TemporaryDirectory(dir=directory, prefix='launch-') as launch_dir:
        launch_dir = Path(launch_dir)
        log = launch_dir / 'service.log'
        jvm_args = []
        if failed_migration:
            jul = launch_dir / 'startup-errors.properties'
            jul.write_text('.level=INFO\norg.postgresql.util.ServerErrorMessage.level=FINEST\n',
                           encoding='utf-8')
            jvm_args.append(f'-Djava.util.logging.config.file={jul}')
        started = time.monotonic()
        with log.open('wb') as output:
            process = subprocess.Popen(['java', *jvm_args, '-jar', str(jar)], cwd=launch_dir,
                                       env=env, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT)
        try:
            ready = False
            while process.poll() is None and time.monotonic() - started < 45:
                try:
                    request(port, 'GET', '/__acceptance__/ready', timeout=0.5)
                    ready = True
                    break
                except (OSError, http.client.HTTPException):
                    time.sleep(0.05)
            if failed_migration:
                if ready or process.poll() in (None, 0):
                    raise AssertionError('Expected startup refusal before HTTP readiness')
                with log.open('rb') as output:
                    transcript = output.read(2_000_000).decode('utf-8', errors='replace')
                if ('schema-analytics.sql' not in transcript or 'lock timeout' not in transcript.lower()
                        or not re.search(r'SQL\s*state\s*:?\s*55P03\b', transcript, re.IGNORECASE)):
                    raise AssertionError('Expected schema-analytics.sql to fail with SQLSTATE 55P03')
                print(f'\nStartup refused before readiness in {time.monotonic() - started:.3f}s. '
                      'Parent SHARE, lock timeout 250 ms, SQLSTATE 55P03.', flush=True)
            elif not ready:
                raise AssertionError(f'Service did not become ready (exit={process.poll()})')
            yield port, origin
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def test_settings(url, username, password, clock, token, *, read_burst=128, lock_ms=5000):
    return {
        'SPRING_DATASOURCE_URL': url,
        'SPRING_DATASOURCE_USERNAME': username,
        'SPRING_DATASOURCE_PASSWORD': password,
        'SPRING_PROFILES_ACTIVE': 'expiration-test',
        'SHORTENER_TEST_CLOCK_FILE': str(clock),
        'SHORTENER_OPERATOR_TOKEN': token,
        'SHORTENER_READ_BURST': str(read_burst),
        'SHORTENER_READ_REFILL_PER_MINUTE': '1',
        'SHORTENER_LOCK_TIMEOUT_MS': str(lock_ms),
    }


class DailyAnalytics(expiration.ExpirationAcceptance):
    # Use the reviewed fixture helpers without collecting its frozen test methods again.
    def setUp(self):
        super().setUp()
        password = os.environ['SPRING_DATASOURCE_PASSWORD']
        self.db_env['PGPASSWORD'] = password
        self.assertEqual(self.sql('SELECT current_database(), current_user, '
                                  'host(inet_server_addr()), inet_server_port()'), '|'.join([
            os.environ['SHORTENER_TEST_DATABASE'], os.environ['SPRING_DATASOURCE_USERNAME'],
            HOST, os.environ['PGPORT'],
        ]))
        self.set_clock(MIDNIGHT)

    @contextmanager
    def service(self, *, read_burst=128, lock_ms=5000):
        settings = test_settings(os.environ['SPRING_DATASOURCE_URL'],
                                 os.environ['SPRING_DATASOURCE_USERNAME'],
                                 os.environ['SPRING_DATASOURCE_PASSWORD'], self.clock, self.token,
                                 read_burst=read_burst, lock_ms=lock_ms)

        def request(port, *args, **kwargs):
            self.port = port
            return self.request(*args, **kwargs)

        with packaged_service(self.directory, self.jar, request, settings) as (self.port, self.origin):
            yield

    def check_analytics(self, code, lifetime, counts, today=TODAY):
        assert_analytics(self, self.request('GET', analytics_path(code)), code, lifetime, today, counts)

    def counts(self, code):
        return json.loads(self.sql(f"""
            SELECT json_build_array(
                (SELECT redirect_count FROM public.short_links WHERE code = '{code}'),
                (SELECT coalesce(json_object_agg(to_char(redirect_date, 'YYYY-MM-DD'), redirect_count),
                                 '{{}}'::json) FROM {DAILY_TABLE} WHERE code = '{code}'))
        """))

    def check_head(self, path):
        status, headers, body = self.request('HEAD', path)
        self.assertEqual(status, 405)
        self.assertEqual(headers.get_all('Allow'), ['GET'])
        self.assertIsNone(headers.get('Location'))
        self.assertEqual(body, b'')

    @contextmanager
    def table_lock(self, mode):
        with subprocess.Popen([*PSQL, '-c', 'BEGIN; SET LOCAL idle_in_transaction_session_timeout = 20000; '
                               f'LOCK TABLE {DAILY_TABLE} IN {mode} MODE',
                               '-c', "SELECT 'locked'", '-f', '-'], env=self.db_env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as blocker:
            try:
                self.assertTrue(select.select([blocker.stdout], [], [], 5)[0], 'No table lock marker')
                self.assertEqual(blocker.stdout.readline().strip(), 'locked')
                yield
                self.assertIsNone(blocker.poll(), 'Table lock was released prematurely')
            finally:
                blocker.stdin.close()
                try:
                    self.assertEqual(blocker.wait(timeout=5), 0)
                except subprocess.TimeoutExpired:
                    blocker.kill()
                    blocker.wait(timeout=5)
                    raise

    def test_window_exact_case_and_expired_link(self):
        with self.service():
            code = self.create()
            self.assertEqual(self.counts(code), [0, {}])
            self.check_analytics(code, 0, {})
            self.assertEqual(self.counts(code), [0, {}])
            instants = ('2035-06-01T12:00:00Z', '2035-06-02T12:00:00Z', BEFORE_MIDNIGHT,
                        MIDNIGHT, '2035-06-09T00:00:00Z')
            for instant in instants:
                self.set_clock(instant)
                self.assert_redirect(self.request('GET', f'/{code}'))
            expected = [5, {instant[:10]: 1 for instant in instants}]
            self.assertEqual(self.counts(code), expected)
            self.set_clock(MIDNIGHT)
            window = {'2035-06-02': 1, '2035-06-07': 1, TODAY: 1}
            self.check_analytics(code, 5, window)
            self.set_expiry(code, MIDNIGHT)
            self.assert_expired(self.request('GET', f'/{code}'))
            self.check_analytics(code, 5, window)
            self.assertEqual(self.counts(code), expected)

            upper, lower, absent = self.seed_pair()
            self.assert_redirect(self.request('GET', f'/{upper}'))
            self.check_analytics(upper, 3, {TODAY: 1})
            self.check_analytics(lower, 0, {})
            self.assert_error(self.request('GET', analytics_path(absent)), 404, 'not_found')
            self.assert_error(self.request('GET', f'/{absent}'), 404, 'not_found')
            self.assertEqual(self.counts(upper), [3, {TODAY: 1}])
            self.assertEqual(self.counts(lower), [0, {}])
            self.assertEqual(self.counts(absent), [None, {}])
            for suffix in ('analytics/daily', 'analytics/daily/all', 'daily', 'daily/all',
                           'analytics/history', 'history'):
                self.assertEqual(self.request('GET', f'{CREATE_PATH}/{code}/{suffix}')[0], 404)
        print(f'\nFive redirects at {instants}. At {MIDNIGHT} the seven-day window contained '
              f'{window}, lifetime stayed 5 after expiry, and exact-case counts stayed separate.', flush=True)

    def test_shared_quota_and_head_order(self):
        with self.service(read_burst=3):
            code, _, absent = self.seed_pair()
            self.set_clock('invalid test clock')
            for path in (analytics_path(code), f'/{code}', analytics_path(absent), f'/{absent}'):
                self.check_head(path)
            self.set_clock(MIDNIGHT)
            self.assert_error(self.request('GET', analytics_path(absent)), 404, 'not_found')
            self.check_analytics(code, 2, {})
            self.assertEqual(self.counts(code), [2, {}])
            self.assert_redirect(self.request('GET', f'/{code}'))
            for path in (analytics_path(code), f'/{code}', analytics_path(absent), f'/{absent}'):
                self.assert_rate_limited(self.request('GET', path))
                self.check_head(path)
            self.assertEqual(self.counts(code), [3, {TODAY: 1}])
            self.assertEqual(self.counts(absent), [None, {}])
        print(f'\nAt {MIDNIGHT}, burst 3 and refill 1/minute admitted one miss, one analytics '
              'read and one redirect. Eight HEADs spent no tokens. Four denials left both counts unchanged.',
              flush=True)

    def test_concurrent_redirects_and_restart(self):
        with self.service():
            code = self.create()
            with ThreadPoolExecutor(max_workers=8) as pool:
                for reply in pool.map(lambda _: self.request('GET', f'/{code}'), range(32)):
                    self.assert_redirect(reply)
            self.assertEqual(self.counts(code), [32, {TODAY: 32}])
            self.check_analytics(code, 32, {TODAY: 32})
        with self.service():
            self.check_analytics(code, 32, {TODAY: 32})
            self.assertEqual(self.counts(code), [32, {TODAY: 32}])
        print(f'\nAt {MIDNIGHT}, 32 requests with 8 workers returned 302 with Location and no-store. '
              'Both persisted counts were 32 before and after restart.', flush=True)

    def test_date_is_sampled_after_parent_lock(self):
        self.set_clock(BEFORE_MIDNIGHT)
        with self.service(lock_ms=5000):
            code = self.create()
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.hold_parent(code) as blocker:
                    pending = pool.submit(self.request, 'GET', f'/{code}')
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        if self.sql(f'SELECT EXISTS (SELECT FROM pg_stat_activity '
                                    f'WHERE {blocker} = ANY(pg_blocking_pids(pid)))') == 't':
                            break
                        self.assertFalse(pending.done(), 'Redirect completed before the row lock released')
                        time.sleep(0.05)
                    else:
                        self.fail('Did not observe redirect waiting on the parent lock')
                    self.set_clock(MIDNIGHT)
                self.assert_redirect(pending.result(timeout=8))
            self.assertEqual(self.counts(code), [1, {TODAY: 1}])
            self.check_analytics(code, 1, {TODAY: 1})
        print(f'\nOne redirect waited on a parent row lock at {BEFORE_MIDNIGHT} with a 5000 ms '
              f'lock timeout. After the clock advanced to {MIDNIGHT}, only the new day was incremented.',
              flush=True)

    def test_storage_refusals_roll_back_and_recover(self):
        with self.service(lock_ms=250):
            code = self.create()
            path = f'/{code}'
            with self.table_lock('SHARE'):
                started = time.monotonic()
                self.assert_error(self.request('GET', path), 503, 'storage_busy')
                elapsed = time.monotonic() - started
                self.assertLessEqual(elapsed, 2.250)
                self.assertEqual(self.counts(code), [0, {}])
            self.assert_redirect(self.request('GET', path))
            self.assertEqual(self.counts(code), [1, {TODAY: 1}])

            name = 'acceptance_daily_' + secrets.token_hex(8)
            self.sql(f"""
                CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'fixture daily upsert refusal'; END;
                $$;
                CREATE TRIGGER {name} BEFORE INSERT OR UPDATE ON {DAILY_TABLE}
                  FOR EACH ROW WHEN (NEW.code = '{code}') EXECUTE FUNCTION public.{name}()
            """)
            try:
                self.assert_error(self.request('GET', path), 500, 'internal_error')
                self.assertEqual(self.counts(code), [1, {TODAY: 1}])
            finally:
                self.sql(f'DROP TRIGGER {name} ON {DAILY_TABLE}; DROP FUNCTION public.{name}()')
            self.assert_redirect(self.request('GET', path))
            expected = [2, {TODAY: 2}]
            self.assertEqual(self.counts(code), expected)

            with self.table_lock('ACCESS EXCLUSIVE'):
                started = time.monotonic()
                self.assert_error(self.request('GET', analytics_path(code)), 503, 'storage_busy')
                read_elapsed = time.monotonic() - started
                self.assertLessEqual(read_elapsed, 2.250)
            self.assertEqual(self.counts(code), expected)
            self.check_analytics(code, 2, {TODAY: 2})
            self.set_clock('invalid test clock')
            self.assert_error(self.request('GET', analytics_path(code)), 500, 'internal_error')
            self.assertEqual(self.counts(code), expected)
            self.set_clock(MIDNIGHT)
            self.check_analytics(code, 2, {TODAY: 2})
            self.assertEqual(self.counts(code), expected)
        print(f'\nAt {MIDNIGHT}, 250 ms lock timeout produced redirect 503 in {elapsed:.3f}s '
              f'and analytics 503 in {read_elapsed:.3f}s. One fixture trigger caused redirect 500. '
              'Each redirect retry added one to both counters. Both failed reads preserved counts 2/2.',
              flush=True)


# unittest discovers inherited test methods unless the subclass shadows them.
for test_name in expiration.ExpirationAcceptance.__dict__:
    if test_name.startswith('test_'):
        setattr(DailyAnalytics, test_name, None)
