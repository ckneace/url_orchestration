# Build a URL shortener

“Build a URL shortener. I can create a short link, follow it, and see its total number of successful redirects. My links and counts survive restart.”

## HTTP and storage

- `POST /api/urls` creates a link and returns 201. Accept an absolute HTTP or HTTPS URL with a host and no embedded username or password. Store it without contacting the destination. Limit the URL to 2,048 UTF-8 bytes and the JSON body to 8 KiB. Return 400 for an invalid URL and 413 for an oversized body, including a streamed body.
- `GET /{code}` returns 302 with the stored URL in Location, or 404 for a missing code. `GET /api/urls/{code}/analytics` returns the total successful redirects. Only a successful redirect increments the count. Use an atomic SQLite update and a file-backed database.
- Use parameterized SQL. Keep submitted URLs and request bodies out of application logs. Return short JSON errors and keep stack traces and database details server-side.

## Base62 codes

Generate exactly eight case-sensitive ASCII characters. Draw each character uniformly from the 62 digits, uppercase letters and lowercase letters using Java's SecureRandom with a bounded draw per character. Preserve case in both routing and SQLite. Enforce uniqueness at insert, and retry a duplicate at most four times after the first attempt. Five collisions return 503 and leave existing links intact.

## Rate limiting

For this single-instance service, keep two independent, configurable in-memory token buckets per client IP. Default the creation bucket to a burst of 10 and a refill of 10 requests per minute. Redirect and analytics requests share a read bucket with a burst of 120 and a refill of 120 requests per minute. Obtain the peer IP from the connection and ignore client-supplied forwarding headers. Document the single-instance and reverse-proxy assumptions, configuration and restart behavior.

Charge attempts before database access, including invalid requests for these routes. A denied request returns 429, a JSON error and a positive whole-second Retry-After header. It creates no link and increments no count. Make token consumption thread-safe, use monotonic time, cap the number of tracked clients and reclaim idle entries. A full client table must keep existing limits effective. Keep the implementation local to the service.

## Acceptance checks

- Exercise all three endpoints over HTTP. Send concurrent redirects, verify exact counts, then restart against the same SQLite file and check the links and counts again.
- Check the code length and alphabet. Use controlled inputs to verify bounded collision retries and exhaustion. Verify that codes differing only by case can identify separate rows.
- With a controllable clock, verify the burst, concurrent claims for the last token, refill, client and route-group isolation, and bounded client tracking. Over HTTP, use small test limits, exhaust a bucket, and verify 429, Retry-After and unchanged persisted state. Changing forwarded-IP headers must leave the limit effective.
- Exercise input-size boundaries and invalid destinations. Confirm the service issues no outbound request when storing the destination and that error responses disclose no internals.
