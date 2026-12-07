# URL shortener engineering workflow

This workflow builds and extends a Spring Boot URL shortener. The planner reads a requirement and inspects the selected Git revision. You review the plan before Java generation and review the tested commit before release.

| Branch | Application | Use |
| --- | --- | --- |
| `greenfield` | Java-free Maven scaffold and initial HTTP checks | Run the greenfield requirement to build the v1 service. |
| `brownfield` | Approved v1 service with link creation, redirects and click counts | Run the expiration requirement against existing code and data. |
| `main` | Released shortener with expiration, lifetime and seven-day analytics, and the React testing page | Run the latest application or start the next change. |

All three branches carry the Python workflow, engineering instructions and requirements. The tags `v1-greenfield`, `v2-expiration` and `v3-analytics` identify the exact commits approved at release review. The starting branches can receive updated instructions while retaining their original application.

The [engineering summary](examples/plans/README.md) records the three scenario plans, decisions, test results, reliability measurements and limitations.

## Set up

Use Python 3.11+ with venv, Git, Java 21, and the OpenAI Codex CLI signed into an authorized account. Set JAVA_HOME to a Java 21 JDK if your shell defaults to another version. Application validation also requires local PostgreSQL server and client tools, including `initdb`, `pg_ctl` and `psql`. On macOS, Homebrew provides them in `postgresql@17`. The Maven Wrapper downloads Maven and project dependencies on first use. The operator CLI uses POSIX file locking.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

The workflow looks for `codex` on PATH, then tries the CLI bundled with ChatGPT for macOS in `/Applications`. If neither is available, design approval stays pending while you set up the CLI.

Pytest exercises the Python workflow. During validation, the runner uses `unittest` to execute the baseline's HTTP tests against the generated JAR, then runs the candidate's HTTP suite. Validation starts a private PostgreSQL server and creates separate disposable databases for the JUnit and HTTP suites. You can start and review a plan without running a database server.

## Run and review

Run the workflow commands from the repository root on `main`. The `--base` option selects the starting Git revision for the isolated run checkout. Each review uses the same run ID and the current revision token printed by the CLI.

On a fresh clone with published branches, create the local starting branches once if they exist only under `origin/`.

```sh
git branch --track greenfield origin/greenfield
git branch --track brownfield origin/brownfield
```

The `live-*` commands below are for an original release. Use `status` to inspect an existing active run. After promotion its records move to `.runs/archive/live-releases/<run-id>/`. For an independent review of an already released stage, choose an unused ID such as `review-brownfield-01` in the start and status commands and follow that run's printed review commands. Release approval records the result under `codex/reviewed/<run-id>`. Promotion uses the canonical live run and preserves existing release tags.

### Greenfield

Start from the Java-free `greenfield` branch.

```sh
.venv/bin/python -m orchestration.cli start --run-id live-greenfield --base greenfield --requirement examples/01-greenfield.md
.venv/bin/python -m orchestration.cli status --run-id live-greenfield
```

Read `.runs/live-greenfield/plan.json`. The CLI prints a `resume --action approve` command at design review. Use that exact command to approve the API, schema and test plan and start implementation. To request changes, use the current revision token with `--action revise --message 'your requested change'`. If the planner asks a clarification question, use the printed `--action answer` command.

At release review, check `.runs/live-greenfield/state.json` for the validation results and review the code in the run checkout.

```sh
git -C .runs/live-greenfield/checkout diff origin/greenfield HEAD -- src pom.xml acceptance docs
```

Approve the passing candidate with the release review command, which includes both the plan revision and the Git commit. Then promote the approved release from `main`.

```sh
.venv/bin/python -m orchestration.promote greenfield
```

The promotion argument is `greenfield`. The script uses it to find the `live-greenfield` run. Promotion advances local `main` and `brownfield` to the validated commit and tags it `v1-greenfield`. IntelliJ on `main` can then load the Java source under `src/main/java`.

### Publish the brownfield baseline to GitHub

Confirm the destination and compare the brownfield application, tests and build files to the v1 release. The diff should produce no output, even if newer instructions have changed the branch's commit.

```sh
git remote get-url origin
git diff --exit-code v1-greenfield brownfield -- src acceptance docs pom.xml .mvn mvnw mvnw.cmd
```

If HTTPS pushes need authentication, sign in to GitHub CLI as an account with write access to `origin`. On macOS, install it with `brew install gh` if `gh` is missing. Complete browser sign-in and set up Git to use the GitHub CLI credential helper. [GitHub CLI authentication](https://docs.github.com/en/github-cli/github-cli/authenticating-with-github-cli)

```sh
gh auth login --hostname github.com --git-protocol https --web
gh auth setup-git --hostname github.com
```

Push the baseline before starting the brownfield run when publishing it to GitHub. The push publishes only the local `brownfield` branch.

```sh
git push origin brownfield
git ls-remote --exit-code origin refs/heads/brownfield
```

### Brownfield expiration

Start from `brownfield` to use the v1 application and current workflow instructions.

```sh
.venv/bin/python -m orchestration.cli start --run-id live-brownfield --base brownfield --requirement examples/02-expiration.md
.venv/bin/python -m orchestration.cli status --run-id live-brownfield
```

Read `.runs/live-brownfield/plan.json` before using the printed design approval command. Check the operator-only PATCH, the additive PostgreSQL table, and how a redirect racing an expiration change returns the correct status and count. The acceptance plan should cover upgrading data created by the old executable and recovering from a failed migration.

Review `.runs/live-brownfield/state.json` and the candidate changes before using the printed release approval command.

```sh
git -C .runs/live-brownfield/checkout diff origin/brownfield HEAD -- src pom.xml acceptance docs
```

For the first v2 release, run promotion from a clean `main` after approving the tested commit. Promotion advances local `main` to the reviewed candidate and tags it `v2-expiration`. The `brownfield` branch keeps the v1 application as the starting point for another independent expiration run.

```sh
.venv/bin/python -m orchestration.promote brownfield
```

### Analytics on an existing service

[03-analytics.md](examples/03-analytics.md) contains the original request and the operator's clarified requirement. The CLI reads the whole input once at startup. Each run uses the same graph as greenfield and expiration, with its own run ID, base revision, plan and approvals.

The planner writes its working plan to `.runs/<run-id>/plan.json`. The JSON files under `examples/plans/` are published copies of past designs and execution results for reviewers. A fresh run plans from the requirement and the selected source revision.

The recorded `live-analytics` run started from the expiration-enabled service on `main` and was approved as `v3-analytics`. Its tests and decisions are in the [execution record](examples/plans/execution.json). In the operator checkout, the complete run is under `.runs/archive/live-releases/live-analytics/`.

For a fresh analytics plan against the v1 service on `brownfield`, use an unused run ID and pass the clarified brief directly.

```sh
.venv/bin/python -m orchestration.cli start --run-id analytics-v1-01 --base brownfield --requirement examples/03-analytics.md
```

To replay the ambiguity, send the quoted opening request to the same CLI. The planner then gets the original question and inspects the same code revision as the recorded run.

```sh
sed -n 's/^> //p' examples/03-analytics.md |
  .venv/bin/python -m orchestration.cli start --run-id analytics-clarify-01 --base 1d4361ad36ee2aa09a0c5184ac5b646a9a9a8911 --requirement /dev/stdin
```

Answer the planner's question with the printed `resume --action answer` command, then review the revised plan before approving implementation. Use `--base brownfield` in the same command to explore the original question against v1.

### Workflow recovery

The metrics command includes active runs, promoted releases and archived failed attempts recorded in this checkout. The engineering summary includes the measured release cohort for readers using a fresh clone.

```sh
.venv/bin/python -m orchestration.cli metrics
```

On a planner or provider interruption, fix the reported issue and retry the existing checkpoint with its run ID.

```sh
.venv/bin/python -m orchestration.cli retry --run-id live-brownfield
```

## Run the reviewed application

On `main`, launch from the repository root with a PostgreSQL database owned by the service role. The local defaults are database `shortener` and role `shortener`. Supply `SPRING_DATASOURCE_PASSWORD` through your environment or secret store and set the connection details for your installation. From an empty local PostgreSQL installation, a database administrator can run `createuser --pwprompt shortener` and `createdb --owner=shortener shortener` once. Set the service password to the one chosen at the prompt. The [service guide](docs/service.md#packaged-validation) includes a standalone validation command that provisions its own disposable databases.

```sh
./mvnw -DskipTests package
export SPRING_DATASOURCE_URL=jdbc:postgresql://127.0.0.1:5432/shortener
export SPRING_DATASOURCE_USERNAME=shortener
java -jar target/shortener-0.1.0-SNAPSHOT.jar
```

### Test from a browser

The `main` branch includes a React and TypeScript client for manual testing. Start the Spring Boot service with the PostgreSQL connection above. With Node.js 22.12 or newer, open a second terminal in the repository root and run:

```sh
npm --prefix frontend ci
npm --prefix frontend run dev
```

Open [the local testing page](http://127.0.0.1:5173). Create a link, open its returned short URL once, then look up analytics for its code to see the lifetime count increase. One request to `GET /api/urls/{code}/analytics` supplies the results. The released backend returns seven UTC dates in `days` and the lifetime total in `redirectCount`.

To test setting or clearing expiration, configure `SHORTENER_OPERATOR_TOKEN` in the Spring Boot process and enter that token in the page. For a different backend address, set `SHORTENER_API_ORIGIN` before starting the frontend and set the backend's `SHORTENER_PUBLIC_BASE_URL` to the address the browser should visit for redirects. The local frontend proxies API requests to the backend, which defaults to `http://127.0.0.1:8080`. Run `npm --prefix frontend run build` to type-check and bundle the client.

## Architecture and evidence

```mermaid
flowchart LR
    P[Plan] -->|Open question| Q[Human clarification] --> P
    P --> D[Human design review]
    D -->|Revise| P
    D -->|Approve| W[Dispatch eligible tasks in parallel]
    W --> J[Join completed tasks]
    J -->|Dependencies remain| W
    J -->|All tasks complete| V[Validate]
    V -->|First failure| F[One repair] --> V
    V -->|Repeated failure| B[Rollback and stop]
    V -->|Pass| R[Human release review]
    R -->|Revise| P
    R -->|Approve| A[Release]
```

- **Application.** Controllers map HTTP to service operations. The domain uses plain Java. Services depend on a repository interface, and the JDBC repository owns PostgreSQL operations. JUnit covers the domain and persistence. The acceptance suite starts a packaged service and sends HTTP requests.
- **Workflow.** orchestration/graph.py wires the planner, clarification, design review, task dispatch, validation, repair and release review. nodes.py checks dependencies and joins each parallel wave. A changed decision produces a new plan revision, records stale approvals and rebuilds affected work. LangGraph SQLite checkpoints retain the run across processes.
- **Coding runtime.** Every role calls the Codex subprocess adapter. The planner inspects a scoped Git snapshot of the selected revision. Workers return proposed file contents from read-only snapshots. Python verifies ownership, artifact digests and original file hashes before committing a wave in the isolated run checkout.
- **Validation.** Python runs the Maven Wrapper and HTTP suites and records exit codes, logs and executed-test counts. For migration checks, the acceptance worker can request the exact baseline executable. The test must create data with the old executable and exercise a disposable database copy with the candidate. Git rollback restores the isolated source checkout. Database restoration uses a separate pristine database copy.
- **Recovery.** A validation failure sends its output to one repair assignment and triggers a fresh build and test pass. A second failure records evidence and restores the run's starting Git revision. Mock-agent pytest cases exercise repair, rollback, revision gates, parallel dispatch and replanning locally.
- **Audit.** .runs/<run-id>/ holds the source SHA, checkpoint database, state.json, plan.json, integration checkout and evidence directory. Evidence includes agent prompts, responses and validation logs. These files stay local. Metrics count terminal runs for release success and verified rollback, runs reaching validation for retry frequency, and observed intervals for recovery and end-to-end latency. JSON null means no observations.
