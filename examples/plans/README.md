# Engineering summary and workflow scenarios

Each plan records the API, schema, task dependencies, file ownership and acceptance checks reviewed before implementation. The release gate is a separate human decision on a tested Git revision.

The three released scenarios produced a Spring Boot service backed by PostgreSQL and a React client for manual testing. The Python graph plans from the selected code revision, dispatches independent assignments together, joins their results, and runs the build and HTTP checks against real databases. Operators review the API and schema before implementation and the exact tested commit before release. The graph allows one repair after a failed validation. A second failure restores the run checkout to its starting revision. [Workflow and setup](../../README.md) · [Recorded decisions, checks and release revisions](execution.json)

## Assignment checkpoints

| Checkpoint | What a reviewer can verify |
| --- | --- |
| Understand the requirement | The analytics run records the planner’s question, the operator’s answer, and a second design decision to return seven UTC days and the lifetime total from one endpoint. [Decision history](execution.json) |
| Decompose the work | Each plan lists task owners, files, dependencies and acceptance checks. The greenfield run executed implementation and HTTP test work in parallel, then waited for their results before completing documentation. [Greenfield plan](01-greenfield.json) |
| Reason about existing code | The expiration plan identifies the existing request path, storage and tests affected by the change. The upgrade test seeds data with the previous executable and exercises it with the new one. [Brownfield plan](02-expiration.json) |
| Coordinate and replan | The persisted graph routes work through clarification, design, implementation, validation, repair and release. Workflow tests exercise a design change after implementation, including fresh approval, recomputing dependent work and retaining unrelated results. [Graph](../../orchestration/graph.py) · [Replanning tests](../../tests/test_repair_replan.py) |
| Produce a runnable result | The three tagged releases deliver the service, API and schema changes, tests and service documentation. The latest release includes the React testing page. [Setup and architecture](https://github.com/ckneace/url_orchestration/blob/main/README.md) · [Release records](execution.json) |
| Validate and recover | Packaged HTTP and PostgreSQL checks cover upgrades, concurrent redirects and failed writes. One expiration run recovered after one repair. An earlier attempt exhausted its repair and verified restoration of its starting Git revision. [Results and reliability metrics](#observed-workflow-metrics) |
| Keep high-impact decisions under human control | All three runs record design approval before implementation and release approval on the commit that passed validation. Workers receive a scoped assignment. Tests exercise stale approvals, unauthorized file changes and tampered artifacts. [Approval records](execution.json) · [Workflow tests](../../tests/test_workflow.py) · [File and artifact checks](../../tests/test_runtime.py) |
| Explain engineering decisions and limits | The summary records design rationale, migration assumptions, concurrency limits and local audit storage. It reports release success, retry and rollback frequency, repair time and elapsed time including human review. [Trade-offs](#design-trade-offs-and-operating-limits) · [Measurements](#observed-workflow-metrics) |

## Greenfield — build the shortener

The planner started from a Java-free scaffold at `57fef0b`. Design review `p1-59b92163212e` approved Base62 link creation, redirects, lifetime counts and rate limiting. Implementation and packaged HTTP tests ran in parallel. JUnit work followed implementation. Documentation depended on all three tasks. [Reviewed greenfield plan](01-greenfield.json)

The first validation passed with 11 candidate JUnit tests, 4 original HTTP tests and 7 candidate HTTP tests. The operator approved commit `ebcdaa3` for release as `v1-greenfield`.

## Brownfield — add expiration

Starting from `v1-greenfield`, review `p1-c34d836b47c0` approved an operator-only expiration update and a separate PostgreSQL table. Implementation, packaged HTTP tests and tests upgrading data from the original executable ran in parallel. JUnit followed implementation. Documentation followed all four tasks. [Reviewed expiration plan](02-expiration.json)

The first validation found a connection-handling error in the Python upgrade fixture. One repair corrected how it closed the HTTP connection. The second validation passed with 19 candidate JUnit tests, 11 original JUnit tests, 7 original HTTP tests and 17 candidate HTTP tests. The operator approved commit `2abbfc5` for release as `v2-expiration`.

## Ambiguous requirement — make analytics more useful

The planner asked what someone needed to learn beyond the lifetime count. The operator requested seven daily counts and the lifetime total, then revised the proposed interface to return both with one request. Design review `p3-4ed34dd0ffe6` approved extending `GET /api/urls/{code}/analytics`. The seven UTC dates include today and show zero for dates with no recorded redirects. Earlier traffic stays in the lifetime total because the previous service stored no redirect dates. [Reviewed analytics plan](03-analytics.json)

Implementation and acceptance tests ran in parallel at baseline `1d4361a` and were integrated at `8f25551`. Documentation followed both tasks. The validation contract covers concurrent redirects, the UTC day boundary, rollback of both counters on a failed write, and upgrades from the earlier service versions.

The integrated release candidate passed 19 candidate JUnit tests and 24 candidate HTTP tests. The regression runs passed 19 JUnit and 17 HTTP checks against the new implementation. The original expiration release also passed its 19 JUnit and 17 HTTP checks. The two migration suites used distinct v1 and v2 binaries. In the concurrency check, 32 requests from eight workers all returned a redirect and both counters remained at 32 after restart. A preliminary check caught a fixture that expected the new table in the older database. The corrected fixture checks each schema against its own release.

A Chrome check against the packaged application recorded one analytics GET per click. The lifetime total and all seven displayed daily counts were initially zero. After an actual `302`, the lifetime total and today's bucket both became one and the earlier six remained zero. Both sets of rows matched their API response. The operator approved the integrated service and client at commit `e207687`. [Release evidence and browser observations](execution.json)

## Design trade-offs and operating limits

The existing analytics endpoint serves both counts in one database snapshot, so a caller can display consistent values with one request. A live redirect increments the lifetime counter and one UTC day in a single transaction. That choice makes a storage failure recoverable without a partial increment, but redirects and expiration changes contend on the same parent row for a popular code. The counter records the committed redirect before the HTTP response is sent. Destination visits are outside the service’s observation.

The seven-day display includes today, so today's bucket is partial until UTC midnight. Historical totals survive an upgrade, but earlier software stored no per-redirect dates. A zero for a pre-upgrade day means zero recorded daily counts. Operational deployment assumes a configured PostgreSQL instance, a trusted public origin, appropriate migration privileges, and a TLS-protected edge for operator API access. These checks exercised one local PostgreSQL deployment with up to eight concurrent workers in the cited analytics test. Sustained throughput and service availability remain unmeasured. [Service contract and recovery procedure](https://github.com/ckneace/url_orchestration/blob/main/docs/service.md#packaged-validation)

The operator owns the local checkpoints, approvals and run logs. The runner checks hashes and file ownership before applying worker output. Local access controls and backups protect this evidence. An independently immutable audit archive would require a separate storage system. A new live Codex run can produce different task proposals and implementation details.

## Observed workflow metrics

| Run cohort | Released / terminal | Retried / validated | Verified Git rollbacks / terminal | Mean repair to green | Mean start to terminal |
| --- | ---: | ---: | ---: | ---: | ---: |
| Three final scenario runs | 3/3 | 1/3 | 0/3 | 211.638 s (1 recovery) | 1,806.568 s (3 runs) |
| Earlier failed expiration attempt | 0/1 | 1/1 | 1/1 | No successful recovery | 1,922.232 s (1 run) |
| All recorded attempts | 3/4 | 2/4 | 1/4 | 211.638 s (1 recovery) | 1,835.484 s (4 runs) |

The earlier expiration attempt exhausted its repair and the graph verified its Git rollback. Both expiration attempts reused the same run ID with different start times. Retry frequency counts runs that entered repair after reaching validation. Repair to green measures elapsed time from repair start to a passing validation. End-to-end latency includes planning, implementation, testing and time awaiting human decisions. These observations describe the recorded local runs. A fresh checkout accumulates its own measurements as it runs the workflow. [Metrics implementation](../../orchestration/metrics.py)
