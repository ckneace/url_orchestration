# Project conventions

Use the current requirement and the approved task contract. Record user-visible behavior in acceptance checks. Keep changes small enough for a Java engineer to explain.

## Application

Build one independently runnable Spring Boot service. Use constructor injection. Keep the domain model independent of Spring and JDBC. Put HTTP mapping in controllers, business rules in services and SQL in a JDBC implementation behind a repository interface. Use the names ShortLinkController, ShortLinkService, ShortLinkRepository, JdbcShortLinkRepository and ShortLink where they fit.

Use the Maven Wrapper for builds and JUnit for Java tests. Exercise service rules with a fake repository and persistence with real SQLite. Test the packaged service through its HTTP interface. Use temporary directories for test data.

## Workflow

Keep orchestration in Python. The graph owns review and dependency decisions, Python runs validation commands, and the coding adapter invokes Codex. Keep the current requirement, approval records and validation evidence under the operator's control. Review designs, material changes and release candidates at their recorded revisions. Use pytest for deterministic workflow tests.
