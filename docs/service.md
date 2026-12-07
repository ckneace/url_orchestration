# URL shortener service

## Public and operator API

Codes are exact and case-sensitive. Public creation, redirects and analytics require no operator credential.

- `POST /api/urls` takes `application/json` with exactly one string field, `url`. Supply an absolute HTTP(S) URI with a host, no embedded user information and at most 2,048 bytes as UTF-8. The service stores the submitted string without contacting the destination. Once the insert commits, `201 application/json` contains exactly `code`, `url` and `shortUrl`. The link starts live with a zero lifetime count and no expiration. Use the returned absolute `shortUrl`. Its origin comes from `SHORTENER_PUBLIC_BASE_URL`. The service ignores `Host` and forwarding headers when building it.
- `PATCH /api/urls/{code}` changes expiration. Send one `Authorization` bearer credential matching `SHORTENER_OPERATOR_TOKEN`. An unset or empty setting disables management and returns `503 management_unavailable`. When configured, missing, malformed, repeated or wrong credentials return `401 unauthorized` with `WWW-Authenticate: Bearer`. The service compares fixed-length credential digests in constant time. Authorization runs before charging the POST peer quota, reading the body or looking up the code. Use TLS for remote management at a trusted edge and restrict direct backend access. Keep credentials out of examples, URLs and logs.
- PATCH takes `application/json` with exactly one field, `expiresAt`. Use JSON `null` to clear it, or supply a UTC timestamp in `YYYY-MM-DDTHH:mm:ss[.ffffff]Z` with year 0001–9999, an optional fraction of one to six digits and a literal `Z`. Leap seconds are rejected. Past instants are valid. Setting expiration again replaces it, and expired links can be renewed or cleared. After commit, `200 application/json` contains exactly `code` and `expiresAt`, with a normalized UTC timestamp or explicit JSON `null`.
- Both write endpoints require strict UTF-8 and cap the body at 8,192 bytes, including streamed input. Malformed or trailing JSON and missing, duplicate, extra or invalid fields are rejected.
- Live `GET /{code}` returns `302` after the lifetime and UTC daily increments commit. The response has the original destination in `Location` and `Cache-Control: no-store`. The destination's query and fragment are preserved. A query on the short URL leaves the destination intact. The count records the committed redirect regardless of whether the client follows it. At or after expiration, GET returns `410 expired` with `Cache-Control: no-store`. Missing, expired, throttled, HEAD and storage-refused redirects increment neither counter.

### Analytics

`GET /api/urls/{code}/analytics` is the sole public analytics endpoint. The exact-case lookup works for expired links. The read samples UTC once and returns seven consecutive dates in ascending order, ending on that UTC date. Gaps are filled with zero. Buckets outside the window are excluded, including future buckets after a clock correction. The lifetime `redirectCount` includes every committed redirect. Redirects from before the daily tracking upgrade contribute only to the lifetime count.

For a read on `2035-06-08` UTC, the following `200 application/json` example shows two pre-upgrade redirects and three tracked redirects in the window. The response has exactly `code`, the integer `redirectCount` and `days`. Each day has exactly an ISO calendar `date` and an integer `redirectCount`.

```json
{
  "code": "Abc123Xy",
  "redirectCount": 5,
  "days": [
    {"date": "2035-06-02", "redirectCount": 0},
    {"date": "2035-06-03", "redirectCount": 0},
    {"date": "2035-06-04", "redirectCount": 0},
    {"date": "2035-06-05", "redirectCount": 0},
    {"date": "2035-06-06", "redirectCount": 0},
    {"date": "2035-06-07", "redirectCount": 1},
    {"date": "2035-06-08", "redirectCount": 2}
  ]
}
```

Analytics is read-only. Both GET routes share the peer read quota and charge before lookup, including on misses. HEAD on either route returns an empty `405` with `Allow: GET` before charging quota or accessing storage.

Application errors use `application/json` with exactly `{"error":"identifier"}` and no `Location`.

| Status | Identifier | Condition |
| --- | --- | --- |
| 400 | `invalid_request` | Invalid UTF-8, malformed or trailing JSON, or missing, duplicate, extra or invalid fields |
| 401 | `unauthorized` | Invalid or missing PATCH authorization when management is enabled |
| 404 | `not_found` | PATCH or GET lookup misses |
| 410 | `expired` | Redirect sees an expiration at or before its sampled UTC instant |
| 413 | `body_too_large` | Write body exceeds 8,192 bytes |
| 415 | `unsupported_media_type` | Missing or unsupported write media type |
| 429 | `rate_limited` | Peer quota denial with a positive integer `Retry-After` in seconds |
| 503 | `management_unavailable` | No operator credential configured |
| 503 | `storage_busy` | PostgreSQL lock refusal with SQLSTATE `55P03` |
| 503 | `code_collision_exhausted` | All five create attempts collided |
| 500 | `internal_error` | Unexpected failure such as a refused mutation, counter overflow or clock read failure |

Storage refusals roll back before the error response. A redirect refused with `55P03` returns `503 storage_busy`. Other unexpected redirect failures return `500 internal_error`. Request diagnostics use the route template, status, elapsed milliseconds and a safe error category where applicable. Keep destinations, credentials, bodies and raw database messages out of request logs.

## Request paths and database invariants

The Spring Boot service uses component discovery and constructor injection under `com.example.shortener`. `controller` owns HTTP handlers, filters, strict JSON handling and shared error mapping. `service` owns use cases, code generation, peer rate limiting and clock use. `repository` contains `ShortLinkRepository`, `ExpirationRepository` and `JdbcShortLinkRepository`. The JDBC implementation owns SQL and transaction boundaries. `model` contains the service's Java records, including requests, responses and internal values, independent of Spring and JDBC.

- **Create.** `ShortLinkController.create` charges quota and reads the request, then calls `ShortLinkService.create`. The service generates eight ASCII Base62 characters and calls `JdbcShortLinkRepository.insert`. The parent primary key and `INSERT ... ON CONFLICT (code) DO NOTHING` protect existing rows on collision. The limit is five attempts including the first. The autocommit insert creates only the parent at count zero before the controller can return `201` with `CreateShortLinkResponse`. The packaged `test_returned_short_url_and_click_semantics` exercises the returned URL and redirect path.
- **Expiration update.** `ShortLinkController.updateExpiration` authorizes, charges quota and reads the body before calling the service. The JDBC repository locks the exact parent row using `SELECT ... FOR UPDATE` in a READ COMMITTED transaction before accessing the expiration child, including when no child exists. The child upsert or delete is the only mutation. Concurrent successful PATCHes take effect in parent lock order. `200` follows commit. A lookup miss or storage refusal leaves durable state intact.
- **Redirect.** The JDBC repository locks the same parent row in a READ COMMITTED transaction and reads expiration in a fresh statement after acquiring the lock. For a found link, the service samples the injected UTC clock after that read. The same instant drives both the expiry decision and the UTC date. For a live link, the repository increments the parent and uses `INSERT ... ON CONFLICT ... DO UPDATE` to insert a daily count of one or increment the existing bucket. The two writes commit together before `302` or roll back together before an error. The shared parent lock serializes redirects and expiration edits on a hot code.
- **Analytics.** `ShortLinkController.analytics` calls `ShortLinkService.analyticsWithDays`. The repository uses one parent-anchored SQL statement to read the lifetime count and the bounded daily range in the same snapshot. The parent anchor distinguishes a missing link from one with no buckets. The service fills gaps before returning `ShortLinkAnalyticsResponse`.

## PostgreSQL schema and startup

Spring SQL initialization runs the released `schema.sql` and `schema-expiration.sql`, followed by `schema-analytics.sql`. The released scripts stay intact. `public.short_links` keeps its exact-case eight-character ASCII Base62 primary key, non-null `destination text` and non-null `redirect_count bigint` with `DEFAULT 0` and a nonnegative check. Expiration stays in `public.short_link_expirations`. Its `code varchar(8) COLLATE "C"` primary key references the parent with `ON DELETE CASCADE`, and `expires_at timestamp(6) with time zone NOT NULL` stores the expiry instant. No child row means no expiration.

The analytics script adds one statement.

```sql
CREATE TABLE IF NOT EXISTS public.short_link_daily_redirects (
    code varchar(8) COLLATE "C" NOT NULL REFERENCES public.short_links(code) ON DELETE CASCADE,
    redirect_date date NOT NULL,
    redirect_count bigint NOT NULL CHECK (redirect_count > 0),
    PRIMARY KEY (code, redirect_date)
);
```

All three daily columns have no defaults. The composite primary key supplies the sole index on the table, and deleting a parent cascades to its daily rows. The table starts empty. The upgrade preserves existing destinations, lifetime counts and expirations without a backfill or rewrite. Storage grows with distinct active UTC days per link. The seven-day response window does not prune stored buckets.

Run one candidate instance for the initial startup during the upgrade window. The startup role needs `CREATE` on `public` and `REFERENCES` on `public.short_links`, or equivalent ownership. Creating the daily foreign key takes a parent table lock that conflicts with `SHARE`. SQL initialization fails fast before HTTP readiness on refusal. The failed statement leaves no partial daily table or constraints. Clear the blocking transaction or correct the permissions and restart. Startup runs SQL initialization on every launch. Restarting against a compatible schema preserves the data. Verify existing definitions before rollout because `IF NOT EXISTS` checks only for existence.

Runtime needs schema access and `SELECT`, `INSERT` and `UPDATE` on both the parent and daily tables. The expiration table requires `SELECT`, `INSERT`, `UPDATE` and `DELETE`.

`ShortenerConfiguration.dataSource()` binds the standard Spring datasource properties and creates the Hikari pool. A positive `SHORTENER_LOCK_TIMEOUT_MS` sets PostgreSQL `lock_timeout` on every physical connection with a 5,000 ms default per lock acquisition. Hikari limits connection checkout separately to 2,000 ms. These limits impose no whole-request deadline. Create may attempt up to five inserts for collisions. PATCH, redirect and analytics perform zero automatic retries.

## Build, launch and configuration

Use JDK 21 and PostgreSQL. Supply secrets through the runtime environment. Set the datasource variables to the disposable PostgreSQL database before running Maven verification. For deployment, set the intended datasource and public origin before launching the JAR.

```sh
./mvnw clean verify
java -jar target/shortener-0.1.0-SNAPSHOT.jar
```

| Setting | Use |
| --- | --- |
| `SPRING_DATASOURCE_URL` | PostgreSQL JDBC URL, such as `jdbc:postgresql://127.0.0.1:5432/shortener` |
| `SPRING_DATASOURCE_USERNAME` | PostgreSQL connection role |
| `SPRING_DATASOURCE_PASSWORD` | PostgreSQL connection password |
| `SHORTENER_PUBLIC_BASE_URL` | Client-facing HTTP(S) origin. Defaults to `http://127.0.0.1:8080`. An optional port and trailing slash are allowed. |
| `SERVER_ADDRESS`, `SERVER_PORT` | HTTP bind address and listening port. Use `127.0.0.1` and a disposable port for local validation, with a corresponding public base URL. |
| `SHORTENER_OPERATOR_TOKEN` | Single PATCH credential. Empty or absent disables management. |
| `SHORTENER_LOCK_TIMEOUT_MS` | PostgreSQL lock timeout in milliseconds per acquisition. Defaults to `5000`. |

Each instance keeps two in-memory token buckets per connection peer IP. POST and authorized PATCH share the write bucket. Redirect and analytics share the read bucket. Claims occur before body validation or lookup. Unauthorized PATCH and HEAD do not charge. Refill uses a monotonic time source independent of the UTC clock. Quotas reset on restart. Clients behind a proxy share its connection peer quota because forwarding headers are ignored. At peer capacity, new peers are denied if no idle, fully refilled entry can be reclaimed.

| Positive integer setting | Default |
| --- | ---: |
| `SHORTENER_CREATE_BURST` | 10 |
| `SHORTENER_CREATE_REFILL_PER_MINUTE` | 10 |
| `SHORTENER_READ_BURST` | 120 |
| `SHORTENER_READ_REFILL_PER_MINUTE` | 120 |
| `SHORTENER_MAX_TRACKED_CLIENTS` | 10000 |
| `SHORTENER_CLIENT_IDLE_SECONDS` | 600 |

Production uses `Clock.systemUTC()`. For disposable testing, set `SPRING_PROFILES_ACTIVE=expiration-test` and point `SHORTENER_TEST_CLOCK_FILE` to a regular local file containing one UTC instant. The service validates the file at startup and uses a bounded read each time it samples. To advance the clock, write a replacement beside the original and rename it atomically over the configured path. A missing or invalid file in that profile, or a nonempty override outside the profile, prevents startup. A failed clock read during redirect or analytics returns `500 internal_error` without a counter change.

## Packaged validation

Point `URLSHORTENER_JAR` to the built candidate and `URLSHORTENER_TEST_DIR` to a writable disposable directory. Set the standard Spring datasource variables and the corresponding libpq `PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE` and password settings (`PGPASSWORD` or a password file). `SHORTENER_TEST_DATABASE`, `PGDATABASE` and the JDBC database name must match. The upgrade fixture pins libpq to the validated `127.0.0.1` endpoint and uses the datasource password. Put `psql`, `pg_dump` and `pg_restore` on `PATH`.

Both upgrade modules declare `BASELINE_REQUIRED = True`. Build their baseline JARs separately from the indicated revisions and point the shell variables used below to those artifacts. Give each module a disposable role with database creation rights or a distinct set of fresh, empty databases through `SHORTENER_UPGRADE_SOURCE_DB`, `SHORTENER_UPGRADE_SUCCESS_DB` and `SHORTENER_UPGRADE_RECOVERY_DB`. Keep the source and both targets separate from the shared validation database. The fixtures populate the source with the old executable, dump it and restore the copies before candidate startup.

Use the operator-approved candidate validation copy for the frozen tests. The checkout versions of `test_shortener_limits.py`, `test_expiration.py` and `test_expiration_upgrade.py` still assert the old two-field analytics response. The frozen expiration upgrade also expects a relation inventory without the daily table and its primary key index. The candidate assertions need the approved analytics shape and schema inventory while the old executable's assertions retain its original contract.

From the repository root, run the Python standard-library suite in separate invocations so each upgrade selects its own baseline.

```sh
export URLSHORTENER_JAR="$PWD/target/shortener-0.1.0-SNAPSHOT.jar"
export URLSHORTENER_TEST_DIR="$(mktemp -d)"
python3 -m unittest -v acceptance.test_greenfield_contract acceptance.test_shortener_limits acceptance.test_expiration acceptance.test_daily_analytics

# Expiration baseline ebcdaa338d084b3e56145a2a70b0977a500f95bc
URLSHORTENER_BASELINE_JAR="$EXPIRATION_BASELINE_JAR" python3 -m unittest -v acceptance.test_expiration_upgrade

# Analytics baseline 1d4361ad36ee2aa09a0c5184ac5b646a9a9a8911
URLSHORTENER_BASELINE_JAR="$ANALYTICS_BASELINE_JAR" python3 -m unittest -v acceptance.test_daily_analytics_upgrade
```

Keep the original redirect, exact-case, lifetime, expiration and lock recovery checks in validation. In particular, `test_patch_races_redirects` reconciles each `302` and `410` with the persisted lifetime delta, and `test_redirect_waits_across_expiry` exercises a single blocked redirect reaching its expiry before the lock releases. The analytics modules add the following acceptance conditions.

| Check | Test conditions and expected evidence |
| --- | --- |
| `test_window_exact_case_and_expired_link` | Five redirects around the UTC window boundaries, including a future bucket after the clock moves back. Check all seven dates, zero fill, expired reads, separate case variants, and a lifetime count that includes out-of-window redirects. |
| `test_shared_quota_and_head_order` | Burst three with refill one per minute. Check eight HEADs, a charged miss, an analytics read, a redirect and four denied GETs. Reconcile both SQL counters. |
| `test_concurrent_redirects_and_restart` | 32 redirects to one link with eight workers and a fixed UTC day. Check every response and expect both counts to be 32 before and after restart. |
| `test_date_is_sampled_after_parent_lock` | Block one redirect on its parent row, confirm the wait via `pg_blocking_pids`, advance past UTC midnight and release the lock. Expect the increment only on the new day. |
| `test_storage_refusals_roll_back_and_recover` | With a 250 ms lock timeout, force one redirect `503` under `SHARE` and one analytics `503` under `ACCESS EXCLUSIVE`. Force one redirect `500` with a scoped daily-table trigger and one analytics `500` with an invalid clock. Check persisted counts and successful requests after clearing each fault. |
| `test_migration_preserves_data_and_counts_survive_restart` | Restore two old links at lifetime counts 2 and 0 with an existing expiration. Check the empty daily table, then one live redirect and one expired redirect after restart at the deadline. Expect final lifetime counts 3 and 0 and a single daily count of one. |
| `test_startup_refusal_leaves_restore_intact_and_recovers` | Hold `SHARE` on the old parent in a separate restored copy. Check that startup fails before readiness, the two original rows and expiration survive and no daily relation exists. Release the lock, restart the candidate and check a redirect updates both counters. |

These are acceptance conditions. Observed concurrency, refusal, recovery and upgrade results were unavailable in this checkout. Retain the validator output with the tested candidate and baseline revisions, sample sizes, fault and clock conditions, HTTP responses, persisted state and measured times.

## Rollout, backup and recovery

Pause old writers and drain traffic for a defined recovery point. Verify the host, database and role before dumping or restoring. Keep the dump in protected storage. The restore command assumes a provisioned, verified empty target.

```sh
pg_dump --format=custom --file="$PRE_UPGRADE_DUMP" --dbname="$PRE_UPGRADE_DATABASE"
pg_restore --exit-on-error --dbname="$EMPTY_RESTORE_DATABASE" "$PRE_UPGRADE_DUMP"
```

Wait for initialization and readiness on the first candidate instance, then check the table definitions and retained data before admitting traffic. After a failed restore, start again with a verified empty target. Restoring a pre-upgrade backup loses changes made since the dump. The pre-analytics executable can continue to update lifetime counts, but redirects served by it are missing from daily tracking. The earlier pre-expiration executable also ignores stored expirations. Track database recovery independently of checkout recovery.
