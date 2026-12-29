#!/usr/bin/env python3
"""Dedupe / re-assertion tests for the write path (`sphinx.record`).

Hermetic: a fake connection records every (sql, params) call and routes
canned rows by SQL fragment, so no database is ever touched. Covered
semantics:

* Layer-2 sentence dedupe — identical sentence text reuses its sentence
  id (no new sentences row) but still re-applies to the graph.
* Attribute re-assertion — an existing (entity, key, scope, session)
  attribute UPDATEs in place instead of INSERTing.
* Relation re-assertion — same for relations.
* "has <key> <value>" splits the value on the first space.
* Ambiguous subjects are logged only — never auto-merged.

    python3 tests/test_dedupe.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "app")
if APP not in sys.path:
    sys.path.insert(0, APP)

try:
    import psycopg  # noqa: F401  (sphinx imports it at module level)
    _HAVE_DEPS = True
except ImportError:
    _HAVE_DEPS = False

sx = None
if _HAVE_DEPS:
    import sphinx as sx

ALICE = ("person:alice", "person", "Alice")
ALICE2 = ("person:alice2", "person", "Alice 2")


class Skip(Exception):
    """Test cannot run in this environment (missing dependency)."""


def _skip(msg):
    try:
        import pytest
        pytest.skip(msg)
    except ImportError:
        raise Skip(msg)


def _need():
    if sx is None:
        _skip("psycopg not installed — cannot import sphinx")


# --- fake connection ----------------------------------------------------------

class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    """Records every (sql, params) call; routes canned rows by fragment."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []  # [(sql, params), ...]

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        for frag, rows in self.routes.items():
            if frag in sql:
                return _Result(rows)
        return _Result([])

    # -- assertion helpers --
    def has(self, fragment):
        return any(fragment in sql for sql, _ in self.calls)

    def count(self, fragment):
        return sum(1 for sql, _ in self.calls if fragment in sql)

    def params_for(self, fragment):
        return [params for sql, params in self.calls if fragment in sql]


# Common routes: a person subject + fresh-sentence inserts.
_BASE = {
    "SELECT type FROM entities": [("person",)],
    "INSERT INTO sentences": [(101,)],
}


# --- layer-2 sentence dedupe ---------------------------------------------------

def test_identical_sentence_reuses_id_but_still_applies():
    _need()
    routes = dict(_BASE)
    routes["SELECT id FROM sentences WHERE text"] = [(42,)]
    conn = FakeConn(routes)
    res = sx.record(conn, "Alice works at Acme Corp")
    # dedupe: the prior sentence id is reused, nothing new is logged ...
    assert res["sentence_id"] == 42
    assert not conn.has("INSERT INTO sentences")
    # ... but re-assertion semantics still apply to the graph:
    assert res["entity_id"] == "person:alice"
    assert conn.has("INSERT INTO entities")
    assert conn.has("INSERT INTO relations")


def test_new_sentence_is_logged():
    _need()
    conn = FakeConn(dict(_BASE))
    res = sx.record(conn, "Alice works at Acme Corp")
    assert conn.has("INSERT INTO sentences")
    assert res["sentence_id"] == 101  # RETURNING id from the fake


# --- attribute re-assertion -----------------------------------------------------

def test_attribute_reassertion_updates_in_place():
    _need()
    routes = dict(_BASE)
    routes["SELECT id FROM attributes WHERE entity_id"] = [(7,)]
    conn = FakeConn(routes)
    res = sx.record(conn, "Alice has email alice@example.com")
    assert conn.has("UPDATE attributes")
    assert not conn.has("INSERT INTO attributes")
    assert "email='alice@example.com'" in res["applied"]


def test_has_split_value_on_first_space():
    _need()
    routes = dict(_BASE)
    routes["SELECT id FROM attributes WHERE entity_id"] = [(7,)]
    conn = FakeConn(routes)
    sx.record(conn, "Alice has email alice@example.com")
    # the attribute lookup for key 'email' carried exactly key + remainder
    email_lookups = [p for p in conn.params_for("SELECT id FROM attributes")
                     if p and len(p) > 1 and p[1] == "email"]
    assert email_lookups, "no attribute lookup for key 'email'"
    # and the UPDATE wrote the value (params: value_json, conf, as_of, src, id)
    updates = conn.params_for("UPDATE attributes")
    assert updates
    assert any('"alice@example.com"' in u[0] for u in updates)


# --- relation re-assertion -------------------------------------------------------

def test_relation_reassertion_updates_in_place():
    _need()
    routes = dict(_BASE)
    routes["SELECT id FROM relations WHERE subject_id"] = [(9,)]
    conn = FakeConn(routes)
    sx.record(conn, "Alice works at Acme Corp")
    assert conn.has("UPDATE relations")
    assert not conn.has("INSERT INTO relations")


# --- ambiguity is never auto-merged ----------------------------------------------

def test_ambiguous_subject_is_logged_only():
    _need()
    routes = dict(_BASE)
    routes["SELECT id FROM sentences WHERE text"] = [(5,)]
    routes["aliases @>"] = [ALICE, ALICE2]
    conn = FakeConn(routes)
    res = sx.record(conn, "Alice works at Acme Corp")
    assert res["sentence_id"] == 5
    assert res["applied"] == []
    assert "ambiguous subject" in res["note"]
    # no entity was created or merged for the ambiguous subject
    assert not conn.has("INSERT INTO entities")
    assert not conn.has("INSERT INTO relations")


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
