# URL shortener engineering workflow

This project starts with the Maven build configuration and a Python workflow. The first planner inspects the checkout and proposes a service design. Java generation begins only after a human approves that plan. Each approved release gets its own local branch, where the Spring Boot service can run on its own.

## Set up

Use Python 3.11+ with venv, Git, Java 21, and the OpenAI Codex CLI signed into an authorized account. Set JAVA_HOME to a Java 21 JDK if your shell defaults to another version. The Maven Wrapper downloads Maven and project dependencies on first use. The operator CLI uses POSIX file locking.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

The workflow looks for `codex` on PATH, then tries the CLI bundled with ChatGPT for macOS in `/Applications`. If neither is available, design approval stays pending while you set up the CLI.

## Run and review

Start at the repository root. Each start resolves its base to a full commit ID and takes one requirement. Keep the same run ID across reviews.

```sh
.venv/bin/python -m orchestration.cli start --run-id greenfield --requirement examples/01-greenfield.md
.venv/bin/python -m orchestration.cli status --run-id greenfield
```

The CLI prints the question, a path to the full plan and a copyable resume command with the review token. Read the API, schema, affected files and acceptance checks before approving. For changes, use the same command with `--action revise --message 'your requested change'`. A clarification takes `--action answer --message 'your answer'`. At release review, inspect the validation records in the run's state.json and review the diff in its checkout.

```sh
git -C .runs/greenfield/checkout diff "$(git rev-parse HEAD)" HEAD -- src pom.xml acceptance docs
```

After approving the greenfield release, start the existing-link change from its reviewed branch. Review the schema proposal before implementation. Run the ambiguous request independently from the same known greenfield revision and answer the planner's question.

```sh
.venv/bin/python -m orchestration.cli start --run-id expiration --base codex/reviewed/greenfield --requirement examples/02-expiration.md
.venv/bin/python -m orchestration.cli start --run-id analytics --base codex/reviewed/greenfield --requirement examples/03-analytics.md
.venv/bin/python -m orchestration.cli metrics
```

On a planner or provider interruption, fix the reported issue and retry the same checkpoint.

```sh
.venv/bin/python -m orchestration.cli retry --run-id greenfield
```

## Run the reviewed application

After release approval, the workflow records the validated SHA under `codex/reviewed/<run-id>`. To build and launch the reviewed service in a clean shell, select the desired branch. The generated docs/service.md on that branch describes the agreed HTTP contract.

```sh
git switch codex/reviewed/greenfield
./mvnw clean verify
SHORTENER_DB="$PWD/shortener.db" java -jar target/shortener-0.1.0-SNAPSHOT.jar
```

## Architecture and evidence

- **Application.** Controllers map HTTP to service operations. The domain uses plain Java. Services depend on a repository interface, and the JDBC repository owns SQLite operations. JUnit covers the domain and persistence. The acceptance suite starts a packaged service and sends HTTP requests.
- **Workflow.** orchestration/graph.py wires the planner, clarification, design review, task dispatch, validation, repair and release review. nodes.py checks dependencies and joins each parallel wave. A changed decision produces a new plan revision, records stale approvals and rebuilds affected work. LangGraph SQLite checkpoints retain the run across processes.
- **Coding runtime.** Every role calls the Codex subprocess adapter. The planner inspects a scoped Git snapshot of the selected revision. Workers return proposed file contents from read-only snapshots. Python verifies ownership, artifact digests and original file hashes before committing a wave in the isolated run checkout.
- **Validation.** Python runs the Maven Wrapper and HTTP suites and records exit codes, logs and executed-test counts. For migration checks, the acceptance worker can request the exact baseline executable. The test must create data with the old executable and exercise a disposable database copy with the candidate. Git rollback restores the isolated source checkout. Database restoration uses a separate pristine database copy.
- **Recovery.** A validation failure sends its output to one repair assignment and triggers a fresh build and test pass. A second failure records evidence and restores the run's starting Git revision. Mock-agent pytest cases exercise repair, rollback, revision gates, parallel dispatch and replanning locally.
- **Audit.** .runs/<run-id>/ holds the source SHA, checkpoint database, state.json, plan.json, integration checkout and evidence directory. Evidence includes agent prompts, responses and validation logs. These files stay local. Metrics count terminal runs for release success and verified rollback, runs reaching validation for retry frequency, and observed intervals for recovery and end-to-end latency. JSON null means no observations.
