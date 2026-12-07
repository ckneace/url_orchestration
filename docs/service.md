# URL shortener service

## Build and run

Use JDK 21 and PostgreSQL. Set the Spring Boot datasource environment variables before building or starting the service. Supply the password at runtime through the deployment environment.

| Variable | Value |
| --- | --- |
| `SPRING_DATASOURCE_URL` | JDBC URL for the service database, such as `jdbc:postgresql://127.0.0.1:5432/shortener` |
| `SPRING_DATASOURCE_USERNAME` | PostgreSQL role with access to the database and the service table |
| `SPRING_DATASOURCE_PASSWORD` | Password for that role |
| `SHORTENER_PUBLIC_BASE_URL` | Client-facing HTTP(S) origin. Defaults to `http://127.0.0.1:8080`. An optional port and trailing slash are allowed. |

Run the build with the disposable PostgreSQL datasource supplied by validation because the JUnit suite exercises real database writes. Before starting the resulting JAR for deployment, switch to the intended runtime datasource and set the client-facing origin.

```sh
./mvnw clean verify
java -jar target/shortener-0.1.0-SNAPSHOT.jar
```

## HTTP API

- `POST /api/urls` accepts `Content-Type: application/json` and a UTF-8 JSON object with exactly one string field, `url`, as in `{"url":"https://example.org/item?q=1#details"}`. The destination must be an absolute HTTP or HTTPS URI with a host and no embedded user information. The decoded string may occupy up to 2,048 UTF-8 bytes. The body may occupy up to 8,192 bytes, including when streamed. Missing, duplicate, extra or invalid fields and malformed JSON are rejected. The service stores the submitted destination without contacting it. After the insert commits, the service returns `201` with `code`, `url` and `shortUrl`. The `url` field contains the submitted string. Use the exact absolute `shortUrl` from the response. The configured public origin controls that field independently of `Host` and forwarding headers.
- `GET /{code}` returns `302` after committing one increment. `Location` points to the stored destination and preserves its query and fragment. The service ignores the query on the short link and sends `Cache-Control: no-store` so repeat visits can reach the counter. A successful redirect counts when the service commits the increment, independently of whether the destination responds. `HEAD /{code}` returns an empty `405` with `Allow: GET` and leaves the count unchanged.
- `GET /api/urls/{code}/analytics` returns `200` with `code` and `redirectCount`, a nonnegative integer. This read leaves the count unchanged. Both GET routes return `404` for unknown codes when quota permits the lookup.

API error bodies use `application/json` with a nonempty `error` identifier, for example `{"error":"invalid_request"}`.

| Status | Identifier | Condition |
| --- | --- | --- |
| `400` | `invalid_request` | Invalid JSON, fields or destination |
| `404` | `not_found` | Unknown code on either GET route |
| `413` | `body_too_large` | JSON body exceeds 8,192 bytes |
| `415` | `unsupported_media_type` | Missing or unsupported create media type |
| `429` | `rate_limited` | Peer quota denial. `Retry-After` is a positive whole number of seconds. |
| `503` | `storage_busy` | PostgreSQL lock timeout during a write |
| `503` | `code_collision_exhausted` | All five insert attempts collided |
| `500` | `internal_error` | Unexpected failure, including unrelated database errors such as counter overflow |

Rejected creates and refused writes add no row. Rejected or failed redirect mutations add no count and return no `Location`. Request diagnostics record the route template, status, elapsed milliseconds and a safe failure category. Unexpected database errors are categorized as `storage_error`. Keep destinations, bodies and raw database messages out of request diagnostics. Public errors expose only the identifier, with stack traces and database details kept server-side.

## PostgreSQL and durability

The approved initial DDL covers `public.short_links`, its primary-key index, constraints and default. Obtain operator approval for the initial DDL before deployment. At startup Spring runs `schema.sql`, which uses `CREATE TABLE IF NOT EXISTS`. The database role needs access to the `public` schema, permission to create the table during initial provisioning, and `SELECT`, `INSERT` and `UPDATE` access for service operations. An existing compatible table retains its rows and counts across startup and restart. Resolve incompatible pre-existing schema before deployment. Startup initialization performs no data rewrites.

| Column | Definition |
| --- | --- |
| `code` | `varchar(8) COLLATE "C"` primary key with `CHECK (code ~ '^[0-9A-Za-z]{8}$')` |
| `destination` | Non-null `text` |
| `redirect_count` | Non-null `bigint` with default `0` and a nonnegative check |

The generator makes eight uniform bounded `SecureRandom` draws from the 62 ASCII digits and letters. Routing and storage preserve case. Each create attempt uses a parameterized `INSERT ... ON CONFLICT (code) DO NOTHING`. A conflict preserves the existing row and permits up to four retries after the first attempt. A successful insert commits the new row at count zero before `201` can be sent. A redirect uses a parameterized `UPDATE` with `redirect_count = redirect_count + 1` and `RETURNING destination`. The single statement preserves concurrent increments and commits before the controller returns `302`. Analytics uses a parameterized `SELECT`.

Each write attempt runs as a single autocommit statement. PostgreSQL rolls back a failed statement before the application returns an error. The repository maps writer SQLSTATE `55P03` to `storage_busy` and propagates unrelated failures for separate handling. `SHORTENER_LOCK_TIMEOUT_MS` is a positive integer in milliseconds and defaults to 5,000. The pool sets PostgreSQL `lock_timeout` on every physical connection. The limit applies to each lock acquisition, so multiple acquisitions or insert attempts can each incur a wait. HikariCP separately allows up to 2,000 ms to obtain a pooled connection. Neither limit bounds total request time.

## Rate limits

Each connection peer IP has two independent in-memory token buckets. Create and both GET routes charge attempts before validation or database access, including invalid input and lookup misses. Redirect and analytics share the read bucket. Explicit HEAD rejection takes precedence over charging. The service uses the connection peer IP and ignores client-supplied forwarding headers.

| Positive integer setting | Default | Meaning |
| --- | ---: | --- |
| `SHORTENER_CREATE_BURST` | 10 | Create bucket capacity |
| `SHORTENER_CREATE_REFILL_PER_MINUTE` | 10 | Create tokens replenished per minute |
| `SHORTENER_READ_BURST` | 120 | Shared read bucket capacity |
| `SHORTENER_READ_REFILL_PER_MINUTE` | 120 | Read tokens replenished per minute |
| `SHORTENER_MAX_TRACKED_CLIENTS` | 10,000 | Maximum peer entries |
| `SHORTENER_CLIENT_IDLE_SECONDS` | 600 | Idle time required before a fully refilled entry can be reclaimed |

Token claims are thread-safe and refill uses monotonic time. At capacity the service denies new peers if no idle, fully refilled entry can be reclaimed. Existing peers remain subject to their limits. Quotas apply within a single instance and reset on restart. Clients behind a reverse proxy share the proxy's peer IP quota. Links and counts remain in PostgreSQL through a restart.

## Code layout

The Spring Boot application uses component discovery and constructor injection under `com.example.shortener`.

- `controller` owns HTTP routing, request filtering and error mapping. `ShortLinkController` charges the create attempt and parses the body before calling `ShortLinkService`. After the repository insert succeeds, the controller returns `CreateShortLinkResponse` with the configured absolute short URL.
- `service` owns the use cases, Base62 generation and rate limiting. Random generation and monotonic time can be replaced in unit tests.
- `repository` contains `ShortLinkRepository` and `JdbcShortLinkRepository`. The JDBC implementation owns the SQL.
- `model` holds the Java records, including `ShortLink`, request and response records, and the error record. These are independent of Spring and JDBC.

`ShortenerConfiguration.dataSource()` binds the standard datasource properties and configures the PostgreSQL connection pool.

## Validation

From the project root, run `./mvnw clean verify` for the [JUnit suite](../src/test/java/com/example/shortener). For the [reviewed packaged HTTP checks](../acceptance/test_greenfield_contract.py) and [supplemental HTTP checks](../acceptance/test_shortener_limits.py), run the following against the built JAR.

```sh
python3 -m unittest discover -s acceptance -v
```

Use validation's disposable PostgreSQL database on loopback. The HTTP suite needs `psql` on `PATH` and matching libpq settings (`PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` and password via `PGPASSWORD` or a password file). Set `SHORTENER_TEST_DATABASE` to the same database name as `PGDATABASE` and point `SPRING_DATASOURCE_URL` at that exact host, port and database. Set `URLSHORTENER_JAR` to the candidate JAR and `URLSHORTENER_TEST_DIR` to a writable disposable directory. Retain Maven and Python output with the candidate revision, including the JUnit contention timings and supplemental HTTP check counts.

The checkout contains the following test conditions and assertions. Candidate execution results and elapsed measurements are pending validation.

| Check | Sample and expected outcome |
| --- | --- |
| Packaged create and follow | `test_returned_short_url_and_click_semantics` creates one link using alternate Host and forwarded-host values, uses the returned URL, and checks two redirects with the original query and fragment. HEAD and analytics leave the count unchanged, the two redirects bring it to two, and a local destination listener receives no connection. |
| Packaged concurrency and restart | `test_concurrent_redirects_survive_restart` sends 32 GETs to one link with eight workers and the default read quota. It checks `302`, the original `Location` and `no-store` on every response, and a count increase of exactly 32 before and after restart against the same database. |
| Packaged writer contention and recovery | `test_writer_contention_preserves_data_then_recovers` uses a second transaction holding `LOCK TABLE public.short_links IN SHARE MODE`. One create and one redirect must each return `503` with no `Location` within 2,250 ms, combining a 250 ms lock wait and a 2,000 ms scheduling margin. The stored rows and counts must match their starting values. After lock release, one retry of each must return `201` and `302`, with a new zero-count row and exactly one increment on the original row. |
| JUnit writer contention and recovery | `WriterRecoveryTest` repeats one blocked create and redirect at the same 250 ms lock timeout and 2,000 ms margin, with burst and refill set to 1,000 for both quota groups. It checks `storage_busy`, no `Location` and unchanged rows after each failure, then checks one successful retry of each and analytics at count one after rollback releases the blocker. |
| Redirect clients | Python uses `http.client` to read the `302` directly. The JUnit recovery test sends redirects via `http.withRedirects(DONT_FOLLOW)` and checks status, `Location` and stored count without contacting the destination. |
| Code and JDBC behavior | JUnit checks 128 generated codes against the eight-character Base62 alphabet, then uses controlled collisions for success on attempt five and exhaustion after five conflicts. JDBC checks case-distinct rows, the zero default and the nonnegative constraint, eight concurrent increments using four workers, and `731ms` on two simultaneously borrowed PostgreSQL connections. |
| Quotas | JUnit uses a controllable clock to check burst, refill, isolation and idle reclamation. Eight simultaneous claims for the final token must yield one grant. The packaged quota check sets bursts to one create and three reads with each refill at one per minute. An invalid create and a read miss consume quota. Four denials must include positive `Retry-After` and preserve stored state, including the denials with changed forwarding headers. |
| Input limits and case-sensitive HTTP routing | The supplemental suite checks three accepted and eleven rejected requests at and around the 2,048-byte destination and 8,192-byte body limits, including chunked bodies and invalid destinations. The reviewed suite also checks unsupported media and duplicate `url` fields. The supplemental routing check seeds two case-distinct codes and checks three redirects, two analytics reads and case-mismatched lookups. |
