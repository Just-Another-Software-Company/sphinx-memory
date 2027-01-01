#!/usr/bin/env python3
"""JAAM capture gate — rule-gate conversational text into
structured-English candidate sentences (session tier), buffered per
session and flushed at turn end. Called by the sphinx-memory OpenCode
plugin. No LLM calls on the gate/record/flush path. The optional
rotation/sweep pass uses a local Ollama server when one is reachable
(configure SPHINX_OLLAMA_URL / SPHINX_OLLAMA_MODEL); without Ollama
everything else keeps working and raw logs are kept for a later pass.

Actions:
  --gate TEXT --session ID    extract candidates from TEXT, buffer them
  --flush [--session ID]      drain buffer(s) into the graph (session tier),
                              then rotate the raw log past the sweep bound
                              (sweeping the slab immediately) and retry one
                              leftover slab
  --catchup                   startup pass: sweep stale raw logs + leftover
                              slabs from sessions closed without deletion
  --record TEXT --session ID  record TEXT immediately at operator tier
  --boot-pack [--full]        compact roster (default) or full packs, stdout
"""
import sys
import os
import re
import json
import argparse
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sphinx  # noqa: E402

SPHINX_HOME = sphinx.SPHINX_HOME
BUFFER_DIR = os.path.join(SPHINX_HOME, "buffer")

# colloquial -> sphinx kinship vocabulary (sphinx KINSHIP speaks child/spouse/
# mother/father/grandmother/grandfather; half/step + in-law forms included)
KIN_NORMALIZE = {
    "kid": "child", "mom": "mother", "dad": "father",
    "grandma": "grandmother", "grandpa": "grandfather",
    "partner": "spouse", "hubby": "husband", "wifey": "wife",
}
KIN_WORDS = ("wife|husband|spouse|partner|hubby|wifey|daughter|son|child|kid|"
             "mother|father|mom|dad|sister|brother|half sister|half brother|"
             "sister-in-law|brother-in-law|mother-in-law|father-in-law|"
             "grandmother|grandfather|grandma|grandpa|nephew|niece|cousin|"
             "aunt|uncle|dog|cat|fish|pet")
KIN = "(" + KIN_WORDS + ")"
KIN_NAME_RE = re.compile(r"\b(?:my|our) " + KIN + r"\s+([A-Z][a-z-]+)\b")
KIN_AGE_RE = re.compile(
    r"\b(?:my|our) " + KIN + r"\s+([A-Z][a-z-]+)\s+is\s+"
    r"(\d{1,3})(\s+years?\s+old)?\b", re.IGNORECASE)
KIN_LIKE_RE = re.compile(
    r"\b(?:my|our) " + KIN + r"\s+([A-Z][a-z-]+)\s+"
    r"(?:likes|loves|enjoys)\s+([A-Za-z][\w'&-]*(?:\s+[a-z][\w'&-]*){0,3})",
    re.IGNORECASE)
SELF_LIKE_RE = re.compile(
    r"\bI\s+(?:like|love|enjoy)\s+([A-Za-z][\w'&-]*(?:\s+[a-z][\w'&-]*){0,3})",
    re.IGNORECASE)
SELF_WORK_RE = re.compile(
    r"\bI\s+(?:work|runs?)\s+at\s+([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,3})",
    re.IGNORECASE)
NAME_WORK_RE = re.compile(
    r"\b([A-Z][a-z-]+)\s+(?:works?|runs?)\s+at\s+"
    r"([A-Z][\w&.'-]*(?:\s+[A-Z][\w&.'-]*){0,3})")
SELF_AGE_RE = re.compile(
    r"\bI\s+am\s+(\d{1,3})(\s+years?\s+old)?\b", re.IGNORECASE)


def _norm_kin(k):
    return KIN_NORMALIZE.get(k.lower(), k.lower())


def extract(text):
    """Return a list of structured candidate sentences from raw text."""
    out = []
    seen = set()

    def add(s):
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)

    for m in KIN_AGE_RE.finditer(text):
        add(f"my {_norm_kin(m.group(1))} {m.group(2)} is {m.group(3)}")
    for m in KIN_LIKE_RE.finditer(text):
        obj = m.group(3).strip(" .,")
        if obj:
            add(f"my {_norm_kin(m.group(1))} {m.group(2)} likes concept {obj}")
    for m in SELF_LIKE_RE.finditer(text):
        obj = m.group(1).strip(" .,")
        if obj:
            add(f"the operator likes concept {obj}")
    for m in SELF_WORK_RE.finditer(text):
        add(f"the operator works at {m.group(1).strip(' .,')}")
    for m in SELF_AGE_RE.finditer(text):
        add(f"the operator has age {m.group(1)}")
    for m in NAME_WORK_RE.finditer(text):
        add(f"{m.group(1)} works at {m.group(2).strip(' .,')}")
    return out


# ---------- buffer ----------

def _buf_path(session):
    os.makedirs(BUFFER_DIR, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", session or "default")[:80]
    return os.path.join(BUFFER_DIR, safe + ".jsonl")


def _buf_read(path):
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return rows


def _buf_write(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def buf_add(session, sentences):
    path = _buf_path(session)
    rows = _buf_read(path)
    have = {r["text"].lower() for r in rows}
    n = 0
    for s in sentences:
        if s.lower() not in have:
            rows.append({"text": s, "ts": dt.datetime.now(dt.timezone.utc)
                         .isoformat(), "session": session})
            n += 1
    _buf_write(path, rows)
    return n


def buf_flush(session):
    """Record buffered candidates at session tier. Returns summary dict."""
    paths = []
    if session:
        paths.append(_buf_path(session))
    elif os.path.isdir(BUFFER_DIR):
        paths = [os.path.join(BUFFER_DIR, f) for f in sorted(os.listdir(BUFFER_DIR))
                 if f.endswith(".jsonl")]
    summary = {"files": 0, "recorded": 0, "failed": 0}
    for path in paths:
        rows = _buf_read(path)
        if not rows:
            if os.path.exists(path):
                os.remove(path)
            continue
        keep = []
        with sphinx.connect() as conn:
            for r in rows:
                try:
                    res = sphinx.record(conn, r["text"], confidence="session",
                                        scope="global", session_id=r.get("session"))
                    if res.get("ok", True):
                        summary["recorded"] += 1
                    else:
                        summary["failed"] += 1
                        keep.append(r)
                except Exception:  # noqa: BLE001 — keep unrecorded lines buffered
                    summary["failed"] += 1
                    keep.append(r)
        if keep:
            _buf_write(path, keep)
        else:
            if os.path.exists(path):
                os.remove(path)
        summary["files"] += 1
    return summary


# ---------- actions ----------

RAW_DIR = os.path.join(SPHINX_HOME, "raw")
# Ollama is OPTIONAL: rotation/sweep degrade gracefully when no local
# server is reachable (SPHINX_OLLAMA_URL accepts the base URL or the full
# /api/generate endpoint; an empty/unset value falls back to the default).
_OLLAMA_BASE = (os.environ.get("SPHINX_OLLAMA_URL")
                or "http://127.0.0.1:11434").rstrip("/")
OLLAMA_URL = (_OLLAMA_BASE + "/api/generate"
              if not _OLLAMA_BASE.endswith("/api/generate") else _OLLAMA_BASE)
OLLAMA_MODEL = os.environ.get("SPHINX_OLLAMA_MODEL") or "glm-4.7-flash"
SWEEP_MAX_CHARS = 18000   # raw-log rotation threshold (marathon safety)
SWEEP_CHUNK = 6000
CATCHUP_MIN_AGE_S = 900   # catch-up skips files touched in the last 15 min
CATCHUP_MAX_FILES = 6     # bound per catch-up pass (rest wait for next start)


def raw_append(session, text):
    os.makedirs(RAW_DIR, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", session or "default")[:80]
    with open(os.path.join(RAW_DIR, safe + ".log"), "a", encoding="utf-8") as fh:
        fh.write(text.replace("\n", " ")[:2000] + "\n")


def act_gate(args):
    n = buf_add(args.session, extract(args.gate))
    if args.raw:
        raw_append(args.session, args.gate)
    print(json.dumps({"buffered": n}))


ASST_KEEP_NEW_FRAC = 0.40  # keep sentence if >=40% of content words unseen
ASST_MAX_CHARS = 24000     # input cap per --assistant call (pre-filter)

_ASST_STOP = frozenset((
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "am", "do", "does", "did", "have", "has", "had", "i", "my", "me",
    "mine", "we", "our", "you", "your", "he", "his", "she", "her", "it",
    "its", "they", "their", "this", "that", "these", "those", "there",
    "here", "as", "at", "by", "for", "from", "in", "into", "of", "on",
    "to", "with", "and", "or", "but", "if", "then", "than", "so", "not",
    "no", "yes", "very", "just", "too", "also", "about", "over", "under",
    "out", "up", "down", "off", "own", "same", "can", "will", "would",
    "should", "could", "may", "might", "must", "shall", "now", "what",
    "which", "who", "when", "where", "why", "how", "all", "any", "each",
    "more", "most", "some", "other", "we're", "i'm", "it's", "don't",
    "doesn't", "didn't", "you're", "that's", "there's", "let's", "we'll",
    "i've", "you've", "won't", "can't", "isn't", "aren't", "wasn't",
    "weren't", "wouldn't", "shouldn't", "couldn't", "haven't", "hasn't",
))


def _asst_content_words(text):
    words = re.findall(r"[a-z][a-z0-9_'.-]*|\d{2,4}", text.lower())
    out = []
    for w in words:
        w = w.strip(".'_-,")
        if len(w) > 1 and w not in _ASST_STOP:
            out.append(w)
    return out


def act_assistant(args):
    """Append NEW-details-only assistant text to the session raw log.

    Layer-1 echo filter: a sentence is kept only if a sufficient share of
    its content words is unseen in this session's raw log (the operator's
    prompts plus earlier kept assistant lines), so parroted echoes of the
    user's own statements are dropped while genuinely new facts survive.
    Kept lines are prefixed 'asst: ' so sweeps can attribute them.
    """
    sid = args.session or "default"
    os.makedirs(RAW_DIR, exist_ok=True)
    path = os.path.join(RAW_DIR, _safe_name(sid) + ".log")
    vocab = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("asst: "):
                    line = line[len("asst: "):]
                vocab.update(_asst_content_words(line))
    raw = re.sub(r"```[\s\S]*?(```|$)", " ",
                 args.assistant or "")[:ASST_MAX_CHARS]
    kept, dropped = [], 0
    for line in raw.splitlines():
        line = re.sub(r"^\s*(?:[-*•>#]+|\d+[.)])\s*", "", line).strip()
        if not line or line.startswith("|"):
            continue
        for sent in re.split(r"(?<=[.!?])\s+", line):
            sent = sent.strip()
            if len(sent) < 12:
                dropped += 1
                continue
            cw = _asst_content_words(sent)
            if len(cw) < 3:
                dropped += 1
                continue
            unseen = sum(1 for w in cw if w not in vocab)
            if unseen / len(cw) < ASST_KEEP_NEW_FRAC:
                dropped += 1
                continue
            kept.append(sent)
            vocab.update(cw)
    if kept:
        with open(path, "a", encoding="utf-8") as fh:
            for sent in kept:
                fh.write("asst: " + sent.replace("\n", " ")[:2000] + "\n")
    print(json.dumps({"received": len(args.assistant or ""),
                      "kept": len(kept), "dropped": dropped}))


def _rotate_and_sweep(session_id):
    """Marathon-session safety: when the session's raw log has grown past
    the sweep bound, rotate it to a slab file (atomic rename — new prompts
    immediately start a fresh log) and sweep the slab now. Skipped silently
    when no Ollama server is reachable (the log simply stays for a later
    pass — nothing is lost)."""
    if not os.path.isdir(RAW_DIR):
        return None
    if not _ollama_reachable():
        return None
    safe = _safe_name(session_id)
    path = os.path.join(RAW_DIR, safe + ".log")
    if not os.path.exists(path) or os.path.getsize(path) < SWEEP_MAX_CHARS:
        return None
    slab = os.path.join(RAW_DIR, safe + ".slab-"
                        + str(int(dt.datetime.now(dt.timezone.utc)
                                  .timestamp() * 1000)) + ".log")
    os.rename(path, slab)
    return _sweep_file(slab, session_id)


def _retry_oldest_slab(session_id):
    """Retry at most one leftover (previously failed) slab per flush so
    turn-end latency stays bounded. Skipped when Ollama is unreachable."""
    if not os.path.isdir(RAW_DIR):
        return None
    if not _ollama_reachable():
        return None
    safe = _safe_name(session_id)
    slabs = sorted(f for f in os.listdir(RAW_DIR)
                   if f.startswith(safe + ".slab-") and f.endswith(".log"))
    if not slabs:
        return None
    return _sweep_file(os.path.join(RAW_DIR, slabs[0]), session_id)


def act_flush(args):
    out = buf_flush(args.session)
    if args.session:
        rot = _rotate_and_sweep(args.session)
        out["rotate_sweep"] = rot if rot is not None else "none"
        if rot is None:
            out["slab_retry"] = _retry_oldest_slab(args.session) or "none"
    print(json.dumps(out))


def act_record(args):
    text = re.sub(r"^\s*remember:?\s+", "", args.record, flags=re.IGNORECASE)
    with sphinx.connect() as conn:
        res = sphinx.record(conn, text, confidence="operator",
                            scope="global", session_id=args.session)
    print(json.dumps({"ok": bool(res.get("ok", True)),
                      "note": res.get("note", "")}))


ROSTER_BUDGET = 1200   # chars for the injected known-entities block


def _roster_topics(conn):
    """Legacy topic-grouped roster — fallback when the graph has no heat
    signal yet (fresh database)."""
    lines = ["[sphinx] known entities:"]
    for tid in ("family", "work"):
        row = conn.execute(
            "SELECT label, entity_ids FROM topics WHERE id = %s"
            " OR lower(label) = %s", (tid, tid)).fetchone()
        if row is None:
            continue
        label, eids = row
        lines.append(f"  {label}:")
        ents = conn.execute(
            "SELECT e.id, e.label,"
            " MAX(CASE WHEN a.key = 'birth' THEN a.value::text END) AS birth,"
            " MAX(CASE WHEN a.key = 'died' THEN a.value::text END) AS died"
            " FROM entities e"
            " LEFT JOIN attributes a ON a.entity_id = e.id"
            "  AND a.key IN ('birth', 'died')"
            " WHERE e.id = ANY(%s) GROUP BY e.id, e.label ORDER BY e.id",
            (list(eids),)).fetchall()
        for eid, elabel, birth, died in ents:
            bit = ""
            if birth:
                bit += f" b.{birth}"
            if died:
                bit += f" †{died}"
            lines.append(f"    {elabel} [{eid}]{bit}")
    return "\n".join(lines)


def _roster(conn):
    """Heat-ranked roster: person:user pinned first, then
    entities by (mentions + resolve hits) * recency, rendered until the
    block reaches ROSTER_BUDGET chars. Heat governs visibility only — it
    never changes confidence tier, and cold entities fall back to
    resolve-only lookup (sphinx-mcp resolve/profile reach everything)."""
    scores = sphinx.heat_scores(conn)
    if not scores:
        return _roster_topics(conn)
    user = sphinx.USER_EID if conn.execute(
        "SELECT 1 FROM entities WHERE id = %s",
        (sphinx.USER_EID,)).fetchone() else None
    order = ([user] if user else []) + [
        eid for eid in sorted(scores, key=scores.get, reverse=True)
        if eid != user]
    info = conn.execute(
        "SELECT e.id, e.label,"
        " MAX(CASE WHEN a.key = 'birth' THEN a.value::text END) AS birth,"
        " MAX(CASE WHEN a.key = 'died' THEN a.value::text END) AS died"
        " FROM entities e"
        " LEFT JOIN attributes a ON a.entity_id = e.id"
        "  AND a.key IN ('birth', 'died')"
        " WHERE e.id = ANY(%s) GROUP BY e.id, e.label",
        (order,)).fetchall()
    byid = {row[0]: row for row in info}
    header = "[sphinx] known entities:"
    lines = [header]
    used = len(header)
    for eid in order:
        row = byid.get(eid)
        if row is None:
            continue
        _, elabel, birth, died = row
        bit = ""
        if birth:
            bit += f" b.{birth}"
        if died:
            bit += f" †{died}"
        line = f"    {elabel} [{eid}]{bit}"
        if used + 1 + len(line) > ROSTER_BUDGET:
            break
        lines.append(line)
        used += 1 + len(line)
    return "\n".join(lines)


def act_boot_pack(args):
    with sphinx.connect() as conn:
        if args.full:
            parts = [sphinx.boot_pack(conn, t) for t in ("family", "work")]
            print("\n\n".join(parts))
        else:
            print(_roster(conn))


SWEEP_PROMPT = """You extract facts the user stated about themselves and people they know, from chat text, as structured-English sentences. Output ONLY sentences, one per line, in EXACTLY these forms:
<name> has <key> <value>
<name> is <value>
<name> is <number>
<name> works at <org>
<name> lives in <place>
<name> likes concept <thing>
<name> owns <thing>
<name> manages <who>
<name> reports to <who>
<name> is my wife|husband|spouse|daughter|son|child|mother|father|sister|brother|grandmother|grandfather
<name> is short for <full name>
Rules: "I/my/me" means the operator (write it as "the operator"). Only facts STATED in the text — never guess. Kin subjects may be written as "my child <name> is <number>". Lines prefixed "asst:" are the assistant's words — only extract facts the user stated themselves or clearly confirmed there; skip restatements of the user's text and transient technical chatter. If nothing found output the single word NONE.
Example input: my daughter Alice had drawing class today, she's 14 and loves it
Example output:
my child Alice is 14
my child Alice likes concept drawing"""


def _ollama(prompt):
    import urllib.request
    req = urllib.request.Request(OLLAMA_URL, method="POST",
        data=json.dumps({"model": OLLAMA_MODEL, "prompt": prompt,
                         "stream": False,
                         "options": {"temperature": 0,
                                     "num_predict": 200,
                                      # think:false — hybrid thinking models (e.g.
                                      # glm-4.7-flash) burn the num_predict budget
                                      # on thinking tokens without it.
                                      "think": False}}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=110) as resp:
        return json.loads(resp.read().decode("utf-8")).get("response", "")


def _ollama_reachable(timeout=3):
    """Quick probe: is a local Ollama server answering? Ollama is optional —
    callers skip rotation/sweep silently when it is not."""
    import urllib.request
    try:
        with urllib.request.urlopen(_OLLAMA_BASE, timeout=timeout):
            return True
    except Exception:
        return False


_VALID_RE = re.compile(
    r"^(the operator|my [\w-]+ [a-z][\w-]*|[A-Za-z][\w-]*)"
    r"( has [\w-]+ .+| is [\w .'-]+| (works? (at|for)|lives? in|likes|owns|"
    r"manages|reports to|depends on|member of|built with) .+)$", re.IGNORECASE)


def _safe_name(session):
    return re.sub(r"[^A-Za-z0-9._-]", "_", session or "default")[:80]


def _sweep_file(path, session_id):
    """LLM-sweep one raw-log file into the graph at inferred tier.
    Removes the file only on full success (otherwise it stays for retry).
    Rotation keeps files bounded near SWEEP_MAX_CHARS. Returns a summary."""
    raw = open(path, encoding="utf-8").read()
    chunks = [raw[i:i + SWEEP_CHUNK] for i in range(0, len(raw), SWEEP_CHUNK)]
    sent, ok, chunk_fail = 0, 0, 0
    import tempfile
    with sphinx.connect() as conn, tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8") as tf:
        for chunk in chunks:
            try:
                out = _ollama(SWEEP_PROMPT + "\n\nInput: " + chunk.strip()
                              + "\nOutput:")
            except Exception as exc:  # noqa: BLE001 — sweep is best effort
                tf.write(f"# sweep chunk failed: {exc}\n")
                chunk_fail += 1
                continue
            for line in out.splitlines():
                line = line.strip().lstrip("-*0123456789. ")
                if not line or line.upper() == "NONE" or not _VALID_RE.match(line):
                    continue
                lm = re.match(r"^(.*?\blikes\s+)(?!concept\b)(.+)$", line,
                              re.IGNORECASE)
                if lm:  # bare likes-object would classify as person
                    line = lm.group(1) + "concept " + lm.group(2)
                tf.write(line + "\n")
                sent += 1
        tf.flush()
        if sent:
            res = sphinx.record_batch(conn, tf.name, confidence="inferred",
                                      session_id=session_id)
            ok = len(res)
        os.unlink(tf.name)
    if chunk_fail == 0 and ok == sent:  # full success -> file consumed
        os.remove(path)
    return {"swept": sent, "recorded": ok, "chunk_fail": chunk_fail}


def act_sweep(args):
    """Session-end sweep: the live raw log plus any leftover slabs.
    No-ops (files kept for a later pass) when Ollama is unreachable."""
    if not os.path.isdir(RAW_DIR):
        print(json.dumps({"swept": 0, "reason": "no raw dir"}))
        return
    if not _ollama_reachable():
        print(json.dumps({"swept": 0, "reason": "ollama unavailable"}))
        return
    safe = _safe_name(args.session)
    if args.session:
        names = [safe + ".log"] + sorted(
            f for f in os.listdir(RAW_DIR)
            if f.startswith(safe + ".slab-") and f.endswith(".log"))
    else:
        names = sorted(f for f in os.listdir(RAW_DIR)
                       if f.endswith(".log") and ".slab-" not in f)
        names += sorted(f for f in os.listdir(RAW_DIR)
                        if f.endswith(".log") and ".slab-" in f)
    total = {"swept": 0, "recorded": 0, "chunk_fail": 0, "files": 0}
    for name in names:
        path = os.path.join(RAW_DIR, name)
        if not os.path.exists(path):
            continue
        r = _sweep_file(path, args.session)
        for k in ("swept", "recorded", "chunk_fail"):
            total[k] += r[k]
        total["files"] += 1
    if not total["files"]:
        total["reason"] = "no raw log"
    print(json.dumps(total))


IMPORT_PROMPT = """You extract DURABLE facts about the operator, their family, people, organizations, companies, hosts/servers, and software projects from infrastructure notes and session diaries. Output ONLY sentences, one per line, in EXACTLY these forms:
the operator has <key> <value>
the operator is <value>
<name> has <key> <value>
<name> is <value>
<name> is <number>
<name> works at <org>
<name> lives in <place>
<name> likes concept <thing>
<name> owns <thing>
<name> manages <who-or-what>
<name> reports to <who>
<name> depends on <thing>
<name> member of <group>
<name> built with <tech>
<name> is my wife|husband|spouse|daughter|son|child|mother|father|sister|brother|grandmother|grandfather
Rules: only DURABLE facts (stable relationships, ownership, roles, preferences, topology). EXCLUDE ephemeral state: record numbers, fix dates, in-flight tasks, session outcomes, version numbers, IPs, ports, credentials, one-off incidents. Prefer "the operator" as subject for the user's own facts. If nothing durable found output the single word NONE.
Example input: "The billing app depends on the auth service; Alice manages the whole platform"
Example output:
billing depends on auth
Alice manages platform"""


def act_catchup(args):
    """Startup catch-up: sweep stale raw logs and leftover slabs from
    sessions that were closed without being deleted. Files touched within
    CATCHUP_MIN_AGE_S (possibly an active session) are skipped. No-ops
    when Ollama is unreachable (stale files stay pending)."""
    if not os.path.isdir(RAW_DIR):
        print(json.dumps({"swept": 0, "reason": "no raw dir"}))
        return
    if not _ollama_reachable():
        print(json.dumps({"swept": 0, "reason": "ollama unavailable"}))
        return
    now = dt.datetime.now(dt.timezone.utc).timestamp()
    stale, fresh = [], 0
    for f in sorted(os.listdir(RAW_DIR)):
        if not f.endswith(".log"):
            continue
        if now - os.path.getmtime(os.path.join(RAW_DIR, f)) < CATCHUP_MIN_AGE_S:
            fresh += 1
            continue
        stale.append(f)
    total = {"swept": 0, "recorded": 0, "chunk_fail": 0, "files": 0,
             "skipped_fresh": fresh}
    for name in stale[:CATCHUP_MAX_FILES]:
        stem = re.sub(r"\.slab-\d+$", "", name[:-4])
        r = _sweep_file(os.path.join(RAW_DIR, name), stem)
        for k in ("swept", "recorded", "chunk_fail"):
            total[k] += r[k]
        total["files"] += 1
    if not total["files"] and not fresh:
        total["reason"] = "nothing pending"
    print(json.dumps(total))


def act_import_transform(args):
    src = open(args.import_transform, encoding="utf-8").read()
    out_path = args.out or os.path.join(
        os.path.dirname(os.path.abspath(args.import_transform)),
        "candidates-" + dt.date.today().isoformat() + ".txt")
    blocks, cur_prov, cur = [], "# [unknown]", []
    for line in src.splitlines():
        if line.startswith("# ["):
            if cur:
                blocks.append((cur_prov, "\n".join(cur)))
            cur_prov, cur = line.strip(), []
        elif line.strip() and not line.startswith("#"):
            cur.append(line)
    if cur:
        blocks.append((cur_prov, "\n".join(cur)))
    results = {}
    for prov, text in blocks:
        for i in range(0, len(text), SWEEP_CHUNK):
            chunk = text[i:i + SWEEP_CHUNK]
            try:
                out = _ollama(IMPORT_PROMPT + "\n\nInput: " + chunk.strip()
                              + "\nOutput:")
            except Exception as exc:  # noqa: BLE001
                results.setdefault(prov, []).append(f"# chunk failed: {exc}")
                continue
            for line in out.splitlines():
                line = line.strip().lstrip("-*0123456789. ")
                if not line or line.upper() == "NONE" or not _VALID_RE.match(line):
                    continue
                lm = re.match(r"^(.*?\blikes\s+)(?!concept\b)(.+)$", line,
                              re.IGNORECASE)
                if lm:
                    line = lm.group(1) + "concept " + lm.group(2)
                if line.lower() not in {s.lower() for v in results.values()
                                        for s in v if not s.startswith("#")}:
                    results.setdefault(prov, []).append(line)
    n = 0
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("# sphinx import candidates — REVIEW BEFORE IMPORT\n")
        fh.write("# generated by gate.py --import-transform from "
                 + os.path.basename(args.import_transform) + "\n")
        fh.write("# lines are structured-English sentences; import via "
                 "record_batch at inferred tier\n")
        fh.write("# edit/delete freely — nothing is recorded until you approve\n\n")
        for prov in sorted(results):
            fh.write(prov + "\n")
            for s in results[prov]:
                fh.write(s + "\n")
                if not s.startswith("#"):
                    n += 1
            fh.write("\n")
    print(json.dumps({"candidates": n, "out": out_path}))


def main():
    ap = argparse.ArgumentParser(description="sphinx capture gate")
    ap.add_argument("--gate", metavar="TEXT", help="extract + buffer candidates")
    ap.add_argument("--raw", action="store_true",
                    help="with --gate: also append raw text to the session log")
    ap.add_argument("--assistant", metavar="TEXT",
                    help="append filtered assistant text (asst: lines) to "
                         "the session log")
    ap.add_argument("--sweep", action="store_true",
                    help="LLM-sweep the session raw log at inferred tier")
    ap.add_argument("--catchup", action="store_true",
                    help="startup pass: sweep stale raw logs + leftover slabs")
    ap.add_argument("--import-transform", metavar="FILE",
                    help="transform a staged scrape file into a candidates "
                         "file (NO graph writes)")
    ap.add_argument("--out", metavar="FILE", help="output path for import")
    ap.add_argument("--flush", action="store_true", help="drain buffer(s)")
    ap.add_argument("--record", metavar="TEXT", help="record at operator tier")
    ap.add_argument("--boot-pack", action="store_true", help="print roster/packs")
    ap.add_argument("--full", action="store_true", help="full packs, not roster")
    ap.add_argument("--session", default=None, metavar="ID")
    args = ap.parse_args()
    if args.gate is not None:
        act_gate(args)
    elif args.assistant is not None:
        act_assistant(args)
    elif args.import_transform is not None:
        act_import_transform(args)
    elif args.sweep:
        act_sweep(args)
    elif args.catchup:
        act_catchup(args)
    elif args.flush:
        act_flush(args)
    elif args.record is not None:
        act_record(args)
    elif args.boot_pack:
        act_boot_pack(args)
    else:
        act_boot_pack(args)


if __name__ == "__main__":
    main()