# Project conventions

Use the current requirement and the approved task contract. Record user-visible behavior in acceptance checks. Keep changes small enough for a Java engineer to explain.

Write plans, service documentation and release notes for the engineers who will operate and maintain the service. Describe configuration, verified behavior and operating limits.

## Application

Build one independently runnable Spring Boot service. Use constructor injection and the following packages under `com.example.shortener`.

- `controller` owns HTTP handlers, filters and error mapping.
- `service` owns use cases, code generation and rate limiting.
- `repository` contains both `ShortLinkRepository` and `JdbcShortLinkRepository`. Keep SQL in the JDBC implementation.
- `model` contains all Java records, including `ShortLink`, request and response records, and any internal value records. Keep these types independent of Spring and JDBC.

Use Spring component discovery and constructor injection for application-owned services and repositories. In `ShortenerConfiguration`, keep the explicit `dataSource()` bean for the PostgreSQL connection pool. Bind the standard Spring Boot datasource properties and configure a finite PostgreSQL lock wait on every physical connection. Keep random code generation and monotonic time replaceable in unit tests.

Return named Java records for the create and analytics responses so a reader can see each public field in one place. Keep the endpoint methods short enough to follow from request to service call to response. Use a shared error mapping when several endpoints handle the same failure.

Use the Maven Wrapper for builds and JUnit for Java tests. Exercise service rules with a fake repository and persistence with real PostgreSQL. Use the disposable database supplied by validation for JDBC and packaged HTTP tests. Each test owns its rows or schema.

## Design and evidence

In the greenfield plan's overview, trace one create request through the proposed controller, service, repository insert and response record. Name the test that exercises that path on the packaged service. Read the committed HTTP tests before assigning new coverage. Add cases for behavior they do not already exercise.

When implementation and JUnit tasks run in parallel, include the constructor and method signatures their code shares in both assignments. If those signatures will be decided during implementation, make the white-box tests depend on that implementation. Packaged HTTP tests can proceed independently against the approved API.

For each operation that changes durable state, identify the invariant, the database operation or transaction that protects it, and the point at which the client can receive success. Specify the HTTP response and the allowed state change if storage refuses the operation. Use a database constraint or atomic statement when it directly expresses the rule.

Bound waits and retries, and state what each limit covers. Map expected storage failures to stable public responses at the application boundary. Keep unexpected failures diagnosable with a safe error category. Request diagnostics should use the route template, status and elapsed time. Omit destinations, bodies and raw database messages.

Test concurrency through the packaged API. Check every response and the resulting persisted state. For a failure guarantee, force the condition on disposable resources, observe the HTTP response and database state, then clear the condition and prove recovery. Report the sample size and conditions alongside results.

For brownfield work, trace the current request path, schema and tests at the selected baseline. Preserve behavior that callers rely on. Keep released migration steps intact and verify an upgrade on a copy of a database populated by the old executable.

## Workflow

Keep orchestration in Python. The graph owns review and dependency decisions, Python runs validation commands, and the coding adapter invokes Codex. Keep the current requirement, approval records and validation evidence under the operator's control. Review designs, material changes and release candidates at their recorded revisions. Use pytest for deterministic workflow tests.
