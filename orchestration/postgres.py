"""Private PostgreSQL instance used only for validating a release candidate."""

import os
import secrets
import shutil
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path


def _command(argv, *, env=None, stdin=None):
    result = subprocess.run(argv, input=stdin, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=90, env=env)
    if result.returncode:
        raise ValueError(f"PostgreSQL validation setup: {Path(argv[0]).name} failed.\n{result.stdout[-2000:]}")
    return result.stdout.strip()


@contextmanager
def postgres_cluster(work: Path):
    """Yield a function creating a fresh test database and its process environment."""
    pg_ctl = shutil.which("pg_ctl")
    if pg_ctl:
        bindir = Path(pg_ctl).resolve().parent
    elif shutil.which("pg_config"):
        bindir = Path(_command(["pg_config", "--bindir"]))
    else:
        raise ValueError("Install PostgreSQL server tools and put pg_ctl or pg_config on PATH.")
    for name in ("initdb", "pg_ctl", "createdb", "psql"):
        if not os.access(bindir / name, os.X_OK):
            raise ValueError(f"Missing PostgreSQL server or client tool: {bindir / name}")

    cluster = work / "postgres-data"
    password_file = work / "postgres-init-password"
    admin_password = secrets.token_hex(24)
    test_password = secrets.token_hex(24)
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PG", "SPRING_DATASOURCE_", "SHORTENER_", "URLSHORTENER_"))}
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", os.defpath)
    password_file.write_text(admin_password + "\n")
    try:
        _command([bindir / "initdb", "-D", cluster, "--username=shortener_validator",
                  "--auth=scram-sha-256", "--pwfile", password_file, "--encoding=UTF8",
                  "--locale=C", "--no-sync"], env=env)
    finally:
        password_file.unlink()

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    with (cluster / "postgresql.conf").open("a") as config:
        config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n")
    admin = {**env, "PGHOST": "127.0.0.1", "PGPORT": str(port), "PGDATABASE": "postgres",
             "PGUSER": "shortener_validator", "PGPASSWORD": admin_password, "PGCONNECT_TIMEOUT": "5"}

    def database_env(label: str):
        database = "shortener_" + label.replace("-", "_")
        _command([bindir / "createdb", "--owner=shortener_test", "--", database], env=admin)
        return {**admin, "PGDATABASE": database, "PGUSER": "shortener_test", "PGPASSWORD": test_password,
                "SHORTENER_TEST_DATABASE": database,
                "SPRING_DATASOURCE_URL": f"jdbc:postgresql://127.0.0.1:{port}/{database}",
                "SPRING_DATASOURCE_USERNAME": "shortener_test", "SPRING_DATASOURCE_PASSWORD": test_password}

    try:
        _command([bindir / "pg_ctl", "-D", cluster, "-l", work / "postgres.log", "-w", "start"], env=env)
        # The brownfield upgrade tests restore into additional databases on this instance.
        _command([bindir / "psql", "-X", "-w", "-v", "ON_ERROR_STOP=1"], env=admin,
                 stdin=f"CREATE ROLE shortener_test LOGIN CREATEDB PASSWORD '{test_password}';\n")
        yield database_env
    finally:
        if (cluster / "postmaster.pid").exists():
            _command([bindir / "pg_ctl", "-D", cluster, "-w", "-m", "immediate", "stop"], env=env)
