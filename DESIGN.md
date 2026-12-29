# sphinx-memory — Design

This document describes how sphinx-memory works. It is written for people
reading the code for the first time; the operational how-to lives in
[INSTALL.md](INSTALL.md).

## 1. Purpose

AI coding sessions are stateless: every new session starts knowing nothing
about the people, places, projects and preferences it worked with before.
Re-explaining context is slow and error-prone, and dumping old transcripts
into context is faster to implement but expensive and noisy.

sphinx-memory is a middle path: a small, explicit **entity memory**. Facts
are stated once, in structured English, stored in a typed graph, and read
back compactly. The design goals:

1. **Sentences are the audit trail; the graph is the read model.** Sessions
   read entities/attributes/relations, never raw history — unless a
   reference is ambiguous or stale.
2. **Never guess.** An ambiguous or unknown reference is surfaced and
   clarified, not auto-merged. The clarification itself becomes memory.
3. **Trust is explicit; visibility is earned.** Confidence tiers are
   recorded per fact; a separate "heat" score decides only what gets
   injected into context.
4. **Local-first, LLM-optional.** The core write/read path is pure
   Python + regex + PostgreSQL. A local LLM is used only by the optional
   sweep pass, and its absence must degrade silently.
5. **Nothing leaves the machine.** No telemetry; the only endpoints are
   your database and (optionally) localhost Ollama.

## 2. Components

| Component | File(s) | Role |
|---|---|---|
| Core engine + CLI | `app/sphinx.py` | parser, graph writer, resolver, clarify, heat, topics; importable as a library |
| Capture gate | `app/gate.py` | rule-based extraction, per-session buffers, raw logs, rotation, optional sweeps, roster |
| MCP server | `app/mcp_server.py` | stdio JSON-RPC server exposing the engine as tools |
| Seed intake | `app/questionnaire.py` | interactive/file-based walk that seeds the graph through the same grammar |
| OpenCode plugin | `opencode-plugin/sphinx-memory/index.js` | event wiring: prompt gating, roster injection, flush/sweep scheduling |
| Schema | `app/schema.sql`, `app/apply_schema.py` | five-table PostgreSQL schema + applier |

Data flow: OpenCode events → plugin → `gate.py` subprocess → buffers/raw
logs → `sphinx.record()` → PostgreSQL. Reads go the other way: MCP tools /
CLI → `sphinx.resolve()` / `profile()` → graph.

## 3. Data model

Five tables (see `app/schema.sql` for column-level comments):

- **`entities`** — the noun registry. One row per thing. `id` is a stable
  `"<type>:<slug>"` (e.g. `person:alice`, `app:billing`, `concept:jazz`)
  assigned at first mention and never renamed. `aliases` is a JSONB array
  of lowercase reference strings that resolve here, GIN-indexed for exact
  containment (`aliases @> '["my wife"]'`). Types: `person` (default),
  `app`, `project`, `org`, `place`, `pet`, `concept`.
- **`sentences`** — append-only structured-English log. Every recorded
  sentence lands here with its parsed subject/predicate/object, `as_of`
  date, confidence tier, scope, session id, and timestamp. Unparseable
  sentences are stored with NULL parsed columns — the log never loses
  data. Rows with predicate `resolves-to` are the disambiguation store
  written by the clarify path.
- **`attributes`** — typed key/value characteristics of an entity. One row
  per `(entity, key, scope, session)` (unique index). Re-assertion updates
  in place (`value`, `confidence`, `last_verified`). Values are JSONB, so
  multi-valued keys can hold arrays.
- **`relations`** — directed edges between entities over a controlled
  predicate vocabulary (`works-at`, `depends-on`, `spouse-of`,
  `child-of`, `member-of`, `built-with`, …). One row per distinct
  `(subject, predicate, object, scope, session)`; re-assertion updates
  confidence/as-of.
- **`topics`** — boot-pack assembly units: an id, a label, and a JSONB
  array of entity ids.

Foreign keys cascade from attributes/relations to entities;
`source_sentence_id` links every derived fact back to its provenance row.

## 4. Sentence grammar

The parser (`parse_sentence`) accepts a deliberately small controlled
grammar. Subject = leading entity text; the verb phrase is located
longest-first against `VERB_MAP`, then an `is`/`has`/`are` fallback:

| Form | Example | Result |
|---|---|---|
| `<subj> <verb phrase> <obj>` | `app billing depends on app auth` | `depends-on` relation |
| `<subj> is <digits>[ years old]` | `my child Alice is 14` | numeric attribute (`age` for persons, `number` otherwise) + kinship |
| `<subj> is my <kin>` | `Alice is my spouse` | alias on subject + `<kin>-of` relation toward the operator |
| `<subj> has <key> <value>` | `Alice has email alice@example.com` | attribute; value is everything after the first space |
| `<subj> is <obj>` | `Bob is a kind` | literal `is` attribute (or name+alias when a capitalized name follows a person subject) |

Controlled verb phrases map to canonical predicates: `depends on/upon`,
`works at/for`, `lives in`, `is married to` / `is the spouse of`,
`is the child of`, `is the parent of`, `is part of` / `is a member of` /
`member of`, `is built with` / `built with`, `owns`, `likes`/`like`,
`manages`, `reports to`. `are` normalizes to `is`.

Modifiers:

- **Confidence adverbs** prefix the sentence: `definitely`/`confirmed` →
  `operator`, `probably` → `session`, `maybe` → `inferred`.
- **`as-of <YYYY-MM-DD>`** suffix dates the fact.
- **Kinship phrases** (`my wife`, `our child Alice`, `the mother`) resolve
  through the `KINSHIP` table to `<kin>-of` relations pointing at the
  canonical operator entity (`person:user`).
- **Type prefixes** (`app`, `project`, `org`/`company`, `place`, `pet`,
  `concept`) classify the object entity.

Sentences the grammar cannot parse are still logged (subject/predicate
NULL) — logging is unconditional; *applying* is not.

## 5. Write path (`record`)

`record(conn, text, …)` per sentence:

1. **Parse** (grammar above).
2. **Dedupe**: if the identical sentence text was logged before, reuse its
   sentence id (no new row) but still re-apply to the graph, so
   re-assertion semantics (`last_verified`, derived state) are preserved.
3. **Subject**: self-references (`the operator`, `i`, `me`, `my`) always
   normalize to `person:user`. Otherwise resolve-first (exact tiers only);
   a bare name stops splitting into a stray entity when a canonical match
   exists. An ambiguous subject logs the sentence only — it never
   auto-merges.
4. **Apply**: person `name` attribute; kinship relation(s); relation for
   controlled verbs; numeric / `is` / `has` attributes otherwise. Every
   derived row carries `source_sentence_id`.

## 6. Trust tiers

Three tiers, recorded per attribute/relation/sentence:

| Tier | Meaning | Typical source |
|---|---|---|
| `operator` | authoritative | the operator stated it directly; questionnaire answers; `remember:` prompts |
| `session` | provisional, from this session's conversation | rule-gated capture buffer flush |
| `inferred` | extracted, needs verification | LLM sweep of raw logs |

Confidence adverbs in the sentence map to tiers; explicit `--confidence` /
tool arguments override. Tiers are display/filter metadata — they travel
with the fact into profiles and boot packs.

## 7. Heat (visibility, not trust)

Session-start context is finite, so the roster injector shows only the
most relevant entities. Heat answers "what has this session been about
lately?":

```
heat(entity) = (mentions + resolve_hits) × recency_decay
mentions       = distinct source sentences touching the entity (graph)
resolve_hits   = file-backed counter of user-facing resolve() hits
recency_decay  = 1.0 (≤7d) / 0.5 (≤30d) / 0.25 (older) since last activity
```

Entities with zero signal are omitted (cold → resolve-only lookup). The
canonical operator entity is pinned first. **Heat never changes a
confidence tier and never hides an entity from `resolve`/`profile`** —
it only orders the injected roster.

## 8. Resolve ladder + clarify

`resolve(conn, ref)` walks four tiers and stops at the first hit:

1. **exact alias** — `aliases @> [ref]` containment;
2. **label / id** — case-insensitive equality;
3. **name attribute** — entities whose `name` attribute equals the ref;
4. **fuzzy** — substring `LIKE` over label/aliases (limited, opt-out).

Status is `found` (one match), `ambiguous` (several — surfaced, never
auto-merged), or `not-found`. The `clarify` loop turns a bad reference
into memory: for `ambiguous`, the caller picks among the matches; for
`not-found`, the caller supplies a sentence or a name. Either way the
answer is written back (a `resolves-to` sentence + alias on the entity),
so the same reference resolves cleanly forever after.

## 9. Topics + boot packs

`topic_set` creates/replaces a named cluster of entities; `boot_pack`
renders the cluster as one compact block (profile per entity: attributes
with tier/as-of/scope/staleness, computed age from birth, bidirectional
relations). Boot packs are what session start injects — a bounded,
readable block instead of replayed history.

## 10. Capture pipeline (OpenCode plugin)

The plugin subscribes to OpenCode's V2 host API and schedules work; all
memory logic lives in `gate.py`:

| Event | Plugin action | gate.py action |
|---|---|---|
| `prompt` hook | gate the user's text; honor `remember:` | `--gate --raw`: rule-extract candidates → session buffer; append raw text |
| `context` hook | inject roster once per session | `--boot-pack`: heat-ranked known-entities block |
| assistant text (on idle) | capture model replies | `--assistant`: echo-filtered `asst:` lines appended to the raw log |
| `session.idle` / `session.step.ended` | flush | `--flush`: drain buffer(s) into the graph at `session` tier; rotate oversized raw log into a slab and sweep it; retry one leftover slab |
| `session.deleted` | final pass | `--sweep`: LLM-sweep the session's raw log + slabs at `inferred` tier |
| plugin start | catch-up | `--catchup`: sweep stale logs/slabs from sessions closed without deletion (skips files touched in the last 15 min, bounded files per pass) |

Two storage layers per session (both under `$SPHINX_HOME`):

- **buffer/** — structured candidate sentences (JSONL), deduped, flushed
  at `session` tier at turn end. Failed lines stay buffered.
- **raw/** — the conversation text itself, kept for the optional sweep.
  Marathon safety: past a size bound the log is atomically renamed to a
  timestamped *slab* and swept; new prompts start a fresh log. At most one
  leftover slab is retried per flush, keeping turn-end latency bounded.

**Assistant echo filter.** Assistant replies are appended only if a
sufficient share (≥40%) of their content words is new relative to the
session's raw log so far — parroted echoes of the user's own statements
are dropped, genuinely new details survive, and kept lines are prefixed
`asst: ` so sweeps can attribute them.

**Ollama is optional.** Before rotating, sweeping or catching up, gate.py
probes the configured server (`SPHINX_OLLAMA_URL`, default
`http://127.0.0.1:11434`). Unreachable → the pass no-ops silently and the
raw files stay pending for a later pass. Nothing else in the system
depends on the LLM: gate, record, flush, buffers, resolve, profile and
boot packs are pure code + SQL.

## 11. MCP tools

`app/mcp_server.py` speaks stdio JSON-RPC (protocol 2024-11-05):

| Tool | Purpose |
|---|---|
| `record` | one structured sentence (confidence/scope/session/as-of optional) |
| `record_batch` | file of sentences, one per line, `#` comments |
| `resolve` | reference → `found`/`ambiguous`/`not-found` + matches (counts a heat hit) |
| `profile` | compact profile block for one entity (counts a heat hit) |
| `clarify` | write back a clarified reference (answer required; never prompts) |
| `topic` | create/replace a topic cluster |
| `boot_pack` | render a topic's cluster for session-start injection |

Resolve hits are counted only at these user-facing boundaries — write-path
mechanics are not interest signals.

## 12. CLI

```
python3 app/sphinx.py record "<sentence>" [--confidence T] [--scope S]
                           [--session-id ID] [--as-of YYYY-MM-DD]
python3 app/sphinx.py record-batch FILE
python3 app/sphinx.py resolve REF
python3 app/sphinx.py clarify REF [--answer A]
python3 app/sphinx.py topic ID LABEL ENTITY...
python3 app/sphinx.py boot-pack TOPIC
```

`gate.py` is invoked as a subprocess by the plugin (its flags are listed in
the section 10 table) and is also usable directly.

## 13. Privacy posture

The repository contains code and schema only. All runtime state — graph,
buffers, raw logs, hit counters, plugin log — lives in the operator's own
database and `$SPHINX_HOME`. Examples are synthetic. The LLM sweep, when
enabled, talks to a local server only. See the privacy statement in the
README.
