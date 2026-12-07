# Build a URL shortener

“Build a URL shortener. I can create a short link, follow it, and see its total number of successful redirects. My links and counts survive restart.”

Propose three endpoints. Creating a link with `POST /api/urls` returns 201. Following it with `GET /{code}` returns 302 and a Location header, or 404 for a missing code. `GET /api/urls/{code}/analytics` returns its count.

Validate absolute HTTP/HTTPS URLs and store them without fetching destinations. Enforce unique codes with bounded collision retries. Update counts atomically. Use file-backed SQLite. Exercise the public HTTP interface and restart the service against the same database.
