# Build a URL shortener

“Build a URL shortener. I can create a short link, follow it, and see its total number of successful redirects. My links and counts survive restart.”

## Java layout

Show the `controller`, `service`, `repository` and `model` packages in the plan. Put `ShortLinkRepository` beside its JDBC implementation in `repository`, and put every Java record in `model`. Keep `ShortenerConfiguration.dataSource()` focused on the PostgreSQL connection pool. Use Spring Boot datasource properties (`SPRING_DATASOURCE_URL`, `SPRING_DATASOURCE_USERNAME`, `SPRING_DATASOURCE_PASSWORD`), with credentials supplied at runtime. Discover the service and rate limiter as Spring components and preserve deterministic unit-test constructors.

## HTTP and storage

- `POST /api/urls` accepts an `application/json` object with one string field `url`. After insertion commits, return 201 with JSON fields `code`, `url` (the submitted destination) and `shortUrl` (a usable absolute short link). Build `shortUrl` from the configured HTTP(S) origin `SHORTENER_PUBLIC_BASE_URL` and the code. The default origin is `http://127.0.0.1:8080`. Set it to the client-facing origin in other environments. Request host and forwarding headers must have no effect on the returned origin.
- Accept an absolute HTTP or HTTPS destination with a host and no embedded username or password. Store it without contacting the destination. Limit the URL to 2,048 UTF-8 bytes and the JSON body to 8 KiB. Missing, malformed, unsupported and overlong URL values or duplicate `url` fields return 400. An unsupported media type returns 415. An oversized JSON body returns 413, including a streamed body. Rejected requests create no link.
- `GET /{code}` atomically increments the stored count in SQL (e.g. `redirect_count = redirect_count + 1`). After the increment commits, return 302 with the destination in `Location` and `Cache-Control: no-store` so repeated visits reach the counter. Preserve the destination's own query and fragment and ignore query parameters supplied on the short link. A missing code returns 404. `HEAD /{code}` returns 405 with `Allow: GET` and leaves the count unchanged.
- `GET /api/urls/{code}/analytics` returns 200 with JSON fields `code` and `redirectCount`, a nonnegative integer. Reading analytics leaves the count unchanged.
- Store links and counts in PostgreSQL. Use a `public.short_links` table with `code` (case-sensitive primary key), `destination` (non-null text) and `redirect_count` (nonnegative bigint, initially zero). An atomic `UPDATE ... RETURNING destination` can increment and retrieve the redirect target in one statement.
- Set PostgreSQL `lock_timeout` on each pooled connection from `SHORTENER_LOCK_TIMEOUT_MS` (positive milliseconds, default 5,000). If writer contention prevents a create or redirect from committing, return 503 with a short JSON error. A failed create adds no row. A failed redirect has no `Location` and adds no count. Identify a lock timeout by SQLSTATE `55P03` and roll back any failed transaction. Keep unrelated storage faults distinguishable from contention. Document what the lock wait covers and any separate limit on acquiring a connection.
- Use parameterized SQL. Keep submitted URLs and request bodies out of application logs. JSON errors carry a nonempty `error` string identifying the failure. Keep stack traces and database details server-side.

## Base62 codes

Generate exactly eight case-sensitive ASCII characters. Draw each character uniformly from the 62 digits, uppercase letters and lowercase letters using Java's SecureRandom with a bounded draw per character. Preserve case in both routing and PostgreSQL. Enforce uniqueness at insert with `ON CONFLICT (code) DO NOTHING`. Retry a code collision at most four times after the first attempt. Five collisions return 503 and leave existing links intact.

## Rate limiting

For this single-instance service, keep two independent, configurable in-memory token buckets per client IP. Default the creation bucket to a burst of 10 and a refill of 10 requests per minute. Redirect and analytics requests share a read bucket with a burst of 120 and a refill of 120 requests per minute. Obtain the peer IP from the connection and ignore client-supplied forwarding headers. Document the single-instance and reverse-proxy assumptions, configuration and restart behavior.

Charge attempts before database access, including invalid requests for these routes. A denied request returns 429, a JSON error and a positive whole-second Retry-After header. It creates no link and increments no count. Make token consumption thread-safe, use monotonic time, cap the number of tracked clients and reclaim idle entries. A full client table must keep existing limits effective. Keep the implementation local to the service.

## Acceptance checks

- Follow the exact `shortUrl` from the creation response. Include a request with a different host or forwarded host and confirm the link still uses the configured origin. Check the submitted destination and resulting count through HTTP.
- Configure every HTTP test client that checks a redirect, including the JUnit recovery test, to stop at the service's 302. With an injected Spring Boot 3.5 `TestRestTemplate` named `http`, send the request through `http.withRedirects(DONT_FOLLOW)`. Assert the returned status, `Location`, and persisted count without making a request to the destination.
- Exercise all three endpoints over HTTP. With enough read quota for the test, record a link's starting count and send a known number of concurrent GETs for that code. For every request assert 302, the original `Location` and the `no-store` directive, with redirect following disabled. Verify the final count equals the starting count plus the number of requests, including after restarting the service against the same PostgreSQL database.
- In a second transaction against the disposable PostgreSQL database, acquire `LOCK TABLE short_links IN SHARE MODE` to block inserts and updates while allowing ordinary reads. Exercise both create and redirect over HTTP while the lock is held past the configured wait. Check bounded completion with a stated scheduling margin, 503, no Location, and unchanged rows and counts. Release the lock, repeat both operations, and verify 201, 302 and exactly one new increment. Keep quotas high enough to exercise the database on each request.
- Check the code length and alphabet. Use controlled inputs to verify bounded collision retries and exhaustion. Verify that codes differing only by case can identify separate rows.
- With a controllable clock, verify the burst, concurrent claims for the last token, refill, client and route-group isolation, and bounded client tracking. Over HTTP, use small test limits, exhaust a bucket, and verify 429, Retry-After and unchanged persisted state. Changing forwarded-IP headers must leave the limit effective.
- Exercise input-size boundaries and invalid destinations. Confirm the service issues no outbound request when storing the destination and that error responses disclose no internals.
