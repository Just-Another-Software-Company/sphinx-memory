#!/usr/bin/env python3
"""Hermetic tests for the sentence parser and the capture-gate extractor.

No database access anywhere in this file. Runs under pytest, or directly
with plain asserts:

    python3 tests/test_parse.py
"""
import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "app")
if APP not in sys.path:
    sys.path.insert(0, APP)

try:
    import psycopg  # noqa: F401  (sphinx/gate import it at module level)
    _HAVE_DEPS = True
except ImportError:
    _HAVE_DEPS = False

sx = gate = None
if _HAVE_DEPS:
    import sphinx as sx
    import gate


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
        _skip("psycopg not installed — cannot import sphinx/gate")


# --- parse_sentence: controlled-vocabulary relations -------------------------
# NOTE: parse_sentence() runs the body through parse_confidence_words(), which
# lowercases it unconditionally — parsed refs are always lowercase (entity
# slugs/aliases are lowercase by design; display names are restored later via
# classify_ref()/title()).

def test_verb_map_works_at():
    _need()
    p = sx.parse_sentence("Alice works at Acme Corp.")
    assert p["predicate"] == "works-at"
    assert p["subject_ref"] == "alice"
    assert p["object_ref"] == "acme corp"


def test_verb_map_depends_on():
    _need()
    p = sx.parse_sentence("app billing depends on app auth")
    assert p["predicate"] == "depends-on"
    assert p["subject_ref"] == "app billing"
    assert p["object_ref"] == "app auth"


def test_verb_map_longest_phrase_wins():
    _need()
    # "is a member of" must win over the bare "is" fallback
    p = sx.parse_sentence("Alice is a member of concept platform-team")
    assert p["predicate"] == "member-of"
    assert p["object_ref"] == "concept platform-team"


def test_are_normalizes_to_is():
    _need()
    p = sx.parse_sentence("the kids are 5")
    assert p["predicate"] == "is"
    assert p["value"] == "5"


# --- parse_sentence: numeric / kinship / has ----------------------------------

def test_is_numeric():
    _need()
    p = sx.parse_sentence("Alice is 45")
    assert p["predicate"] == "is"
    assert p["value"] == "45"


def test_kinship_subject_numeric():
    _need()
    p = sx.parse_sentence("my child Alice is 14 years old")
    assert p["kin"] == "child"
    assert p["subject_ref"] == "my child alice"  # body is lowercased
    assert p["value"] == "14"


def test_kinship_object_form():
    _need()
    p = sx.parse_sentence("Alice is my spouse")
    assert p["kin"] == "spouse"
    assert p["kin_on"] == "object"
    assert p["object_ref"] == "my spouse"


def test_has_object_ref_keeps_key_and_value():
    _need()
    p = sx.parse_sentence("Alice has email alice@example.com")
    assert p["predicate"] == "has"
    # record() splits this on the first space; the parser keeps the whole
    # "key value" remainder in object_ref
    assert p["object_ref"] == "email alice@example.com"


# --- parse_sentence: modifiers ------------------------------------------------

def test_confidence_adverbs():
    _need()
    assert sx.parse_confidence_words("definitely Alice is 45")[0] == "operator"
    assert sx.parse_confidence_words("probably Alice is 45")[0] == "session"
    assert sx.parse_confidence_words("maybe Alice is 45")[0] == "inferred"
    p = sx.parse_sentence("probably Alice is 45")
    assert p["confidence"] == "session"
    # (the confidence strip lowercases the remainder — subject is "alice")
    assert p["predicate"] == "is"
    assert p["value"] == "45"


def test_as_of_suffix():
    _need()
    p = sx.parse_sentence("Alice works at Acme Corp as-of 2026-01-15")
    assert p["as_of"] == dt.date(2026, 1, 15)
    assert p["object_ref"] == "acme corp"  # body is lowercased


def test_no_verb_yields_empty_parse():
    _need()
    p = sx.parse_sentence("Alice goes home")
    assert p["predicate"] is None
    assert p["subject_ref"] is None
    assert p["text"] == "Alice goes home"  # unparseable sentences are still loggable


# --- helpers: classify_ref / kinship_of / slugify / age ----------------------

def test_classify_ref():
    _need()
    assert sx.classify_ref("app xyz")[:2] == ("app", "xyz")
    assert sx.classify_ref("company Acme")[:2] == ("org", "acme")
    t, slug, disp, aliases = sx.classify_ref("Alice")
    assert (t, slug, disp) == ("person", "alice", "Alice")
    assert "alice" in aliases
    t, slug, _disp, _aliases = sx.classify_ref("my wife")
    assert (t, slug) == ("person", "wife")


def test_kinship_of():
    _need()
    assert sx.kinship_of("my daughter") == ("daughter", None)
    assert sx.kinship_of("my child Alice") == ("child", "alice")
    assert sx.kinship_of("the wife") == ("wife", None)
    assert sx.kinship_of("Alice") == (None, None)


def test_slugify():
    _need()
    assert sx.slugify("My Great Project!") == "great-project"
    assert sx.slugify("The Office") == "office"


def test_age_from_birth_known_truth():
    _need()
    # exact birthday -> whole years
    assert sx.age_from_birth("1990-01-01", ref=dt.date(2026, 1, 1)) == "36y"
    # one month old
    assert sx.age_from_birth("2000-06-15", ref=dt.date(2000, 7, 15)) == "1mo"
    # eight days old
    assert sx.age_from_birth("2026-12-20", ref=dt.date(2026, 12, 28)) == "8d"
    # year-only precision is approximate ("~")
    approx = sx.age_from_birth("1990", ref=dt.date(2026, 6, 15))
    assert approx.startswith("~") and approx.endswith("y")
    # unusable inputs
    assert sx.age_from_birth("not-a-date") is None
    assert sx.age_from_birth("2030-01-01", ref=dt.date(2026, 1, 1)) is None


# --- gate.extract: rule-based candidate extraction ---------------------------

def test_gate_extract_kin_age():
    _need()
    out = gate.extract("my daughter Alice is 14")
    assert "my daughter Alice is 14" in out


def test_gate_extract_kin_normalization():
    _need()
    out = gate.extract("my kid Sam is 7 years old")
    assert "my child Sam is 7" in out


def test_gate_extract_likes():
    _need()
    out = gate.extract("my daughter Alice loves drawing")
    assert "my daughter Alice likes concept drawing" in out
    out = gate.extract("I like jazz")
    assert "the operator likes concept jazz" in out


def test_gate_extract_work_and_self_age():
    _need()
    out = gate.extract("I work at Acme Corp")
    assert "the operator works at Acme Corp" in out
    out = gate.extract("I am 45")
    assert "the operator has age 45" in out


def test_gate_extract_name_works_at():
    _need()
    out = gate.extract("Alice works at Acme Corp")
    assert "Alice works at Acme Corp" in out


def test_gate_extract_dedupes_within_text():
    _need()
    out = gate.extract("I like jazz. I like jazz.")
    assert out.count("the operator likes concept jazz") == 1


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
        except BaseException as exc:  # pytest's Skipped can surface too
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
