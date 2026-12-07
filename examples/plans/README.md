# Workflow scenarios

Each plan records the API, schema, task dependencies, file ownership and acceptance checks reviewed before implementation. The release gate is a separate human decision on a tested Git revision.

## Greenfield — build the shortener

The planner started from a Java-free scaffold at `57fef0b`. Design review `p1-59b92163212e` approved Base62 link creation, redirects, lifetime counts and rate limiting. Implementation and packaged HTTP tests ran in parallel. JUnit work followed implementation. Documentation depended on all three tasks. [Reviewed greenfield plan](01-greenfield.json)

The first validation passed with 11 candidate JUnit tests, 4 original HTTP tests and 7 candidate HTTP tests. The operator approved commit `ebcdaa3` for release as `v1-greenfield`.

## Brownfield — add expiration

Starting from `v1-greenfield`, review `p1-c34d836b47c0` approved an operator-only expiration update and a separate PostgreSQL table. Implementation, packaged HTTP tests and tests upgrading data from the original executable ran in parallel. JUnit followed implementation. Documentation followed all four tasks. [Reviewed expiration plan](02-expiration.json)

The first validation found a connection-handling error in the Python upgrade fixture. One repair corrected how it closed the HTTP connection. The second validation passed with 19 candidate JUnit tests, 11 original JUnit tests, 7 original HTTP tests and 17 candidate HTTP tests. The operator approved commit `2abbfc5` for release as `v2-expiration`.

## Ambiguous requirement — make analytics more useful

The planner asked what someone needed to learn beyond the lifetime count. The operator requested seven daily counts and the lifetime total, then revised the proposed interface to return both with one request. Design review `p3-4ed34dd0ffe6` approved extending `GET /api/urls/{code}/analytics`. The seven UTC dates include today and show zero for dates with no recorded redirects. Earlier traffic stays in the lifetime total because the previous service stored no redirect dates. [Reviewed analytics plan](03-analytics.json)

Implementation and acceptance tests ran in parallel at baseline `1d4361a` and were integrated at `8f25551`. Documentation followed both tasks. The validation contract covers concurrent redirects, the UTC day boundary, rollback of both counters on a failed write, and upgrades from the earlier service versions.

Validation on the implemented feature commit passed 19 candidate JUnit tests and 24 candidate HTTP tests. The regression runs passed 19 JUnit and 17 HTTP checks against the new implementation. The original expiration release also passed its 19 JUnit and 17 HTTP checks. The two migration suites used distinct v1 and v2 binaries. In the concurrency check, 32 requests from eight workers all returned a redirect and both counters remained at 32 after restart. A preliminary check caught a test fixture that expected the new table in the older database. The corrected fixture checks each schema against its own release. The combined application and frontend have a separate human release gate. [Execution records for all three scenarios](execution.json)
