#!/usr/bin/env python3
"""Flag lahti.bib titles whose capitalisation pandoc will get wrong.

    python3 check_title_case.py [--base OLD.bib] [--warn-only] [lahti.bib]

The website (bibtex2json.yml) turns lahti.bib into CSL JSON with pandoc,
which rewrites English titles into sentence case: every word that is not
inside {braces} is lowercased, except the first word, and the first letter
of the title and of the part after a colon is capitalised. So, unless
braced,

    in R                    -> in r
    vegan: Community ...    -> Vegan: Community ...
    in Sweden and Finland   -> in sweden and finland

This script finds the words that pandoc would change in a way that is
probably wrong:

  1. a single capital letter (R, S) outside braces;
  2. a title, or a part before a colon, that starts in lower case
     (software names: vegan, sorvi, pxweb);
  3. in a title already written in sentence case, a capitalised word in the
     middle of a sentence (proper nouns: Finland, Lyme, Lotka-Volterra).

Title Case titles are not checked for rule 3: there a capital means nothing.
Fix a finding by bracing the word: {R}, {vegan}, {Finland}.

With --base, only entries whose title differs from the one in OLD.bib are
checked, so old entries do not block new ones. Exits 1 if anything was
found, unless --warn-only is given. Inside GitHub Actions the findings are
also printed as annotations.
"""
import argparse, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
BIB = os.path.join(HERE, os.pardir, "lahti.bib")
GH = os.environ.get("GITHUB_ACTIONS") == "true"

ENTRY = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,")
PROT = "\x01"                     # stands for a braced group
TITLE = re.compile(r"(?<![\w-])title\s*=\s*\{", re.I)


def titles(text):
    """{key: (title, line)} for every entry with a braced title field."""
    out = {}
    starts = [m for m in ENTRY.finditer(text)
              if m.group(1).lower() not in ("comment", "string", "preamble")]
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        t = TITLE.search(text, m.end(), end)
        if not t:
            continue
        depth, k = 1, t.end()
        while depth and k < end:
            depth += {"{": 1, "}": -1}.get(text[k], 0)
            k += 1
        out[m.group(2)] = (text[t.end():k - 1],
                           text.count("\n", 0, t.start()) + 1)
    return out


def unbraced(title):
    """The title with TeX markup removed and every {...} group replaced by
    PROT, so a braced word still counts as a word but is never flagged."""
    s = re.sub(r"<[^>]*>", "", title)          # <i>...</i> markup
    s = re.sub(r"\\[\"'`^~=.]", "", s)          # accents: M\"akel\"a
    s = re.sub(r"\\[A-Za-z]+\s*(?=\{)", "", s)  # \emph{...}
    out, depth = [], 0
    for ch in s:
        if ch == "{":
            if depth == 0:
                out.append(PROT)
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def findings(title):
    s = unbraced(title)
    # Sentence starts: the title start and after : . ? !
    words = []                                 # (word, starts_a_sentence)
    start = True
    for tok in re.finditer(r"[^\s]+", s):
        w = tok.group()
        core = re.sub(r"^[^\w\x01]+|[^\w\x01]+$", "", w)
        if core and PROT not in core:
            words.append((core, start))
        start = bool(re.search(r"[:.?!]$", w)) or (start and not core.strip())
    found = []
    # Rule 1: lone capital letter; "A" and "I" are ordinary words.
    found += [w for w, first in words
              if re.fullmatch(r"[A-Z]", w) and w not in ("A", "I")
              and not first]
    # Rule 2: an all-lowercase first word, which pandoc capitalises. Words
    # with a capital or digit inside (fdeSolver, miaViz, fmi2) are kept.
    m = re.match(r"\s*([a-z]+)\b(?![\w\x01])", s)
    if m:
        found.append(m.group(1))
    # Rule 3: proper nouns in sentence-case titles. A word is "plain
    # capitalised" if each hyphen part has a capital only at its start;
    # words like ESTC or HoloFoodR are left alone by pandoc.
    def plain_cap(w):
        parts = [p for p in w.split("-") if p]
        return parts and all(p[0].isupper() and p[1:].islower()
                             for p in parts if p[:1].isalpha())\
            and w[:1].isupper()
    mid = [w for w, first in words if not first and len(w) > 1]
    long_ = [w for w in mid if len(w) > 3 and w[:1].isalpha()]
    caps = [w for w in long_ if w[:1].isupper()]
    if long_ and len(caps) / len(long_) < 0.5:
        found += [w for w in mid if plain_cap(w)]
    seen = set()
    return [w for w in found if not (w in seen or seen.add(w))]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("bib", nargs="?", default=BIB)
    ap.add_argument("--base", help="older .bib: check only changed titles")
    ap.add_argument("--warn-only", action="store_true",
                    help="report, but exit 0")
    a = ap.parse_args()
    new = titles(open(a.bib, encoding="utf-8").read())
    old = titles(open(a.base, encoding="utf-8").read()) if a.base else {}
    n = 0
    for key, (title, line) in new.items():
        if a.base and key in old and old[key][0] == title:
            continue
        bad = findings(title)
        if not bad:
            continue
        n += 1
        flat = " ".join(title.split())
        msg = (f"{key}: brace {', '.join(bad)} so the website keeps the "
               f"capitalisation, e.g. {{{bad[0]}}}. Title: {flat}")
        print(msg)
        if GH:
            level = "warning" if a.warn_only else "error"
            print(f"::{level} file={os.path.relpath(a.bib)},line={line}::"
                  + msg)
    if n:
        print(f"{n} title(s) to check.", file=sys.stderr)
    return 1 if n and not a.warn_only else 0


if __name__ == "__main__":
    sys.exit(main())
