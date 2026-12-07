# Update a link that already exists

“Let me set an optional expiration time on a link I already created. Existing links without an expiration must keep working. At or after the expiration time, return 410 Gone and do not count the redirect.”

Inspect the v1 application on `brownfield`. Trace how an existing link is created, redirected and counted. Identify the classes, migration and tests the change will affect. Bring the design and acceptance plan to human review before implementation.

## Behavior and compatibility

- Only an operator may change expiration. Authenticate `PATCH /api/urls/{code}` with a bearer credential from `SHORTENER_OPERATOR_TOKEN`. An unset or empty token disables management with `503`. Reject invalid or missing credentials with `401` before consuming quota, parsing the body or consulting storage. Authorized requests share the existing POST write quota. Require TLS for remote management.
- Accept exactly one JSON field, `expiresAt`. A UTC instant ending in `Z` with up to six fractional digits sets or replaces expiration. JSON `null` clears it. Match the code case-sensitively. Return `200` with `code` and `expiresAt` after commit, or `404` for an unknown code. Setting, renewing or clearing expiration preserves the destination and count. Keep creation and analytics public with their v1 request and response formats.
- Preserve the three-column `public.short_links` table. Add `public.short_link_expirations` with `code` as its primary key and a foreign key to the parent code with cascading delete. Store `expires_at` as non-null `timestamp(6) with time zone`. An absent child row means the link has no deadline. Existing links require no backfill.
- Serialize expiration changes and redirects on the same parent row. After acquiring its lock, read the current expiration and evaluate the UTC clock before incrementing. A live redirect returns `302` only after its increment commits. At or after expiration return `410` with `Cache-Control: no-store`, no `Location` and no increment. Analytics must still return the persisted count.

## Acceptance evidence

- Run the original JUnit and HTTP checks against the candidate. Exercise operator authorization, set, replace, renew and clear through the packaged service. With real PostgreSQL, race PATCH against redirects and reconcile the observed `302` responses with the count increase. Hold the row lock while a redirect waits, advance the test clock to the deadline, then release the lock and verify `410` with the count unchanged.
- Use the packaged v1 executable to create two links in a disposable database with counts of two and zero. Stop v1, dump that database and restore it to two separate empty disposable databases. On the first copy, start v2 and set an expiration on the first link. One microsecond before expiry, expect `302` and a count of three. Restart v2 against the same database at the exact deadline. Expect `410` with the count still three and a live control link whose first redirect takes its count to one.
- On the second restored copy, force the new migration to fail before startup completes. Verify that the child table is absent, then start the v1 executable against that same copy and check both original links and counts. Record the database recovery path actually exercised alongside the HTTP and SQL evidence.
