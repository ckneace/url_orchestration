"""Upgrade authentic expiration-release data and exercise startup lock recovery."""

from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import tempfile
import unittest
from urllib.parse import quote

import test_expiration_upgrade as expiration_upgrade
from test_daily_analytics import (DAILY_TABLE, MIDNIGHT, TODAY, analytics_path, assert_analytics,
                                  packaged_service, test_settings)
from test_greenfield_contract import CREATE_PATH, HOST, require_test_database


BASELINE_REQUIRED = True
BASELINE_REVISION = '1d4361ad36ee2aa09a0c5184ac5b646a9a9a8911'
OLD_CLOCK = '2035-06-07T23:59:59.999999Z'
EXPIRY = '2035-06-08T00:00:01Z'
DESTINATIONS = expiration_upgrade.DESTINATIONS


class AnalyticsUpgradeFixture(expiration_upgrade.UpgradeFixture):
    def __init__(self, stack):
        require_test_database()
        self.stack = stack
        self.directory = Path(stack.enter_context(tempfile.TemporaryDirectory(
            dir=os.environ['URLSHORTENER_TEST_DIR'], prefix='analytics-upgrade-')))
        self.baseline = Path(os.environ['URLSHORTENER_BASELINE_JAR']).resolve(strict=True)
        self.candidate = Path(os.environ['URLSHORTENER_JAR']).resolve(strict=True)
        revision = os.environ.get('URLSHORTENER_BASELINE_REVISION')
        expiration_upgrade.require(revision in (None, BASELINE_REVISION),
                                   'Expected the approved expiration baseline revision')
        hashes = []
        for jar in (self.baseline, self.candidate):
            with jar.open('rb') as stream:
                hashes.append(hashlib.file_digest(stream, 'sha256').hexdigest())
        expiration_upgrade.require(hashes[0] != hashes[1], 'Expected distinct packaged artifacts')
        expiration_upgrade.evidence('artifacts', {'expected_baseline_revision': BASELINE_REVISION,
                                                   'supplied_baseline_revision': revision,
                                                   'baseline_sha256': hashes[0],
                                                   'candidate_sha256': hashes[1]})
        self.shared_db = os.environ['SHORTENER_TEST_DATABASE']
        self.role = os.environ['SPRING_DATASOURCE_USERNAME']
        self.password = os.environ['SPRING_DATASOURCE_PASSWORD']
        self.port = os.environ['PGPORT']
        self.token = secrets.token_urlsafe(32)
        self.clock = self.directory / 'clock.txt'
        self.set_clock(OLD_CLOCK)

    @contextmanager
    def service(self, database, *, old=False, blocked=False):
        self.check_identity(database)
        settings = test_settings(f'jdbc:postgresql://{HOST}:{self.port}/{quote(database)}',
                                 self.role, self.password, self.clock, self.token,
                                 lock_ms=250 if blocked else 5000)
        with packaged_service(self.directory, self.baseline if old else self.candidate,
                              self.request, settings, failed_migration=blocked) as address:
            yield address

    def old_snapshot(self, database):
        return self.rows(database), self.expirations(database), self.relations(database)


class DailyAnalyticsUpgrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.fixture = f = AnalyticsUpgradeFixture(stack)
        f.provision()
        with f.service(f.source, old=True) as (port, origin):
            f.codes = []
            for destination in DESTINATIONS:
                result = f.json_response(f.request(port, 'POST', CREATE_PATH, {'url': destination}), 201)
                code = result.get('code', '')
                expiration_upgrade.require(re.fullmatch(r'[0-9A-Za-z]{8}', code) and code not in f.codes
                                           and result == {'code': code, 'url': destination,
                                                          'shortUrl': f'{origin}/{code}'},
                                           'Unexpected baseline create response')
                f.codes.append(code)
            for _ in range(2):
                f.redirect(port, f.codes[0], DESTINATIONS[0])
            patch = f.json_response(f.request(port, 'PATCH', f'{CREATE_PATH}/{f.codes[0]}',
                                             {'expiresAt': EXPIRY}, bearer=f.token), 200)
            expiration_upgrade.require(patch == {'code': f.codes[0], 'expiresAt': EXPIRY},
                                       'Unexpected baseline PATCH response')
            f.analytics(port, (2, 0))
        f.check_rows(f.source, (2, 0))
        f.before = f.old_snapshot(f.source)
        expiration_upgrade.require(f.before[1] == {f.codes[0]: '2035-06-08T00:00:01.000000Z'},
                                   'Baseline expiry was not stored')
        expiration_upgrade.require(f.before[2] == expiration_upgrade.UPGRADED_RELATIONS,
                                   'Expected the expiration-release relation inventory')
        dump = f.directory / 'before-analytics.dump'
        f.check_identity(f.source)
        f.pg(f.source, ['pg_dump', '--no-password', '--format=custom', '--file', str(dump)])
        for target in (f.success, f.recovery):
            f.check_identity(target)
            f.assert_empty(target)
            f.pg(target, ['pg_restore', '--no-password', '--exit-on-error', '--no-owner',
                          '--no-privileges', '--dbname', target, str(dump)])
            expiration_upgrade.require(f.old_snapshot(target) == f.before,
                                       'Restored database differs from baseline snapshot')
        expiration_upgrade.evidence('baseline and restores', {'clock': OLD_CLOCK, 'expiry': EXPIRY,
                                                               'rows': 2, 'counts': [2, 0],
                                                               'restores': 2, 'bytes': dump.stat().st_size})

    def check_schema(self, database):
        f = self.fixture
        table = 'short_link_daily_redirects'
        relations = [[table, 'r'], [table + '_pkey', 'i'], *f.before[2]]
        self.assertEqual(f.relations(database), relations)
        columns = f.columns(database, table)
        self.assertEqual(columns, [['code', 'character varying(8)', 'C', True, None],
                                   ['redirect_date', 'date', None, True, None],
                                   ['redirect_count', 'bigint', None, True, None]])
        constraints = f.constraints(database, table)
        self.assertEqual([(kind, re.sub(r'[()\s]', '', definition)) for kind, definition in constraints], [
            ('c', 'CHECKredirect_count>0'),
            ('f', 'FOREIGNKEYcodeREFERENCESpublic.short_link_DUMMYcodeONDELETECASCADE'.replace('link_DUMMY', 'links')),
            ('p', 'PRIMARYKEYcode,redirect_date'),
        ])
        self.assertEqual(f.sql(database, f"SELECT indisprimary AND indisvalid FROM pg_index "
                                        f"WHERE indrelid = '{DAILY_TABLE}'::regclass"), 't')
        expiration_upgrade.evidence('daily schema', {'columns': columns, 'constraints': constraints,
                                                     'primary_key_is_sole_index': True})

    def buckets(self, database):
        return self.fixture.sql(database, f"SELECT code, to_char(redirect_date, 'YYYY-MM-DD'), "
                                          f'redirect_count FROM {DAILY_TABLE} ORDER BY code, redirect_date')

    def check_initial_upgrade(self, database, port):
        f = self.fixture
        self.check_schema(database)
        self.assertEqual((f.rows(database), f.expirations(database)), f.before[:2])
        self.assertEqual(self.buckets(database), '')
        for code, count in zip(f.codes, (2, 0)):
            assert_analytics(self, f.request(port, 'GET', analytics_path(code)), code, count, TODAY, {})
        self.assertEqual(self.buckets(database), '')
        self.assertEqual((f.rows(database), f.expirations(database)), f.before[:2])

    def check_redirect(self, database, port):
        f = self.fixture
        code = f.codes[0]
        f.redirect(port, code, DESTINATIONS[0])
        self.check_increment(database, port)

    def check_increment(self, database, port):
        f = self.fixture
        code, control = f.codes
        f.check_rows(database, (3, 0))
        self.assertEqual(f.expirations(database), f.before[1])
        self.assertEqual(self.buckets(database), f'{code}|{TODAY}|1')
        assert_analytics(self, f.request(port, 'GET', analytics_path(code)), code, 3, TODAY, {TODAY: 1})
        assert_analytics(self, f.request(port, 'GET', analytics_path(control)), control, 0, TODAY, {})

    def test_migration_preserves_data_and_counts_survive_restart(self):
        f = self.fixture
        f.set_clock(MIDNIGHT)
        with f.service(f.success) as (port, _):
            self.check_initial_upgrade(f.success, port)
            self.check_redirect(f.success, port)
        f.set_clock(EXPIRY)
        with f.service(f.success) as (port, _):
            reply = f.request(port, 'GET', f'/{f.codes[0]}')
            self.assertEqual(f.json_response(reply, 410), {'error': 'expired'})
            self.assertIsNone(reply[1].get('Location'))
            f.no_store(reply[1])
            self.check_increment(f.success, port)
        self.assertEqual(f.old_snapshot(f.source), f.before)
        expiration_upgrade.evidence('successful upgrade', {'redirect_clock': MIDNIGHT,
                                    'restart_clock': EXPIRY, 'original_counts': [2, 0],
                                    'final_counts': [3, 0], 'dated_redirects': 1, 'expired_redirects': 1})

    def test_startup_refusal_leaves_restore_intact_and_recovers(self):
        f = self.fixture
        f.set_clock(MIDNIGHT)
        with f.hold_share(f.recovery):
            with f.service(f.recovery, blocked=True):
                self.assertEqual(f.old_snapshot(f.recovery), f.before)
        self.assertEqual(f.old_snapshot(f.recovery), f.before)
        self.assertEqual(f.sql(f.recovery, f"SELECT to_regclass('{DAILY_TABLE}') IS NULL"), 't')
        with f.service(f.recovery) as (port, _):
            self.check_initial_upgrade(f.recovery, port)
            self.check_redirect(f.recovery, port)
        self.assertEqual(f.old_snapshot(f.source), f.before)
        expiration_upgrade.evidence('startup recovery', {'clock': MIDNIGHT, 'startup_refusals': 1,
                                    'unchanged_old_rows': 2, 'partial_daily_relation': False,
                                    'successful_redirects': 1, 'final_counts': [3, 0], 'daily_count': 1})
