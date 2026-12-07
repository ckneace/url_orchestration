# Improve analytics

## Original request

> Make the analytics more useful.

The existing endpoint showed a lifetime total. That answered “How many redirects has this link ever received?” The open question was what else someone wanted to learn. During `live-analytics`, the operator asked how often a particular link was used **each day over the last seven days**, alongside its **lifetime total**, with one button and one API call.

## Clarified requirement

Extend the existing public `GET /api/urls/{code}/analytics`. Return these three fields in one response.

- `code` — the exact, case-sensitive short code.
- `redirectCount` — all successful redirects for that code, including those before daily tracking began.
- `days` — exactly seven objects containing `date` and `redirectCount`. Use UTC calendar dates, oldest first, from six days ago through today. Show zero for a date with no recorded redirects.

For example, suppose a link has 12 lifetime redirects. Its only recorded activity in the last seven days was three redirects yesterday and two today. Show **12** as the lifetime total and **0, 0, 0, 0, 0, 3, 2** for the seven days. Earlier versions stored no redirect timestamps, so their redirects count toward the total and cannot be assigned to individual days.

## Acceptance checks

- A successful redirect increments its lifetime total and its UTC day together. A failed write rolls both back. Reading analytics leaves both counts unchanged.
- Verify the seven dates across UTC midnight, concurrent redirects, and preservation of lifetime totals when upgrading an existing database. On a baseline with expiration, an expired redirect returns `410` and leaves both counts unchanged.
- In the manual React client on `main`, one click on **Get analytics** makes one GET for the selected code and displays both results from that response. On the v1 `brownfield` branch, verify the same response through the packaged HTTP interface.

The original run used the expiration-enabled service on `main`. An independent run on `brownfield` starts from the v1 service and plans against that code. The same Python graph handles both. The [reviewed plan](plans/03-analytics.json) and [execution record](plans/README.md) describe the original run.
