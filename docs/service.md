# URL shortener service

## Public and operator API

Codes are exact and case-sensitive. Public creation, redirects and analytics do not require the operator credential.

- `POST /api/urls` takes `application/json` with exactly one string field, `url`. The value must be an absolute HTTP(S) URI with a host and no embedded user information, at most 2,048 bytes as UTF-8. The service stores the submitted string without contacting the destination. After the insert commits, `201 application/json` contains exactly `code`, `url` and `shortUrl`. The new link starts live at count zero with no expiration. Use the exact absolute `shortUrl` returned by the service. Its origin comes from `SHORTENER_PUBLIC_BASE_URL`, not `Host` or forwarding headers.
- `PATCH /api/urls/{code}` changes only expiration. Require one `Authorization` bearer credential supplied to the service at runtime through `SHORTENER_OPERATOR_TOKEN`. An unset or empty setting disables management and returns `503 management_unavailable`. When configured, missing, malformed, repeated or wrong credentials return `401 unauthorized` with `WWW-Authenticate: Bearer`. The service compares fixed-length credential digests in constant time. Authorization runs before charging the shared POST peer quota, reading the body or looking up the code. Require TLS for remote management at a trusted edge and restrict direct backend access. Loopback HTTP is for disposable validation. Keep credentials out of examples, URLs and logs.
- PATCH takes `application/json` with exactly one field, `expiresAt`. Use JSON `null` to clear, or a real UTC timestamp in `YYYY-MM-DDTHH:mm:ss[.ffffff]Z`. Years must be 0001–9999. Omit the fraction or supply one to six decimal digits. Offsets other than the literal `Z` form and leap seconds are not accepted. Past instants are valid. Setting again replaces the value, and expired links can be renewed or cleared. After commit, `200 application/json` contains exactly `code` and `expiresAt`. The latter is normalized UTC text preserving the instant, or explicit JSON `null` on clear.
- Both write endpoints require strict UTF-8 and cap the request body at 8,192 bytes, including streamed input. Malformed or trailing JSON and missing, duplicate, extra or invalid fields are rejected.
- Live `GET /{code}` returns `302` with the original `Location` and `Cache-Control: no-store` after committing one increment. The original destination's query and fragment are preserved. A query on the short URL does not alter the destination. The count records the committed redirect, regardless of whether the client follows it or the destination responds. At or after expiration, `GET` returns `410 application/json` with exactly `{"error":"expired"}`, `Cache-Control: no-store`, no `Location` and no increment.
- Public `GET /api/urls/{code}/analytics` returns `200 application/json` with exactly `code` and `redirectCount`, even for an expired link. It never increments. Both GET routes share the read quota and return `404 not_found` on a lookup miss when quota permits. HEAD on either route returns an empty `405` with `Allow: GET`, without incrementing or charging quota.

Application JSON errors contain exactly `{"error":"identifier"}` and no `Location`.

| Status | Identifier | Condition |
| --- | --- | --- |
| 400 | `invalid_request` | Invalid UTF-8, malformed or trailing JSON, or missing, duplicate, extra or invalid fields |
| 401 | `unauthorized` | Invalid or missing PATCH authorization when management is enabled |
| 404 | `not_found` | PATCH or GET lookup misses |
| 410 | `expired` | Redirect sees an expiration at or before its sampled UTC instant |
| 413 | `body_too_large` | Write body exceeds 8,192 bytes |
| 415 | `unsupported_media_type` | Missing or unsupported write media type |
| 429 | `rate_limited` | Peer quota denial with positive integer `Retry-After` in seconds |
| 503 | `management_unavailable` | No operator credential configured |
| 503 | `storage_busy` | PostgreSQL lock refusal with SQLSTATE `55P03` |
| 503 | `code_collision_exhausted` | All five create attempts collided |
| 500 | `internal_error` | Unexpected failure such as a refused child mutation, counter overflow or clock read failure |

Rejected or rolled-back mutations leave durable state intact. A refused redirect write returns `503 storage_busy` or `500 internal_error` with no `Location` or durable increment. Request diagnostics use the route template, status, elapsed milliseconds and a safe category such as `storage_error`. Do not log credentials, destinations, request bodies or raw database messages.

## Request paths and database invariants

The Spring Boot application uses component discovery and constructor injection under `com.example.shortener`. `controller` owns HTTP routing, the bounded strict JSON reader, request filtering and shared error mapping. `service` owns use cases, Base62 generation, quotas and the injectable UTC clock. `repository` contains `ShortLinkRepository`, the separate `ExpirationRepository` capability and `JdbcShortLinkRepository`, which owns SQL and transaction boundaries. `model` contains the Java records, including requests, responses and redirect outcomes, independent of Spring and JDBC.

- **Create, unchanged from v1.** `ShortLinkController.create` charges quota and reads the request, then calls `ShortLinkService.create`. The service draws eight characters from the ASCII Base62 alphabet and uses `JdbcShortLinkRepository.insert` to write `public.short_links`. The primary key and parameterized `INSERT ... ON CONFLICT (code) DO NOTHING` preserve existing rows on collision. The limit is five attempts including the first. The successful autocommit insert establishes count zero and no child row before `CreateShortLinkResponse` can be returned.
- **v1 redirect and analytics.** `ShortLinkService.redirect` led to `JdbcShortLinkRepository.incrementAndGetDestination`, an atomic `UPDATE ... SET redirect_count = redirect_count + 1 ... RETURNING destination`. The v1 redirect committed that statement before `302`. `ShortLinkService.analytics` still uses `JdbcShortLinkRepository.find` and a `SELECT`, with no write. Stand-alone legacy constructor paths retain the v1 methods. The legacy controller constructor does not enable PATCH.
- **Operator PATCH.** `ShortLinkController.updateExpiration` authorizes, charges quota and reads the body before calling `ShortLinkService.updateExpiration` and `JdbcShortLinkRepository.updateExpiration`. A short READ COMMITTED transaction takes `SELECT ... FOR UPDATE` on the exact parent row before any child access, including when there is no child. A miss changes nothing. An upsert or delete leaves the parent destination and counter unchanged. Concurrent successful PATCHes take effect in parent lock order. The transaction must commit before `UpdateExpirationResponse` is returned.
- **Packaged redirect.** `ShortLinkController.redirect` calls `ShortLinkService.evaluateRedirect` and `JdbcShortLinkRepository.evaluateRedirect`. A separate READ COMMITTED transaction takes the same parent row lock, then reads the child in a fresh statement so it sees the expiration committed by the previous lock holder. The service evaluates the deadline with the injected UTC clock under the lock, once when an expiration must be compared. The repository increments only a live row with an atomic update. An expired or missing link does not increment, and `302` is sent only after commit. The shared lock prevents a decision based on stale expiration, at the cost of serializing PATCH and redirects on a hot code.

## PostgreSQL schema and startup

The parent `public.short_links` remains exactly as released. It has `code varchar(8) COLLATE "C"` as the primary key with the eight-character ASCII Base62 check, non-null `destination text`, and non-null `redirect_count bigint` with default `0` and a nonnegative check. The frozen HTTP checks assert exactly these three columns. Keeping expiration in a child table preserves that contract and lets every untouched legacy and new link remain live indefinitely. Requiring the runtime operator credential for management keeps the mutation separate from the public API.

The sole approved DDL addition is `public.short_link_expirations`. Its `code varchar(8) COLLATE "C"` is the primary key and foreign key to `public.short_links(code) ON DELETE CASCADE`. Its `expires_at timestamp(6) with time zone NOT NULL` stores an instant independent of the PostgreSQL session time zone. Neither field has a default. The primary key supplies the sole new index. No child row means no expiration. There is no backfill, data rewrite or change to parent rows.

Spring runs unchanged `schema.sql` followed by `schema-expiration.sql`, whose only statement is `CREATE TABLE IF NOT EXISTS`. Startup fails on SQL initialization errors. Repeated startup on a compatible schema preserves links, counts and expirations. `IF NOT EXISTS` is not a schema compatibility check. Verify existing definitions before rollout. The migration role needs `CREATE` on `public` and `REFERENCES` on the parent, or equivalent ownership. The runtime use cases need schema access, the existing parent `SELECT`, `INSERT` and `UPDATE` permissions, and child `SELECT`, `INSERT`, `UPDATE` and `DELETE`. Account for the startup SQL when provisioning the startup identity, since initialization runs on application launch. Foreign-key creation needs a lock on the parent table that conflicts with `SHARE`. If PostgreSQL refuses the CREATE statement, it leaves no child table or partial constraints. Run one migrator during the upgrade window.

`ShortenerConfiguration.dataSource()` explicitly binds the standard datasource properties and creates the Hikari pool. `SHORTENER_LOCK_TIMEOUT_MS` is a positive integer, defaults to 5,000 ms and sets PostgreSQL `lock_timeout` on every physical connection. It applies separately to each lock acquisition. Hikari separately limits checkout to 2,000 ms. Neither bounds total request time, and create attempts can encounter multiple waits. PATCH and redirect make zero automatic retries. A refused operation rolls back before its error is returned.

## Build, launch and quotas

Use JDK 21 and PostgreSQL. Supply passwords and operator credentials through the runtime environment. Use the disposable datasource for Maven verification, which exercises real database writes. Switch to the intended datasource and public origin before deployment.

| Setting | Use |
| --- | --- |
| `SPRING_DATASOURCE_URL` | JDBC URL, for example `jdbc:postgresql://127.0.0.1:5432/shortener` |
| `SPRING_DATASOURCE_USERNAME`, `SPRING_DATASOURCE_PASSWORD` | Connection role and runtime password |
| `SHORTENER_OPERATOR_TOKEN` | Single management credential. Empty or absent disables PATCH. |
| `SHORTENER_PUBLIC_BASE_URL` | Client-facing HTTP(S) origin, default `http://127.0.0.1:8080`. An optional port and trailing slash are allowed. |
| `SERVER_ADDRESS`, `SERVER_PORT` | Bind address and listening port. Use `127.0.0.1` and a disposable port for acceptance launches and configure the public base URL accordingly. |

```sh
./mvnw clean verify
java -jar target/shortener-0.1.0-SNAPSHOT.jar
python3 -m unittest discover -s acceptance -v
```

Each instance keeps two in-memory token buckets per connection peer IP. POST and authorized PATCH share the write bucket. Redirect and analytics share the read bucket. Claims occur before body validation or lookup. Unauthorized PATCH and HEAD do not charge. Refill uses a monotonic clock independent of UTC expiry. Quotas reset on restart, and clients behind a proxy share its connection peer quota because forwarding headers are ignored. At peer capacity, new peers are denied if no idle, fully refilled entry can be reclaimed.

| Positive integer setting | Default |
| --- | ---: |
| `SHORTENER_CREATE_BURST` | 10 |
| `SHORTENER_CREATE_REFILL_PER_MINUTE` | 10 |
| `SHORTENER_READ_BURST` | 120 |
| `SHORTENER_READ_REFILL_PER_MINUTE` | 120 |
| `SHORTENER_MAX_TRACKED_CLIENTS` | 10000 |
| `SHORTENER_CLIENT_IDLE_SECONDS` | 600 |

Production uses `Clock.systemUTC()`. For disposable validation only, set `SPRING_PROFILES_ACTIVE=expiration-test` and point `SHORTENER_TEST_CLOCK_FILE` to a regular local file containing one UTC instant. The service validates it at startup and reads it with a bounded read at each sample. Write a replacement file alongside it and rename it atomically over the configured path. A missing or invalid file in that profile, or a nonempty override outside the profile, prevents startup. A failed clock read during a redirect returns `internal_error` without an increment.

## Packaged checks and expected evidence

Use `URLSHORTENER_JAR` for the built candidate, `URLSHORTENER_BASELINE_JAR` for the separately built v1 baseline, and a writable disposable `URLSHORTENER_TEST_DIR`. The shared acceptance database must match `SHORTENER_TEST_DATABASE`, `PGDATABASE` and the JDBC database name. Set matching libpq `PGHOST`, `PGPORT`, `PGUSER` and password settings (`PGPASSWORD` or an appropriate password file). The upgrade fixture pins its libpq settings to the validated loopback endpoint and uses the datasource password. Put `psql`, `pg_dump` and `pg_restore` on `PATH`. Tests use bounded waits and non-following HTTP clients. The upgrade module is marked `BASELINE_REQUIRED = True`. Retain sanitized output with responses, persisted state, sample sizes and elapsed times. These are expected checks, not observed results.

| Source | Named checks and guarantees |
| --- | --- |
| Frozen v1 HTTP | `test_returned_short_url_and_click_semantics` follows the returned short URL without contacting the destination and checks create, redirect, HEAD and analytics. `test_concurrent_redirects_survive_restart` checks 32 redirects with eight workers, every response and the persisted count across restart. `test_writer_contention_preserves_data_then_recovers` forces create and redirect refusals with a table lock and checks unchanged state before retrying successfully. `test_exact_case_routes_and_response_fields` covers exact-case routing and response shapes. |
| Expiration HTTP | `test_management_authorization` checks disabled and rejected auth, ordering, quota and state. `test_exact_case_set_replace_renew_and_clear`, `test_patch_json_and_body_limits` and `test_patch_shares_post_quota_before_parsing_and_lookup` check the payload, case isolation, state and quota rules. |
| Refusal and recovery | `test_patch_parent_lock_timeout_then_recovery` forces a row lock refusal at 250 ms and expects a response within 2,250 ms under the test conditions. `test_patch_child_mutation_failure_then_recovery` uses a scoped trigger to refuse a child mutation. Both compare state and prove success after removing the fault. |
| Concurrency and deadline | `test_patch_races_redirects` races one PATCH against 32 GETs using eight redirect workers plus one PATCH worker. Count every `302` and `410` and reconcile the `302` total to the SQL count delta. `test_redirect_waits_across_expiry` starts one GET before expiry while a test transaction holds the parent row lock. Confirm the session is blocked using `pg_blocking_pids`, atomically advance to exact expiry, then release the lock before timeout. Expect `410`, no increment and no `Location`. Clear the expiration and prove the next redirect counts once. Record both clock values and observed wait. |
| Java expiration checks | `ShortLinkExpirationTest` exercises service outcomes and clock ordering with a fake. `JdbcExpirationRepositoryTest` checks the PostgreSQL child schema, case isolation, microsecond precision and committed set, replace, clear and cascade behavior. |
| Packaged upgrade | `test_upgrade_preserves_links_and_expiration_across_restart` checks the deadline across candidate restart. `test_failed_upgrade_rolls_back_and_v1_recovers` checks refusal of the DDL and old-binary recovery. |

## Rollout, backup and recovery

Back up the v1 database before upgrade. Pause old writers and drain traffic for a defined recovery point. Verify the database and role before taking the dump or restoring. The following commands assume libpq is configured for the intended host, port and role, and that the restore target has already been provisioned and verified empty. Keep the dump in protected storage.

```sh
pg_dump --format=custom --file="$PRE_UPGRADE_DUMP" --dbname="$V1_DATABASE"
pg_restore --exit-on-error --dbname="$EMPTY_RESTORE_DATABASE" "$PRE_UPGRADE_DUMP"
```

Start one candidate instance with migration privileges, wait for SQL initialization and readiness, and check the parent and child definitions and retained data before admitting traffic or starting more instances. If restore fails, do not use the partial target. Start again with a verified empty target. Reconcile schema and permissions before reopening traffic.

The upgrade fixture keeps its old-JAR source, success target and recovery target separate from each other and from the shared validation database. Use a disposable role with database creation rights or supply all three fresh names through `SHORTENER_UPGRADE_SOURCE_DB`, `SHORTENER_UPGRADE_SUCCESS_DB` and `SHORTENER_UPGRADE_RECOVERY_DB`. Verify each target's exact database, role, plain `127.0.0.1` host and port using `current_database()`, `current_user`, `host(inet_server_addr())` and `inet_server_port()`. Verify emptiness before first use. Launch only the old JAR on the source. Before fixtures, verify the exact v1 parent columns, constraints and count default, zero rows and no child table. Create two links with the old public POST, redirect the first twice without following the destination and record the exact analytics and SQL rows at counts **2 and 0**. Stop v1, make a custom-format dump, restore into the two empty targets with `pg_restore --exit-on-error` and verify the original rows before candidate startup.

- **Successful restore and upgrade.** The candidate adds only the empty child table without altering either parent row. Set a microsecond-precision expiry on the first code and verify the unchanged counts. With the clock one microsecond before expiry, its `302` brings the count to **3**. Stop the candidate, replace the clock file with the exact deadline and restart against the same restored database. Verify the persisted expiry, both original destinations, no control child row and counts **3 and 0**. Then expect `410` without an increment and a control `302` with one increment. Verify final SQL and analytics at **3 and 1**. The separate in-flight test above proves that expiry is evaluated after the lock wait, not at request arrival.
- **Refused migration and old-binary recovery.** On the second restored copy, hold `SHARE` on the parent and start the candidate with `SHORTENER_LOCK_TIMEOUT_MS=250`. Require bounded startup failure with `55P03` and no HTTP readiness. Release the blocker and verify no child table and both original rows at **2 and 0**. Start the old JAR on this same copy, verify both original analytics values and both original redirect locations, and verify an increment on each. Record the failure and recovery times and post-run schema and rows. The recovery path exercised by this check is PostgreSQL statement rollback followed by old-binary restart, not a second restore after failure. Confirm the actual outcome in release evidence before calling it verified.
- **Operational restore after a successful upgrade.** This is a separate, untested recovery path in the suite. The fixture restores a v1 dump to prepare the test copies, not to recover a live upgraded database. A pre-upgrade restore loses all changes after the dump, including new links, redirects and expiration edits. Restarting v1 against a successfully upgraded database ignores stored expirations and can serve and count links v2 would reject. Do not treat binary rollback alone as preserving expiry behavior.
- **Workflow Git recovery.** Recovering the checkout to its recorded revision does not undo PostgreSQL changes. Track database recovery independently.

## Release review and engineering summary

This attempt starts at v1-greenfield `ebcdaa338d084b3e56145a2a70b0977a500f95bc`. Archived decisions explain the design but do not authorize this run. The `p1-2d61854b5986` review prompted the p2 replan to operator-only management and a child table. `p2-b5367107db01` refined governance and evidence. `p3-9fb419aecae9` corrected validator attribution and the deadline check across restart. Former candidate attempt `p4-a852cf9aab80` failed and its checkout was rolled back. This attempt has its own human design approval, `p1-c34d836b47c0` at `2026-12-07T18:15:55.717517+00:00` against the v1 source revision, and requires a separate human release decision on the validated candidate.

1. In the operator's live run directory, reconcile `run.json`, `plan.json`, and the decisions, events and validations in `state.json` with per-attempt evidence and the candidate diff. Confirm the fresh design approval preceded work. The planned first wave runs `expiration`, `http` and `upgrade` in parallel. `junit` depends on `expiration`, and `docs` joins all four. Re-review material changes at their recorded revisions.
2. Trace the requirement to the changed request path and schema under `expiration`, the boundary, auth and race checks under `http`, the restart and refusal checks under `upgrade`, the service and JDBC checks under `junit`, and the operating instructions under `docs`. Use the named checks above to map each guarantee to a task and validator result. Record the exact candidate Git SHA from the validator and match it to the candidate diff and the separate human release decision. A JAR hash identifies the binary, not its Git revision.
3. Require `candidate-junit` for the new code, `original-junit` compilation and execution of the frozen v1 Java tests against candidate code, `original-http` for the frozen v1 HTTP suite against the candidate JAR, and `candidate-http` for the combined suite against the candidate JAR. Attribute the separately built baseline JAR to authentic fixture creation and old-binary recovery in the upgrade module. Any historical v1 results are archived evidence. The validator does not run a fresh full v1-on-v1 suite.
4. Inspect actual post-run schema and counts, original destinations and persisted expiry, the deadline boundary across restart, contention and recovery times, the race sample and outcome totals, and the in-flight lock wait across expiry. Check the failed migration condition, absence of readiness, unchanged rows and successful old-JAR restart on the recovery copy. Retain evidence distinguishing the dump/restore setup from the exercised recovery. Obtain measured outcomes and exact SHAs from validator and release records without a post-validation source or documentation edit.
5. Allow one validation repair with fresh full validation and review of material changes. On repeated failure, use the recorded Git recovery procedure and stop safely without promoting. Record the separate human release decision at the exact validated revision before promotion.

Use the existing workflow metrics CLI from the operator checkout. It is outside this scoped application snapshot. Consult its operator usage or `--help` for the live run-directory inputs. Capture terminal metrics after the human release decision and before promotion archives the run. Report release success as successful releases over observed terminal runs, retry frequency as runs with retries over eligible runs, and verified rollback as verified recoveries over rollback cases, keeping workflow Git recovery distinct from the database test. For repair-to-green time and end-to-end latency including reviews, report the CLI's timing boundaries and the number of measured runs over the eligible cohort. State raw counts and denominators and label unavailable timings or rates as unavailable, not zero. This brownfield case is one of three overall scenarios, not the entire cohort.

Close the engineering summary with the reason for management-only expiry and the child table, the exact revision and artifact identities, the database and clock assumptions, the quota and wait limits, hot-row and rollout risks, and measured compatibility, upgrade and recovery outcomes from the release evidence.
