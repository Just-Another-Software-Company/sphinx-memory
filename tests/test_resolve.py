#!/usr/bin/env python3
"""Resolve-ladder tests: exact alias > label/id > name-attr > fuzzy.

Hermetic by default: a fake connection answers the ladder's tier queries
by SQL fragment, so no database is ever touched.

An optional real-database round trip runs ONLY when SPHINX_TEST_DSN is set
to a scratch database with the schema applied; it works inside a
transaction that is always rolled back (nothing persists) and skips
gracefully when the env var is unset or the server is unreachable.

    python3 tests/test_resolve.py
"""
import os
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "app")
if APP not in sys.path:
    sys.path.insert(0, APP)

try:
    import psycopg
    _HAVE_PSYCOPG = True
except ImportError:
    psycopg = None
    _HAVE_PSYCOPG = False

sx = None
if _HAVE_PSYCOPG:
    import sphinx as sx

TEST_DSN = os.environ.get("SPHINX_TEST_DSN")

ALICE = ("person:alice", "person", "Alice")
ALICE2 = ("person:alice2", "person", "Alice 2")


class Skip(Exception):
    """Test cannot run in this environment."""


def _skip(msg):
    try:
        import pytest
        pytest.skip(msg)
    except ImportError:
        raise Skip(msg)


def _need():
    if sx is None:
        _skip("psycopg not installed — cannot import sphinx")


# --- fake connection: routes canned rows by SQL fragment ----------------------

class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    """Answers sphinx.resolve()'s tier queries by distinctive SQL fragment.

    Fragments mirror the four ladder tiers in sphinx.resolve:
      1. "aliases @>"                        exact-alias tier
      2. "lower(label) = %s OR lower(id)"    label/id tier
      3. "a.key = 'name'"                    name-attribute tier
      4. "LIKE %s"                           fuzzy tier
    """

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        for frag, rows in self.routes.items():
            if frag in sql:
                return _Result(rows)
        return _Result([])


# --- ladder tests (hermetic) ---------------------------------------------------

def test_exact_alias_wins_and_stops_the_ladder():
    _need()
    conn = FakeConn({"aliases @>": [ALICE]})
    r = sx.resolve(conn, "alice")
    assert r["status"] == "found"
    assert r["matches"] == [ALICE]
    assert len(conn.sql) == 1  # first hit ends the walk


def test_label_id_tier():
    _need()
    conn = FakeConn({"lower(label) = %s OR lower(id)": [ALICE]})
    r = sx.resolve(conn, "alice")
    assert r["status"] == "found"
    assert r["matches"] == [ALICE]
    assert len(conn.sql) == 2  # alias tier came up empty


def test_name_attr_tier():
    _need()
    conn = FakeConn({"a.key = 'name'": [ALICE]})
    r = sx.resolve(conn, "alice")
    assert r["status"] == "found"
    assert r["matches"] == [ALICE]
    assert len(conn.sql) == 3


def test_fuzzy_fallback_single_hit_is_found():
    _need()
    conn = FakeConn({"LIKE %s": [ALICE]})
    r = sx.resolve(conn, "ali")
    assert r["status"] == "found"
    assert len(conn.sql) == 4  # all exact tiers came up empty


def test_fuzzy_fallback_multiple_hits_is_ambiguous():
    _need()
    conn = FakeConn({"LIKE %s": [ALICE, ALICE2]})
    r = sx.resolve(conn, "ali")
    assert r["status"] == "ambiguous"
    assert len(r["matches"]) == 2
    assert len(conn.sql) == 4


def test_ambiguous_exact_alias():
    _need()
    conn = FakeConn({"aliases @>": [ALICE, ALICE2]})
    r = sx.resolve(conn, "alice")
    assert r["status"] == "ambiguous"
    assert len(conn.sql) == 1


def test_not_found_without_fuzzy():
    _need()
    conn = FakeConn({})
    r = sx.resolve(conn, "nobody", fuzzy=False)
    assert r["status"] == "not-found"
    assert r["matches"] == []
    assert not any("LIKE" in s for s in conn.sql)


def test_not_found_with_fuzzy():
    _need()
    conn = FakeConn({})
    r = sx.resolve(conn, "nobody")
    assert r["status"] == "not-found"
    assert len(conn.sql) == 4


def test_unique_match_exact_tiers_only():
    _need()
    conn = FakeConn({"aliases @>": [ALICE]})
    eid, status, _matches = sx.unique_match(conn, "alice")
    assert eid == "person:alice"
    assert status == "found"
    conn = FakeConn({})
    eid, status, _matches = sx.unique_match(conn, "nobody")
    assert eid is None
    assert status == "not-found"


# --- optional real-database round trip (rollback-only, opt-in) ----------------

def test_real_db_roundtrip():
    """Record -> resolve against a scratch database; always rolled back."""
    if not _HAVE_PSYCOPG:
        _skip("psycopg not installed")
    if not TEST_DSN:
        _skip("SPHINX_TEST_DSN not set (opt-in real-db test)")
    try:
        conn = psycopg.connect(TEST_DSN)
    except Exception as exc:
        _skip(f"SPHINX_TEST_DSN unreachable: {exc}")
    try:
        ref = "test-entity-" + uuid.uuid4().hex[:8]
        res = sx.record(conn, f"{ref} works at Acme Corp")
        assert res.get("entity_id"), f"record did not apply: {res}"
        r = sx.resolve(conn, ref)
        assert r["status"] == "found"
        assert r["matches"][0][0] == res["entity_id"]
    finally:
        conn.rollback()  # nothing persists — the scratch db stays pristine
        conn.close()


# --- dual-mode runner ---------------------------------------------------------

def _run_direct():
    passed = failed = skipped = 0
    names = [n for n in globals() if n.startswith("test_")]
    for name in names:
        fn = globals()[name]
        if not callable(fn):
            continue
        try:
            fn()
        except Skip as exc:
            skipped += 1
            print(f"SKIP {name}: {exc}")
            continue
        except BaseException as exc:
            if type(exc).__name__ == "Skipped":
                skipped += 1
                print(f"SKIP {name}: {exc}")
            else:
                failed += 1
                print(f"FAIL {name}: {exc!r}")
            continue
        passed += 1
        print(f"PASS {name}")
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_direct())
