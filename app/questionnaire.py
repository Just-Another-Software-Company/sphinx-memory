#!/usr/bin/env python3
"""sphinx-memory questionnaire — seed intake walk.

Interactive walk over 7 sections; every answer becomes a structured
sentence recorded with scope=global, confidence=operator (the operator
answered about themselves, so it is authoritative). Feeds the same write
grammar as `sphinx.py record` — no separate write path.

Usage:
  python3 questionnaire.py                  # full interactive walk
  python3 questionnaire.py --section work   # one section only
  python3 questionnaire.py --emit           # print questions for a
                                            #   chat-mediated walk
  python3 questionnaire.py --answers f.txt  # record from an answer file
  python3 questionnaire.py --dry-run        # print sentences, write nothing
  python3 questionnaire.py --yes            # skip the confirm step
"""
from __future__ import annotations

import argparse
import re
import sys

import sphinx as sx
from sphinx import KINSHIP, USER_EID, connect


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


# --- answer -> entry parsing -------------------------------------------------
def entries(text: str):
    """'a 45, b 8' / 'a, b' -> ['a 45', 'b 8'] (comma-split, trimmed)."""
    return [e.strip() for e in text.split(",") if e.strip()]


def pull_deceased(entry: str):
    """Strip a trailing 'deceased' marker ('Alex grandmother deceased.')
    -> (entry_without_marker, deceased_flag)."""
    m = re.match(r"^(.*\S)\s+deceased\s*\.?$", entry, re.I)
    if m:
        return m.group(1), True
    return entry, False


def split_entry(entry: str):
    """'Name 45' | 'Name 1979-03-04' | 'Name (kin)' | 'kin Name' | 'Name kin'
    -> (kin, name, age, birth)."""
    entry = re.sub(r"\b(half|step)\s+(sister|brother)\b", r"\1-\2",
                   entry, flags=re.I)
    age = birth = None
    m = re.match(r"^(.*?)\s+((?:19|20)\d{2}(?:-\d{2}){0,2})$", entry)
    if m:
        entry, birth = m.group(1).strip(), m.group(2)
    else:
        m = re.match(r"^(.*?)\s+(\d{1,3})$", entry)
        if m:
            entry, age = m.group(1), int(m.group(2))
    kin = None
    m = re.match(r"^(.+?)\s*\((\w[\w-]*)\)$", entry)
    if m:
        entry, kin = m.group(1).strip(), m.group(2).lower()
    else:
        toks = entry.split()
        if len(toks) > 1 and toks[0].lower() in KINSHIP:
            kin, entry = toks[0].lower(), " ".join(toks[1:])
        elif len(toks) > 1 and toks[-1].lower() in KINSHIP:
            kin, entry = toks[-1].lower(), " ".join(toks[:-1])
    return kin, entry, age, birth


# --- section builders: answer text -> sentence list ---------------------------
def attr_list(template):
    def build(text):
        return [template.format(v=v) for v in entries(text)]
    return build


def fam_sentences(kin_default, text):
    """Immediate family: 'Riley 8' -> 'my child Riley is 8'.

    Without an age, emit the object-kin form ('Mary is my mother') —
    bare 'my mother Mary' has no verb and would log without applying.
    """
    out = []
    for e in entries(text):
        e, dec = pull_deceased(e)
        kin, name, age, birth = split_entry(e)
        kin = kin or kin_default
        if birth is not None:
            out.append(f"my {kin} {name} has birth {birth}")
        elif age is not None:
            out.append(f"my {kin} {name} is {age}")
        else:
            out.append(f"{name} is my {kin}")
        if dec:
            out.append(f"{name} has status deceased")
    return out


def ext_sentences(text):
    """Extended family: kin REQUIRED ('Tom uncle', 'Kate (cousin)')."""
    out = []
    for e in entries(text):
        e, dec = pull_deceased(e)
        kin, name, age, birth = split_entry(e)
        if not kin:
            print(f"  ! skipped {e!r}: extended family needs a kin word")
            continue
        if birth is not None:
            out.append(f"my {kin} {name} has birth {birth}")
        elif age is not None:
            out.append(f"my {kin} {name} is {age}")
        else:
            out.append(f"{name} is my {kin}")
        if dec:
            out.append(f"{name} has status deceased")
    return out


def pet_sentences(text):
    """Pets: 'Rex dog' -> owns-relation + species attribute."""
    out = []
    for e in entries(text):
        e, dec = pull_deceased(e)
        bm = re.match(r"^(.*?)\s+((?:19|20)\d{2}(?:-\d{2}){0,2})$", e)
        birth = None
        if bm:
            e, birth = bm.group(1).strip(), bm.group(2)
        toks = e.split()
        name = " ".join(toks[:-1]) if len(toks) > 1 else e
        kind = toks[-1] if len(toks) > 1 else None
        out.append(f"the operator owns pet {name}")
        if kind:
            out.append(f"pet {name} has species {kind}")
        if birth:
            out.append(f"pet {name} has birth {birth}")
        if dec:
            out.append(f"pet {name} has status deceased")
    return out


def place_sentences(text):
    """Places: 'home=Springfield' -> lives-in + city attribute."""
    out = []
    for e in entries(text):
        if "=" in e:
            name, city = (p.strip() for p in e.split("=", 1))
            out.append(f"the operator lives in place {name}")
            if city:
                out.append(f"place {name} has city {city}")
        else:
            out.append(f"the operator lives in place {e}")
    return out


def dep_sentences(noun, text):
    """Projects/apps: 'Name' or 'A depends on B' (or 'A -> B').

    'A, B and C' list style is normalized first; 'and' is never a name
    character in these fields."""
    text = re.sub(r"\s+and\s+", ", ", text, flags=re.I)
    def clean(s):
        return re.sub(r"^(app|project)\s+", "", s.strip(), flags=re.I)
    out = []
    for e in entries(text):
        m = re.match(r"^(.+?)\s+(?:depends on|->)\s+(.+)$", e, re.I)
        if m:
            out.append(f"{noun} {clean(m.group(1))} depends on "
                       f"{noun} {clean(m.group(2))}")
        else:
            out.append(f"the operator manages {noun} {clean(e)}")
    return out


# --- sections ------------------------------------------------------------------
SECTIONS = [
    ("identity", "Identity", [
        ("name", "your name",
         attr_list("the operator has name {v}")),
        ("pronouns", "your pronouns",
         attr_list("the operator has pronouns {v}")),
        ("birth", "your birth date (YYYY[-MM[-DD]])",
         attr_list("the operator has birth {v}")),
        ("timezone", "your timezone",
         attr_list("the operator has timezone {v}")),
        ("handles", "your handles (comma-sep)",
         attr_list("the operator has handle {v}")),
    ]),
    ("family", "Family — immediate", [
        ("spouse", "spouse (Name [birth YYYY[-MM[-DD]]])",
         lambda t: fam_sentences("spouse", t)),
        ("children", "children (Name [birth], ...)",
         lambda t: fam_sentences("child", t)),
        ("parents", "parents (Name [kin]; kin=mother/father)",
         lambda t: fam_sentences("parent", t)),
        ("siblings", "siblings (Name [kin]; kin=sister/brother)",
         lambda t: fam_sentences("sibling", t)),
    ]),
    ("extended", "Family — extended", [
        ("kin", "grandparents/aunts/uncles/cousins/in-laws — 'Name kin', "
                "kin REQUIRED (grandmother/grandfather/aunt/uncle/cousin/"
                "nephew/niece/in-law), optional birth date",
         ext_sentences),
    ]),
    ("household", "Household", [
        ("pets", "pets (Name [kind] [birth], ...)", pet_sentences),
        ("places", "places (name=city, ...)", place_sentences),
    ]),
    ("work", "Work & projects", [
        ("company", "employer/company",
         attr_list("the operator works at company {v}")),
        ("role", "your role", attr_list("the operator has role {v}")),
        ("teams", "teams (comma-sep)",
         attr_list("the operator is a member of concept {v}")),
        ("projects", "projects ('Name' or 'A depends on B')",
         lambda t: dep_sentences("project", t)),
        ("apps", "apps ('Name' or 'A depends on B')",
         lambda t: dep_sentences("app", t)),
    ]),
    ("hobbies", "Hobbies & interests", [
        ("likes", "hobbies/interests (comma-sep)",
         attr_list("the operator likes concept {v}")),
    ]),
    ("preferences", "Preferences", [
        ("style", "communication style",
         attr_list("the operator has communication-style {v}")),
        ("tooling", "preferred tooling (comma-sep)",
         attr_list("the operator has tooling {v}")),
        ("routines", "routines (comma-sep)",
         attr_list("the operator has routine {v}")),
    ]),
]


def collect_fields(sections):
    """[(section_title, prompt, builder)] in walk order."""
    return [(title, prompt, build) for _k, title, fields in sections
            for _fk, prompt, build in fields]


def build_and_write(sents_by_field, dry_run, assume_yes) -> int:
    """Preview, confirm, and record the built sentences (shared path)."""
    all_sents = [s for group in sents_by_field for s in group]
    if not all_sents:
        print("nothing to record")
        return 0
    print(f"\n-- {len(all_sents)} sentences --")
    for i, s in enumerate(all_sents, 1):
        print(f"  {i:2}. {s}")
    if dry_run:
        print("[dry-run: nothing written]")
        return 0
    if not assume_yes and _ask("record these? [y/N] ").lower() not in ("y", "yes"):
        print("aborted — nothing written")
        return 1
    with connect() as conn:
        for s in all_sents:
            res = sx.record(conn, s, confidence="operator", scope="global")
            applied = "; ".join(res["applied"]) or "logged only"
            print(f"sentence #{res['sentence_id']}: {applied}")
    return 0


def walk(sections, dry_run=False, assume_yes=False) -> int:
    fields = collect_fields(sections)
    answers = []
    last_title = None
    for title, prompt, _build in fields:
        if title != last_title:
            print(f"\n== {title} ==")
            last_title = title
        answers.append(_ask(f"  {prompt}: "))
    return build_and_write([build(a) for (_t, _p, build), a
                            in zip(fields, answers) if a],
                           dry_run, assume_yes)


def walk_from_answers(sections, path, dry_run=False, assume_yes=False) -> int:
    """Chat-mediated walk: answers supplied as a file, one line per
    question in --emit order; blank line = skip that question."""
    fields = collect_fields(sections)
    with open(path) as fh:
        lines = [ln.rstrip("\n") for ln in fh]
    if len(lines) < len(fields):
        print(f"! {len(fields) - len(lines)} answer(s) missing — "
              "treated as blank")
        lines += [""] * (len(fields) - len(lines))
    elif len(lines) > len(fields):
        print(f"! {len(lines) - len(fields)} extra answer line(s) ignored")
        lines = lines[:len(fields)]
    return build_and_write([build(a) for (_t, _p, build), a
                            in zip(fields, lines) if a.strip()],
                           dry_run, assume_yes)


def emit(sections) -> int:
    """Print the questions for a chat-mediated walk."""
    fields = collect_fields(sections)
    for n, (title, prompt, _build) in enumerate(fields, 1):
        print(f"{n}. [{title}] {prompt}")
    print(f"-- {len(fields)} questions; answer file: one line per "
          "question, blank line = skip")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="sphinx-questionnaire",
        description="sphinx-memory — seed intake walk")
    ap.add_argument("--section", choices=[k for k, *_ in SECTIONS])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--emit", action="store_true",
                    help="print the questions for a chat-mediated walk")
    ap.add_argument("--answers", metavar="PATH",
                    help="answer file for a chat-mediated walk: one line "
                         "per question in --emit order, blank = skip")
    ap.add_argument("--yes", action="store_true",
                    help="skip the confirm step")
    a = ap.parse_args(argv)
    sections = (SECTIONS if not a.section
                else [s for s in SECTIONS if s[0] == a.section])
    if a.emit:
        return emit(sections)
    if a.answers:
        return walk_from_answers(sections, a.answers, dry_run=a.dry_run,
                                 assume_yes=a.yes)
    return walk(sections, dry_run=a.dry_run, assume_yes=a.yes)


if __name__ == "__main__":
    sys.exit(main())