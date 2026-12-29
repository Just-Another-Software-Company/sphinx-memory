#!/usr/bin/env python3
"""sphinx-memory — schema applier.

Creates the `sphinx` database if it does not exist (on the cluster pointed at
by SPHINX_BASE_DSN), then applies schema.sql to it.

Env:
  SPHINX_BASE_DSN  DSN of an existing database to bootstrap from
                   (default: postgresql://USER:PASSWORD@localhost:5432/postgres)
  SPHINX_DSN       DSN of the sphinx database itself
"""
import os
import pathlib
import sys

import psycopg

HERE = pathlib.Path(__file__).resolve().parent

BASE_DSN = os.environ.get(
    "SPHINX_BASE_DSN",
    "postgresql://USER:PASSWORD@localhost:5432/postgres",
)
SPHINX_DSN = os.environ.get(
    "SPHINX_DSN",
    "postgresql://USER:PASSWORD@localhost:5432/sphinx",
)
DB_NAME = "sphinx"


def main() -> int:
    # 1. create the database if missing
    with psycopg.connect(BASE_DSN, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (DB_NAME,)
        ).fetchone()
        if exists:
            print(f"database {DB_NAME!r} already exists")
        else:
            try:
                conn.execute(f"CREATE DATABASE {DB_NAME}")
                print(f"created database {DB_NAME!r}")
            except psycopg.Error as exc:
                print(f"ERROR: cannot create database {DB_NAME!r}: {exc}",
                      file=sys.stderr)
                return 1

    # 2. apply the schema
    sql = (HERE / "schema.sql").read_text()
    with psycopg.connect(SPHINX_DSN, autocommit=True) as conn:
        conn.execute(sql)
    print("schema applied")

    # 3. verify
    with psycopg.connect(SPHINX_DSN) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' ORDER BY table_name"
        )]
        indexes = [r[0] for r in conn.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' ORDER BY indexname"
        )]
    print(f"tables ({len(tables)}): {tables}")
    print(f"indexes ({len(indexes)}): {indexes}")
    expected = {"entities", "attributes", "relations", "sentences", "topics"}
    missing = expected - set(tables)
    if missing:
        print(f"ERROR: missing tables: {sorted(missing)}", file=sys.stderr)
        return 1
    print("OK: all five sphinx tables present")
    return 0


if __name__ == "__main__":
    sys.exit(main())