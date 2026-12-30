#!/usr/bin/env python3
"""JAAM (Just Another Ai Memory; internal codename sphinx) : cross-session entity memory (core library + CLI).

Write path   : structured English sentences ("Alice is my wife", "app xyz
               depends on app 123") → parsed → sentence log + entity graph.
Read path    : entity graph (never the sentences, unless ambiguous/stale).
Clarify loop : ambiguous/not-found reference → ask the operator → the answer
               is persisted (sentence + entity/alias/relation write-back).
Boot pack    : assemble a topic's entity cluster into one compact block.

Env: SPHINX_DSN  PostgreSQL DSN (default: a neutral placeholder — set it to
                 your own database; see README.md)
     SPHINX_HOME state directory (default: ~/.sphinx)
"""
import os
import re
import sys
import datetime as dt
import json

import psycopg

SPHINX_DSN = os.environ.get(
    "SPHINX_DSN",
    "postgresql://USER:PASSWORD@localhost:5432/sphinx",
)

SPHINX_HOME = (os.environ.get("SPHINX_HOME")
               or os.path.join(os.path.expanduser("~"), ".sphinx"))

USER_EID = "person:user"          # the operator (self)
USER_LABEL = "the operator"

# --- controlled predicate vocabulary (relations) ---------------------------
VERB_MAP = {  # spoken verb phrase -> canonical predicate
    "depends on": "depends-on",
    "depends upon": "depends-on",
    "works at": "works-at",
    "works for": "works-at",
    "lives in": "lives-in",
    "is married to": "spouse-of",
    "is the spouse of": "spouse-of",
    "is the child of": "child-of",
    "is the parent of": "parent-of",
    "is part of": "member-of",
    "is a member of": "member-of",
    "member of": "member-of",
    "is built with": "built-with",
    "built with": "built-with",
    "owns": "owns",
    "likes": "likes", "like": "likes",
    "live in": "lives-in", "work at": "works-at", "work for": "works-at",
    "manages": "manages",
    "reports to": "reports-to",
}

# --- kinship: possessive noun -> (predicate, entity-type) -------------------
# "Alice is my wife"  -> alias "my wife" on person:alice + alice spouse-of user
KINSHIP = {
    "wife": "spouse-of", "spouse": "spouse-of", "partner": "spouse-of",
    "husband": "spouse-of",
    "child": "child-of", "son": "child-of", "daughter": "child-of",
    "mother": "parent-of", "father": "parent-of", "parent": "parent-of",
    "mom": "parent-of", "dad": "parent-of",
    "sister": "sibling-of", "brother": "sibling-of", "sibling": "sibling-of",
    "half-sister": "sibling-of", "half-brother": "sibling-of",
    "grandmother": "grandparent-of", "grandfather": "grandparent-of",
    "grandparent": "grandparent-of",
    "aunt": "aunt-of", "uncle": "uncle-of", "cousin": "cousin-of",
    "nephew": "nephew-of", "niece": "niece-of", "in-law": "in-law-of",
    "sister-in-law": "sibling-in-law-of", "brother-in-law": "sibling-in-law-of",
    "mother-in-law": "parent-in-law-of", "father-in-law": "parent-in-law-of",
}

CONFIDENCE_WORDS = {  # leading adverb -> trust tier
    "definitely": "operator",
    "confirmed": "operator",
    "probably": "session",
    "maybe": "inferred",
}

TYPE_PREFIXES = {  # "app xyz" -> (app, xyz)
    "app": "app", "project": "project", "org": "org", "company": "org",
    "place": "place", "pet": "pet", "concept": "concept",
}


def connect():
    return psycopg.connect(SPHINX_DSN)


def today() -> dt.date:
    return dt.date.today()


_BIRTH_RE = re.compile(r"^(19|20)\d{2}(-\d{2}){0,2}$")


def age_from_birth(birth: str, ref=None):
    """'1979-03-04' | '1979-03' | '1979' -> live age string, None if unusable.

    >=1y -> years; <1y -> months; <1mo -> days. Partial dates get '~'.
    """
    b = str(birth).strip()
    if not _BIRTH_RE.match(b):
        return None
    d = today() if ref is None else ref
    try:
        if len(b) == 10:
            bd = dt.date.fromisoformat(b)
            prec = "day"
        elif len(b) == 7:
            bd = dt.date(int(b[:4]), int(b[5:7]), 1)
            prec = "month"
        else:
            bd = dt.date(int(b), 1, 1)
            prec = "year"
    except ValueError:
        return None
    if bd > d:
        return None
    days = (d - bd).days
    months = (d.year - bd.year) * 12 + d.month - bd.month
    if prec == "day" and d.day < bd.day:
        months -= 1
    til = "~" if prec != "day" else ""
    if prec == "year":
        return f"{til}{max(d.year - bd.year - 1, 0)}y"
    if months >= 12:
        return f"{til}{months // 12}y"
    if months >= 1:
        return f"{til}{months}mo"
    return f"{til}{max(days, 0)}d"


def slugify(text: str) -> str:
    """Lowercase, strip possessives/articles, join with dashes."""
    low = re.sub(r"^(my|the|our)\s+", "", text.strip().lower())
    return re.sub(r"[^a-z0-9]+", "-", low).strip("-")


def classify_ref(ref: str):
    """Split a reference into (type, slug, display, aliases).

    "app xyz"     -> ("app",     "xyz",        "xyz",     ["app xyz", "xyz"])
    "my wife"     -> ("person",  "wife",       "my wife", ["my wife"])
    "Alice"       -> ("person",  "alice",      "Alice",   ["alice"])
    "my child riley" -> ("person", "child-riley", "my child riley", [...])
    """
    low = ref.strip().lower()
    aliases = {low}
    m = re.match(r"^(app|project|org|company|place|pet|concept)\s+(.+)$", low)
    if m:
        ptype = TYPE_PREFIXES[m.group(1)]
        slug = slugify(m.group(2))
        aliases.add(slug)
        return ptype, slug, m.group(2), sorted(aliases)
    ptype = "person"
    slug = slugify(low)
    aliases.add(slug)
    return ptype, slug, ref.strip(), sorted(aliases)


def kinship_of(ref: str):
    """If ref is/starts with a possessive kinship noun, return (kin, rest)."""
    low = ref.strip().lower()
    m = re.match(r"^(?:my|the|our)\s+([a-z-]+?)(?:\s+(.+))?$", low)
    if not m:
        return None, None
    kin, rest = m.group(1), m.group(2)
    if kin in KINSHIP:
        return kin, rest
    return None, None


def parse_confidence_words(text: str):
    """Strip leading confidence adverbs; return (confidence_or_None, rest)."""
    low = text.strip().lower()
    conf = None
    changed = True
    while changed:
        changed = False
        for word, tier in CONFIDENCE_WORDS.items():
            if low.startswith(word + " "):
                conf = tier
                low = low[len(word):].strip()
                changed = True
                break
    return conf, low


# --- sentence parser (controlled grammar) ------------------------------------
AS_OF_RE = re.compile(r"\s+as[- ]of\s+(\d{4}-\d{2}-\d{2})\s*$", re.I)
NUM_RE = re.compile(r"^(\d{1,3})(?:\s+years?\s+old)?$")


def parse_sentence(text: str) -> dict:
    """Parse one structured-English sentence.

    Accepted prototype forms:
      "<subj> is <digits>[ years old]"        -> numeric attribute (age)
      "<subj> is my <kin>"                    -> alias + kinship relation
      "my <kin> <name> is <digits>"           -> kin-phrase subject + attribute
      "<subj> <verb phrase> <obj>"            -> controlled-vocabulary relation
      "<subj> has <key> <value>"              -> named attribute
    Returns a dict; fields may be None (unparseable sentences are still logged).
    """
    out = {"text": text, "subject_ref": None, "predicate": None,
           "object_ref": None, "value": None, "kin": None,
           "as_of": None, "confidence": None}
    body = text.strip()
    m = AS_OF_RE.search(body)
    if m:
        out["as_of"] = dt.date.fromisoformat(m.group(1))
        body = body[:m.start()]
    conf, body = parse_confidence_words(body)
    out["confidence"] = conf
    if not body:
        return out

    # locate the verb phrase (VERB_MAP longest-first, then is/has/are)
    verb_span = None
    predicate = None
    for phrase in sorted(VERB_MAP, key=len, reverse=True):
        m = re.search(r"\b" + re.escape(phrase) + r"\b", body, re.I)
        if m:
            verb_span, predicate = m.span(), VERB_MAP[phrase]
            break
    if verb_span is None:
        m = re.search(r"\b(is|has|are)\b", body, re.I)
        if m:
            verb_span, predicate = m.span(), m.group(1).lower()
    if verb_span is None:
        return out
    predicate = "is" if predicate == "are" else predicate
    out["predicate"] = predicate

    left = body[:verb_span[0]].strip()
    right = body[verb_span[1]:].strip(" .")
    if not left:
        return out

    # subject: leading possessive kinship ("my wife alice") -> (kin, rest)
    kin, rest = kinship_of(left)
    out["kin"] = kin
    out["subject_ref"] = left

    # object: numeric value?
    nm = NUM_RE.match(right)
    if nm:
        out["value"] = nm.group(1)
        return out
    okin, orest = kinship_of(right) if right else (None, None)
    if okin:
        out["kin"] = out["kin"] or okin
        out["kin_on"] = "object"
        out["object_ref"] = right
    else:
        out["kin_on"] = None
        out["object_ref"] = right or None
    return out


# --- db write layer ---------------------------------------------------------
def log_sentence(conn, text, subject_ref=None, predicate=None, object_ref=None,
                 as_of=None, confidence="operator", scope="global",
                 session_id=None):
    """Append to the sentence log; returns the sentence id (provenance)."""
    row = conn.execute(
        "INSERT INTO sentences (text, subject_ref, predicate, object_ref,"
        " as_of, confidence, scope, session_id)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
        (text, subject_ref, predicate, object_ref, as_of, confidence,
         scope, session_id)).fetchone()
    return row[0]


def ensure_entity(conn, ref: str, extra_aliases=None) -> str:
    """Resolve-or-create an entity from a reference; returns its id."""
    ptype, slug, display, aliases = classify_ref(ref)
    aliases = set(aliases)
    kin, rest = kinship_of(ref)
    if kin:
        aliases.add(f"my {kin}")
        if rest:
            aliases.add(rest.strip().lower())
    if extra_aliases:
        aliases.update(a.strip().lower() for a in extra_aliases if a.strip())
    eid = f"{ptype}:{slug}"
    row = conn.execute("SELECT id FROM entities WHERE id = %s", (eid,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO entities (id, type, label, aliases)"
            " VALUES (%s,%s,%s,%s::jsonb)",
            (eid, ptype, display or slug, json.dumps(sorted(aliases))))
    else:
        for alias in sorted(aliases):
            add_alias(conn, eid, alias)
    return eid


def add_alias(conn, eid: str, alias: str):
    alias = alias.strip().lower()
    if not alias:
        return
    conn.execute(
        "UPDATE entities SET"
        " aliases = CASE WHEN aliases @> %s::jsonb THEN aliases"
        "                ELSE aliases || %s::jsonb END,"
        " updated_at = now() WHERE id = %s",
        (json.dumps([alias]), json.dumps([alias]), eid))


def ensure_user(conn) -> str:
    """The operator entity (kinship relations point here)."""
    row = conn.execute("SELECT id FROM entities WHERE id = %s",
                       (USER_EID,)).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO entities (id, type, label, aliases)"
            " VALUES (%s,'person',%s,'[]'::jsonb)", (USER_EID, USER_LABEL))
    return USER_EID


def upsert_attribute(conn, eid, key, value, confidence="operator", as_of=None,
                     scope="global", session_id=None, source_sentence_id=None):
    """Re-assertion updates in place (value, confidence, last_verified)."""
    if not isinstance(value, (dict, list, int, float, bool)):
        value = str(value)
    row = conn.execute(
        "SELECT id FROM attributes WHERE entity_id=%s AND key=%s"
        " AND scope=%s AND COALESCE(session_id,'')=%s",
        (eid, key, scope, session_id or "")).fetchone()
    if row:
        conn.execute(
            "UPDATE attributes SET value=%s::jsonb, confidence=%s, as_of=%s,"
            " last_verified=now(), source_sentence_id=%s WHERE id=%s",
            (json.dumps(value), confidence, as_of, source_sentence_id, row[0]))
    else:
        conn.execute(
            "INSERT INTO attributes (entity_id, key, value, confidence, as_of,"
            " last_verified, scope, session_id, source_sentence_id)"
            " VALUES (%s,%s,%s::jsonb,%s,%s,now(),%s,%s,%s)",
            (eid, key, json.dumps(value), confidence, as_of, scope,
             session_id, source_sentence_id))


def upsert_relation(conn, subject_id, predicate, object_id,
                    confidence="operator", as_of=None, scope="global",
                    session_id=None, source_sentence_id=None):
    row = conn.execute(
        "SELECT id FROM relations WHERE subject_id=%s AND predicate=%s"
        " AND object_id=%s AND scope=%s AND COALESCE(session_id,'')=%s",
        (subject_id, predicate, object_id, scope, session_id or "")).fetchone()
    if row:
        conn.execute(
            "UPDATE relations SET confidence=%s, as_of=%s,"
            " source_sentence_id=%s WHERE id=%s",
            (confidence, as_of, source_sentence_id, row[0]))
    else:
        conn.execute(
            "INSERT INTO relations (subject_id, predicate, object_id,"
            " confidence, as_of, scope, session_id, source_sentence_id)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (subject_id, predicate, object_id, confidence, as_of, scope,
             session_id, source_sentence_id))


# --- write: record ----------------------------------------------------------
def record(conn, text, confidence=None, scope=None, session_id=None,
           as_of=None) -> dict:
    """Parse one structured-English sentence and apply it to the graph."""
    p = parse_sentence(text)
    conf = confidence or p["confidence"] or "operator"
    scp = scope or "global"
    sid = session_id
    when = as_of or p["as_of"]

    # Layer-2 dedupe: identical sentence text already logged -> reuse its id
    # (no new sentence row) but still apply to the graph below, so re-assertion
    # semantics (last_verified / derived state) are preserved.
    prior = conn.execute(
        "SELECT id FROM sentences WHERE text = %s ORDER BY id DESC LIMIT 1",
        (text,)).fetchone()
    if prior:
        sent_id = prior[0]
    else:
        sent_id = log_sentence(conn, text, subject_ref=p["subject_ref"],
                               predicate=p["predicate"],
                               object_ref=p["object_ref"], as_of=when,
                               confidence=conf, scope=scp, session_id=sid)
    applied = []
    if not p["subject_ref"]:
        return {"sentence_id": sent_id, "applied": applied,
                "note": "logged only (no subject parsed)"}

    # self-reference normalization: "the operator"/"i"/"me" always mean the
    # canonical operator entity, never a second person
    subj_low = p["subject_ref"].strip().lower()
    if slugify(subj_low) in ("operator", "user", "i", "me", "my"):
        subj_eid = ensure_user(conn)
        if len(subj_low) > 1:  # skip lone "i" — noise in the alias ladder
            add_alias(conn, USER_EID, subj_low)
    else:
        if p.get("kin"):
            _, kin_rest = kinship_of(p["subject_ref"])
        else:
            kin_rest = None
        eid, status, matches = unique_match(conn, kin_rest or p["subject_ref"])
        if status == "ambiguous":
            return {"sentence_id": sent_id, "applied": applied,
                    "note": "ambiguous subject {!r}: {}".format(
                        kin_rest or p["subject_ref"],
                        ", ".join(m[0] for m in matches))}
        subj_eid = eid or ensure_entity(conn, p["subject_ref"])
    applied.append(f"entity {subj_eid}")

    subj_type = conn.execute("SELECT type FROM entities WHERE id=%s",
                             (subj_eid,)).fetchone()[0]
    kin = p.get("kin")

    # person name attribute (from a plain name or the kin-phrase remainder)
    # (skipped for the operator entity: its name comes from identity answers,
    #  never from the generic label)
    if subj_type == "person" and subj_eid != USER_EID:
        _, rest = kinship_of(p["subject_ref"])
        name_src = rest if rest else (None if kin
                                      else classify_ref(p["subject_ref"])[2])
        if name_src:
            upsert_attribute(conn, subj_eid, "name", name_src.title(),
                             confidence=conf, as_of=when, scope=scp,
                             session_id=sid, source_sentence_id=sent_id)

    if kin:
        # kinship -> relation toward the operator (either side of sentence)
        ensure_user(conn)
        upsert_relation(conn, subj_eid, KINSHIP[kin], USER_EID,
                        confidence=conf, as_of=when, scope=scp, session_id=sid,
                        source_sentence_id=sent_id)
        applied.append(f"{KINSHIP[kin]} {USER_EID}")
        if p.get("kin_on") == "object":
            # "Alice is my wife": the kin phrase is an alias on the subject
            add_alias(conn, subj_eid, p["object_ref"])
            applied.append(f"alias {p['object_ref']!r}")
    if p["predicate"] in VERB_MAP.values() and p["object_ref"] \
            and p.get("kin_on") != "object":
        oeid, ostatus, omat = unique_match(conn, p["object_ref"])
        if ostatus == "ambiguous":
            applied.append("ambiguous object {!r}: {}".format(
                p["object_ref"], ", ".join(m[0] for m in omat)))
            obj_eid = None
        else:
            obj_eid = oeid or ensure_entity(conn, p["object_ref"])
        if obj_eid:
            upsert_relation(conn, subj_eid, p["predicate"], obj_eid,
                            confidence=conf, as_of=when, scope=scp,
                            session_id=sid, source_sentence_id=sent_id)
            applied.append(f"{subj_eid} -{p['predicate']}-> {obj_eid}")
    elif p["predicate"] == "is" and p["value"] is not None:
        key = "age" if subj_type == "person" else "number"
        upsert_attribute(conn, subj_eid, key, int(p["value"]),
                         confidence=conf, as_of=when, scope=scp,
                         session_id=sid, source_sentence_id=sent_id)
        applied.append(f"{key}={p['value']}")
    elif p["predicate"] == "has" and p["object_ref"]:
        parts = p["object_ref"].split(None, 1)
        val = parts[1] if len(parts) > 1 else ""
        if val.isdigit():
            val = int(val)
        upsert_attribute(conn, subj_eid, parts[0].lower(), val,
                         confidence=conf, as_of=when, scope=scp,
                         session_id=sid, source_sentence_id=sent_id)
        applied.append(f"{parts[0].lower()}={val!r}")
    elif p["predicate"] == "is" and p["object_ref"] \
            and p.get("kin_on") != "object":
        # plain-name object on a person -> name + alias; else literal "is"
        if subj_type == "person" and subj_eid != USER_EID and re.fullmatch(
                r"[A-Z][\w'-]*(\s+[A-Z][\w'-]*)*", p["object_ref"]):
            add_alias(conn, subj_eid, p["object_ref"])
            upsert_attribute(conn, subj_eid, "name", p["object_ref"].title(),
                             confidence=conf, as_of=when, scope=scp,
                             session_id=sid, source_sentence_id=sent_id)
            applied.append(f"name={p['object_ref'].title()!r} + alias")
        else:
            upsert_attribute(conn, subj_eid, "is", p["object_ref"],
                             confidence=conf, as_of=when, scope=scp,
                             session_id=sid, source_sentence_id=sent_id)
            applied.append(f"is={p['object_ref']!r}")
    return {"sentence_id": sent_id, "entity_id": subj_eid, "applied": applied}


# --- read: resolve + profile -------------------------------------------------
def resolve(conn, ref: str, fuzzy: bool = True) -> dict:
    """Reference -> entity candidates. exact alias > label/id > fuzzy."""
    low = ref.strip().lower()
    exact = conn.execute(
        "SELECT id, type, label FROM entities WHERE aliases @> %s::jsonb",
        (json.dumps([low]),)).fetchall()
    if not exact:
        exact = conn.execute(
            "SELECT id, type, label FROM entities"
            " WHERE lower(label) = %s OR lower(id) = %s",
            (low, low)).fetchall()
    if not exact:
        exact = conn.execute(
            "SELECT e.id, e.type, e.label FROM attributes a"
            " JOIN entities e ON e.id = a.entity_id"
            " WHERE a.key = 'name' AND lower(a.value #>> '{}') = %s",
            (low,)).fetchall()
    if exact:
        if len(exact) == 1:
            return {"ref": ref, "status": "found", "matches": exact}
        return {"ref": ref, "status": "ambiguous", "matches": exact}
    if not fuzzy:
        return {"ref": ref, "status": "not-found", "matches": []}
    fuzzy = conn.execute(
        "SELECT id, type, label FROM entities"
        " WHERE lower(label) LIKE %s OR lower(aliases::text) LIKE %s"
        " ORDER BY id LIMIT 5",
        (f"%{low}%", f"%{low}%")).fetchall()
    if fuzzy:
        if len(fuzzy) == 1:
            return {"ref": ref, "status": "found", "matches": fuzzy}
        return {"ref": ref, "status": "ambiguous", "matches": fuzzy}
    return {"ref": ref, "status": "not-found", "matches": []}


def unique_match(conn, ref: str):
    """Resolve-first, exact tiers only (alias/label/id/name-attr).

    record() consults this before ensure_entity so a bare name stops
    splitting into a stray entity when one canonical match exists.
    Returns (eid, status, matches); status in found/ambiguous/not-found.
    Ambiguity never auto-merges — the caller logs only and reports."""
    r = resolve(conn, ref, fuzzy=False)
    eid = r["matches"][0][0] if r["status"] == "found" else None
    return eid, r["status"], r["matches"]


STALE_DAYS = 365


def profile(conn, eid: str) -> str:
    """Compact, readable block for one entity (the thing a session injects)."""
    ent = conn.execute(
        "SELECT id, type, label, aliases FROM entities WHERE id = %s",
        (eid,)).fetchone()
    if ent is None:
        return f"(unknown entity {eid})"
    eid_, etype, label, aliases = ent
    cut = today() - dt.timedelta(days=STALE_DAYS)
    lines = [f"{eid_} — \"{label}\" ({etype})",
             f"  aliases: {', '.join(sorted(aliases)) or '—'}"]
    attrs = conn.execute(
        "SELECT key, value, confidence, as_of, scope FROM attributes"
        " WHERE entity_id=%s ORDER BY key", (eid_,)).fetchall()
    has_birth = any(k == "birth" for k, *_ in attrs)
    deceased = any(k == "status" and json.dumps(v).strip('"').lower() == "deceased"
                   for k, v, *_ in attrs)
    for key, value, conf, as_of, scope in attrs:
        stale = "  STALE" if as_of and as_of < cut else ""
        extra = ""
        if key == "age" and has_birth:
            continue  # birth wins; stored age is retired from display
        if key == "birth" and not deceased:
            age = age_from_birth(value if isinstance(value, str)
                                 else str(value))
            if age:
                extra = f"  (age {age})"
        lines.append(f"  {key} = {json.dumps(value)}{extra}  "
                     f"[{conf}, as_of {as_of}, {scope}]{stale}")
    rels = conn.execute(
        "SELECT r.predicate, e.id, e.label, r.confidence FROM relations r"
        " JOIN entities e ON e.id = r.object_id WHERE r.subject_id=%s",
        (eid_,)).fetchall()
    rels += [(f"<- {p}", s, lbl, c) for p, s, lbl, c in conn.execute(
        "SELECT r.predicate, e.id, e.label, r.confidence FROM relations r"
        " JOIN entities e ON e.id = r.subject_id WHERE r.object_id=%s",
        (eid_,)).fetchall()]
    for pred, other, lbl, conf in rels:
        lines.append(f"  {pred} {other} (\"{lbl}\")  [{conf}]")
    return "\n".join(lines)


# --- clarify loop: ambiguity -> ask -> write-back ----------------------------
SENTENCE_RE = re.compile(
    r"\b(is|has|are)\b|\b(" + "|".join(re.escape(v) for v in VERB_MAP) + r")\b",
    re.I)


def clarify(conn, ref: str, answer=None) -> dict:
    """Ambiguous/not-found reference -> ask -> persist the answer as memory."""
    r = resolve(conn, ref)
    if r["status"] == "found":
        return {"status": "found", "entity_id": r["matches"][0][0],
                "block": profile(conn, r["matches"][0][0])}

    if r["status"] == "ambiguous":
        print(f"ambiguous reference {ref!r}:")
        for i, (eid, etype, lbl) in enumerate(r["matches"], 1):
            print(f"  {i}. {eid}  — \"{lbl}\" ({etype})")
        ans = answer or _ask("which one? [number/id, blank cancels]")
        if not ans:
            return {"status": "cancelled"}
        eid = (r["matches"][int(ans) - 1][0] if ans.isdigit() else ans)
    else:  # not-found
        ans = answer or _ask(f"who/what is {ref!r}? "
                             "answer with a sentence or a name [blank cancels]")
        if not ans:
            return {"status": "cancelled"}
        if SENTENCE_RE.search(ans):
            res = record(conn, ans)          # the answer applies itself
            r2 = resolve(conn, ref)
            if r2["status"] != "found":
                return {"status": "unresolved", "record": res,
                        "note": "answer recorded; reference still unresolved"}
            eid = r2["matches"][0][0]
        else:                                 # plain name -> name + alias
            eid = ensure_entity(conn, ref)
            upsert_attribute(conn, eid, "name", ans.title(),
                             confidence="operator")
            add_alias(conn, eid, ans)

    # write-back: the clarification itself becomes memory (never asked again)
    sent_id = log_sentence(conn, f"{ref} resolves-to {eid}",
                           subject_ref=ref, predicate="resolves-to",
                           object_ref=eid, confidence="operator",
                           scope="global")
    add_alias(conn, eid, ref)
    return {"status": "clarified", "entity_id": eid, "sentence_id": sent_id,
            "block": profile(conn, eid)}


def _ask(prompt: str) -> str:
    try:
        return input(prompt + ": ").strip()
    except EOFError:
        return ""


# --- heat ranking -------------------------------------------------------------
# Visibility ranking for the session-start roster. Heat is a read-time
# heuristic (mentions + resolve hits, recency-decayed); it never touches
# confidence tier — a hot inferred entity may surface, a cold operator-tier
# entity is still always resolvable on demand.
HITS_PATH = os.path.join(SPHINX_HOME, "resolve_hits.json")


def note_resolve_hit(eid: str) -> bool:
    """Count one operator/agent-facing resolve() hit (a visibility signal).

    Call ONLY at user-facing boundaries (MCP resolve/profile/clarify tools,
    CLI resolve/clarify) — never from internal resolve-first calls inside
    record()/topic_set(): write-path mechanics are not interest signals.
    Best-effort: a counter failure must never break resolution."""
    try:
        data = {}
        if os.path.exists(HITS_PATH):
            with open(HITS_PATH, encoding="utf-8") as fh:
                data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
        data[eid] = int(data.get(eid, 0)) + 1
        tmp = HITS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, HITS_PATH)
        return True
    except Exception:
        return False


def heat_scores(conn) -> dict:
    """Per-entity visibility score: (mentions + resolve_hits) * recency.

    mentions = COUNT(DISTINCT source_sentence_id) over attributes(entity_id)
               and relations(subject_id | object_id) — live from the graph.
    hits     = file-backed resolve() counter (see note_resolve_hit).
    recency  = 1.0 within 7 days of last graph activity, 0.5 within 30,
               0.25 beyond; last activity = GREATEST(entities.updated_at,
               MAX(attributes.last_verified),
               MAX(relations' source-sentence created_at)).
    Entities with zero signal are omitted (cold -> resolve-only)."""
    mentions = {eid: int(n) for eid, n in conn.execute("""
        SELECT eid, COUNT(DISTINCT src) FROM (
            SELECT a.entity_id AS eid, a.source_sentence_id AS src
              FROM attributes a WHERE a.source_sentence_id IS NOT NULL
            UNION ALL
            SELECT r.subject_id, r.source_sentence_id FROM relations r
              WHERE r.source_sentence_id IS NOT NULL
            UNION ALL
            SELECT r.object_id, r.source_sentence_id FROM relations r
              WHERE r.source_sentence_id IS NOT NULL) m GROUP BY eid""")}
    recent = {eid: last for eid, last in conn.execute("""
        SELECT e.id, GREATEST(e.updated_at,
                   COALESCE((SELECT MAX(a.last_verified) FROM attributes a
                             WHERE a.entity_id = e.id), e.updated_at),
                   COALESCE((SELECT MAX(s.created_at) FROM relations r
                             JOIN sentences s ON s.id = r.source_sentence_id
                             WHERE r.subject_id = e.id OR r.object_id = e.id),
                            e.updated_at))
          FROM entities e""")}
    try:
        with open(HITS_PATH, encoding="utf-8") as fh:
            hits = json.load(fh)
        if not isinstance(hits, dict):
            hits = {}
    except Exception:
        hits = {}
    now = dt.datetime.now(dt.timezone.utc)
    scores = {}
    for eid, last in recent.items():
        base = mentions.get(eid, 0) + int(hits.get(eid, 0))
        if not base:
            continue
        days = max(0.0, (now - last).total_seconds() / 86400.0)
        decay = 1.0 if days <= 7 else (0.5 if days <= 30 else 0.25)
        scores[eid] = base * decay
    return scores


# --- topics / boot packs ------------------------------------------------------
def topic_set(conn, topic_id, label, entity_ids) -> str:
    """Create/replace a topic cluster."""
    clean = []
    for ref in entity_ids:
        r = resolve(conn, ref)
        if r["status"] == "found":
            clean.append(r["matches"][0][0])
        else:
            clean.append(ensure_entity(conn, ref))
    conn.execute(
        "INSERT INTO topics (id, label, entity_ids) VALUES (%s,%s,%s::jsonb)"
        " ON CONFLICT (id) DO UPDATE SET label=EXCLUDED.label,"
        " entity_ids=EXCLUDED.entity_ids",
        (topic_id, label, json.dumps(clean)))
    return topic_id


def boot_pack(conn, topic: str) -> str:
    """Assemble a topic's entity cluster into one compact readable block."""
    row = conn.execute(
        "SELECT id, label, description, entity_ids FROM topics"
        " WHERE id = %s OR lower(label) = %s", (topic, topic.lower())).fetchone()
    if row is None:
        return f"(no topic {topic!r})"
    tid, label, desc, eids = row
    head = [f"### boot pack: {label} [{tid}]"]
    if desc:
        head.append(desc)
    for eid in eids:
        head.append("")
        head.append(profile(conn, eid))
    return "\n".join(head)


# --- batch -------------------------------------------------------------------
def record_batch(conn, path: str, confidence=None, session_id=None) -> list:
    """One sentence per line; '#' starts a comment."""
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            text = line.split("#", 1)[0].strip()
            if not text:
                continue
            out.append(record(conn, text, confidence=confidence,
                              session_id=session_id))
    return out


# --- CLI ---------------------------------------------------------------------
def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        prog="sphinx",
        description="sphinx-memory — cross-session entity memory")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("record", help="record one structured sentence")
    r.add_argument("sentence")
    r.add_argument("--confidence", choices=("operator", "session", "inferred"))
    r.add_argument("--scope", choices=("global", "session"))
    r.add_argument("--session-id")
    r.add_argument("--as-of", dest="as_of")

    rb = sub.add_parser("record-batch",
                        help="one sentence per line; '#' starts a comment")
    rb.add_argument("file")

    rs = sub.add_parser("resolve", help="resolve a reference -> profile")
    rs.add_argument("ref")

    cl = sub.add_parser("clarify",
                        help="ambiguous/not-found -> ask -> write-back")
    cl.add_argument("ref")
    cl.add_argument("--answer", help="non-interactive answer")

    bp = sub.add_parser("boot-pack", help="assemble a topic's entity block")
    bp.add_argument("topic")

    tp = sub.add_parser("topic", help="create/replace a topic cluster")
    tp.add_argument("id")
    tp.add_argument("label")
    tp.add_argument("entities", nargs="+")

    a = ap.parse_args(argv)
    when = None
    if getattr(a, "as_of", None):
        when = dt.date.fromisoformat(a.as_of)

    with connect() as conn:
        if a.cmd == "record":
            res = record(conn, a.sentence, confidence=a.confidence,
                         scope=a.scope, session_id=a.session_id, as_of=when)
            applied = "; ".join(res["applied"]) or "logged only"
            print(f"sentence #{res['sentence_id']}: {applied}")
        elif a.cmd == "record-batch":
            for res in record_batch(conn, a.file):
                applied = "; ".join(res["applied"]) or "logged only"
                print(f"sentence #{res['sentence_id']}: {applied}")
        elif a.cmd == "resolve":
            res = resolve(conn, a.ref)
            ids = ", ".join(m[0] for m in res["matches"]) or "—"
            print(f"{a.ref!r}: {res['status']} -> {ids}")
            if res["status"] == "found":
                note_resolve_hit(res["matches"][0][0])  # heat signal
                print(profile(conn, res["matches"][0][0]))
        elif a.cmd == "clarify":
            res = clarify(conn, a.ref, answer=a.answer)
            if res.get("entity_id"):
                note_resolve_hit(res["entity_id"])  # heat signal
            extra = f" -> {res['entity_id']}" if res.get("entity_id") else ""
            print(f"[{res['status']}]{extra}")
            if res.get("block"):
                print(res["block"])
        elif a.cmd == "boot-pack":
            print(boot_pack(conn, a.topic))
        elif a.cmd == "topic":
            tid = topic_set(conn, a.id, a.label, a.entities)
            print(f"topic {tid} set ({len(a.entities)} entities)")
    return 0


if __name__ == "__main__":
    sys.exit(main())