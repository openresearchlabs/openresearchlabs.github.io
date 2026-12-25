#!/usr/bin/env python3
"""Find publications that are not yet in lahti.bib, or not yet complete there.

    python3 publist_candidates.py [--extra-dois FILE] [-o candidates.bib]
                                  [--updates updates.bib]

Sources a list of DOIs, drops the ones already recorded, checks that the
author list really includes LL, and drafts a .bib entry for each survivor.
Nothing is written into lahti.bib: the drafts go to a separate file for
review, because the fields that decide where an entry is filed -- pubclass,
keywords, group -- are judgement calls that metadata cannot make.

ORCID is the default source: it ingests from Crossref and DataCite, so it
needs no parsing and no credentials. `--extra-dois` takes one DOI per line,
which is how DOIs harvested from email are fed in.

A candidate is skipped when it is:
  - already in lahti.bib, by DOI or by title
  - a conference abstract, unless it is a full proceedings paper
  - a correction, erratum or author correction
  - a preprint of something already recorded: same title, or linked by
    Crossref to a published DOI in lahti.bib (this catches retitled papers)
Every skip is reported with its reason, so the rules can be argued with.

A title match is not always a skip. An entry recorded before it was
published -- in press, submitted, a preprint, or a peer-reviewed entry
without a DOI -- is a placeholder, and when the published version turns up it is reported as an
UPDATE to that entry (same key) instead. Placeholders are also looked up on
Crossref by title every run, so they are completed even when ORCID never
lists the published DOI. `--updates` writes those drafts to their own file.

Titles change between versions, so exact matching misses some. Pairs whose
titles are merely similar -- two entries in lahti.bib, or a proposed
candidate and an entry -- are reported as POSSIBLE DUPLICATES, for a person
to decide: distinct works, or one replacing the other. A pair judged
distinct goes into distinct.txt and is not raised again. `--duplicates`
writes the list to its own file.

Every preprint is screened against all of lahti.bib in this way, by shared
co-authors as well as by title. One that may be a version of a recorded work
is listed as a possible duplicate only, and is not proposed until the pair is
in distinct.txt. If it is the same work, its DOI goes into declined.txt.
"""
import argparse, html, json, os, re, subprocess, sys, time, unicodedata
import difflib, itertools, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
BIB = os.path.join(HERE, os.pardir, "lahti.bib")
ORCID = "0000-0001-5537-637X"
DECLINED = os.path.join(HERE, "declined.txt")
DISTINCT = os.path.join(HERE, "distinct.txt")
ME = "Lahti"
UA = "publist-candidates (mailto:leo.lahti@iki.fi)"


# ----------------------------------------------------------------- helpers

def fetch(url, accept=None):
    cmd = ["curl", "-sS", "-m", "30", "-L", "-H", "User-Agent: " + UA]
    if accept:
        cmd += ["-H", "Accept: " + accept]
    return subprocess.run(cmd + [url], capture_output=True, text=True).stdout


def norm(s):
    s = html.unescape(html.unescape(s or ""))     # some feeds double-escape
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"<[^>]+>", " ", s)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def bib_entries(path):
    raw = open(path, encoding="utf-8").read()
    out, i = [], 0
    pat = re.compile(r"@(\w+)\s*\{\s*([^,\n]+),")
    while True:
        m = pat.search(raw, i)
        if not m:
            break
        depth, k = 0, raw.index("{", m.start())
        while k < len(raw):
            if raw[k] == "{":
                depth += 1
            elif raw[k] == "}":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        out.append(raw[m.start():k + 1])
        i = k + 1
    return out


def field(block, name):
    m = re.search(r"^\s*" + name + r"\s*=\s*", block, re.M | re.I)
    if not m:
        return None
    p = m.end()
    if p < len(block) and block[p] == "{":
        depth, q = 0, p
        while q < len(block):
            if block[q] == "{":
                depth += 1
            elif block[q] == "}":
                depth -= 1
                if depth == 0:
                    break
            q += 1
        return re.sub(r"[{}]", "", block[p + 1:q])
    m2 = re.match(r"[^,\n]+", block[p:])
    return m2.group(0).strip() if m2 else None


def bib_key(block):
    m = re.match(r"@\w+\s*\{\s*([^,\n]+),", block)
    return m.group(1).strip() if m else ""


PENDING = {"inpress", "submitted", "preprint"}
PEER_REVIEWED = {"a1", "a2", "a3", "a5"}


def is_placeholder(block):
    """An entry recorded before its final, published form was known: in
    press, submitted or a preprint, or a peer-reviewed entry with no DOI.
    Software, theses, blogs and popular pieces often have no DOI by nature
    and are left alone."""
    state = (field(block, "pubstate") or "").strip().lower()
    cls = (field(block, "pubclass") or "").strip().lower()
    if state in PENDING or cls in PENDING:
        return True
    return cls in PEER_REVIEWED and not (field(block, "doi") or "").strip()


# ------------------------------------------------------ possible duplicates

# Software, data, talks, theses and blogs legitimately share a paper's title
# ("Data for: ...", a package and its article): never compared.
NOT_COMPARED = {"i1", "i2", "g", "e1"}
STOPWORDS = set("a an the of in and for with to on from by at as is are its "
                "using via".split())


def surnames(authors):
    """Normalised surnames of a bibtex 'and'-joined or CSL author list."""
    out = []
    for a in authors:
        n = norm(a).split()
        if n:
            out.append(n[-1])
    return out


def work(ident, title, authors, cls, pending):
    names = surnames(authors)
    return {"id": ident, "title": title, "norm": norm(title),
            "words": {w for w in norm(title).split() if w not in STOPWORDS},
            "first": names[0] if names else "",
            "coauthors": set(names) - {ME.lower()},
            "cls": cls, "pending": pending}


def bib_work(block):
    authors = re.split(r"\s+and\s+", field(block, "author") or "")
    cls = (field(block, "pubclass") or "").strip().lower()
    state = (field(block, "pubstate") or "").strip().lower()
    return work(bib_key(block), field(block, "title") or "", authors, cls,
                state in PENDING or cls in PENDING)


def csl_work(c):
    authors = ["%s %s" % (a.get("given") or "", a.get("family") or "")
               for a in c.get("author") or []]
    return work((c.get("DOI") or "").lower(), c.get("title") or "", authors,
                "", c.get("type") == "posted-content")


def same_team_and_topic(x, y):
    """At least half of the co-authors and of the title words are shared,
    counted against the shorter list: titles, author lists and even the
    first author can change between a preprint and its published version."""
    def shared(a, b):
        return len(a & b) / min(len(a), len(b)) if a and b else 0
    return (shared(x["coauthors"], y["coauthors"]) >= 0.5
            and shared(x["words"], y["words"]) >= 0.5)


def similar(x, y):
    """Title similarity in [0, 1] if x and y may be versions of one work,
    else None. Identical titles are handled elsewhere, as updates."""
    if x["cls"] in NOT_COMPARED or y["cls"] in NOT_COMPARED:
        return None
    if not x["words"] or not y["words"] or x["norm"] == y["norm"]:
        return None
    if not x["coauthors"] & y["coauthors"] and x["coauthors"] and y["coauthors"]:
        return None
    r = difflib.SequenceMatcher(None, x["norm"], y["norm"]).ratio()
    if (x["pending"] or y["pending"]) and same_team_and_topic(x, y):
        return r
    if len(x["words"] & y["words"]) / len(x["words"] | y["words"]) < 0.4:
        return None
    if r >= 0.8:
        return r
    # a manuscript retitled on its way to print: same first author, and one
    # of the two is still a preprint or in press
    if (r >= 0.65 and x["first"] and x["first"] == y["first"]
            and (x["pending"] or y["pending"])):
        return r
    return None


def load_distinct():
    """Pairs a person has judged to be distinct works: keys or DOIs."""
    out = set()
    if os.path.exists(DISTINCT):
        for line in open(DISTINCT, encoding="utf-8"):
            ids = line.split("#")[0].split()
            if len(ids) == 2:
                out.add(frozenset(i.lower() for i in ids))
    return out


def possible_duplicates(entries, candidates, distinct):
    """[(ratio, a, b)]: entry pairs within lahti.bib, then candidate-entry
    pairs, minus those recorded in distinct.txt."""
    out = []
    pairs = list(itertools.combinations(entries, 2))
    pairs += [(c, e) for c in candidates for e in entries]
    for a, b in pairs:
        if frozenset((a["id"].lower(), b["id"].lower())) in distinct:
            continue
        r = similar(a, b)
        if r is not None:
            out.append((r, a, b))
    return sorted(out, key=lambda x: -x[0])


# -------------------------------------------------------------- the filters

CORRECTION = re.compile(r"^\s*(author\s+)?(correction|corrigendum|erratum|"
                        r"retraction|publisher\s+correction)\b", re.I)
# a poster or session code opening the title: PWE-361, OP0123, P-45
POSTER_CODE = re.compile(r"^\s*[A-Z]{1,4}[-\s]?\d{2,5}\b")
ABSTRACT_ISSUE = re.compile(r"suppl|oce|abstract", re.I)
# A369.1, e210: abstract pagination rather than a page range
ABSTRACT_PAGE = re.compile(r"^(A\d|e\d+$)", re.I)


def is_shouted(title):
    letters = [c for c in re.sub(r"<[^>]+>", "", title or "") if c.isalpha()]
    if len(letters) < 12:
        return False
    return sum(c.isupper() for c in letters) / len(letters) > 0.75


def abstract_reason(c):
    """Why this looks like a conference abstract, or None."""
    title = (c.get("title") or "")
    issue = str(c.get("issue") or "")
    page = str(c.get("page") or "")
    container = (c.get("container-title") or "")
    if ABSTRACT_ISSUE.search(issue):
        return "supplement issue %r" % issue
    if ABSTRACT_PAGE.match(page):
        return "abstract pagination %r" % page
    if POSTER_CODE.match(title):
        return "title opens with a poster code"
    if is_shouted(title):
        return "title is all capitals"
    if re.search(r"conference series|abstracts?$", container, re.I):
        return "venue is an abstract series"
    return None


def load_declined():
    """DOIs already considered and rejected; a judgement, so it is recorded."""
    if not os.path.exists(DECLINED):
        return set()
    out = set()
    for line in open(DECLINED, encoding="utf-8"):
        line = line.split("#")[0].strip().lower()
        if line.startswith("10."):
            out.add(line)
    return out


def published_dois(c):
    """DOIs that a preprint's own metadata names as its published version."""
    links = (c.get("relation") or {}).get("is-preprint-of") or []
    return {(x.get("id") or "").strip().lower() for x in links
            if x.get("id-type") == "doi"}


def classify(c, bib_dois, bib_titles, declined=frozenset()):
    """(verdict, reason). verdict is 'propose', 'update' or 'skip'.

    bib_titles maps a normalised title to its lahti.bib block. For 'update'
    the reason is the key of the entry to complete.
    """
    doi = (c.get("DOI") or "").lower()
    if doi in declined:
        return "skip", "considered before and declined"
    title = c.get("title") or ""
    if doi in bib_dois:
        return "skip", "already in the file"
    # only the published version is listed, also when it was retitled
    if published_dois(c) & bib_dois:
        return "skip", "preprint of a recorded paper"
    if norm(title) and norm(title) in bib_titles:
        block = bib_titles[norm(title)]
        if (c.get("type") or "") == "posted-content":
            return "skip", "preprint of a recorded paper"
        if is_placeholder(block):
            return "update", bib_key(block)
        return "skip", "already in the file under another DOI"
    if not any(ME.lower() == (a.get("family") or "").lower()
               for a in (c.get("author") or [])):
        return "skip", "no %s in the author list" % ME
    if CORRECTION.match(title):
        return "skip", "a correction, not a new publication"
    kind = c.get("type") or ""
    reason = abstract_reason(c)
    if reason and kind != "proceedings-article":
        return "skip", "conference abstract: " + reason
    if reason and kind == "proceedings-article":
        return "skip", "conference abstract: " + reason
    if kind == "posted-content":
        return "propose", "preprint -- check it is not a version of a recorded paper"
    return "propose", kind or "publication"


# ------------------------------------------------------------ bib drafting

def initials(given):
    return "".join(p[0].upper() for p in re.split(r"[\s.-]+", given or "") if p)


def author_field(c):
    names = []
    for a in c.get("author") or []:
        fam, giv = a.get("family"), a.get("given")
        part = a.get("dropping-particle") or a.get("non-dropping-particle")
        if not fam:
            if a.get("literal"):
                names.append("{%s}" % a["literal"])
            continue
        if part:
            fam = "%s %s" % (part, fam)
        names.append("%s, %s" % (fam, giv) if giv else "{%s}" % fam)
    return " and ".join(names)


def draft(c, verdict_note, key=None):
    doi = (c.get("DOI") or "").lower()
    parts = (c.get("issued", {}).get("date-parts") or [[None]])[0]
    year = parts[0] if parts else ""
    month = "%02d" % parts[1] if len(parts) > 1 and parts[1] else None
    fam = next((a.get("family") for a in (c.get("author") or []) if a.get("family")), "Anon")
    auto_key = "%s%s" % (re.sub(r"[^A-Za-z]", "", unicodedata.normalize("NFKD", fam)
                           .encode("ascii", "ignore").decode()), year)
    updating = key is not None   # completing an entry that already exists
    if updating:
        lines = ["@article{%s," % key,
                 "\t%% UPDATE %s" % verdict_note,
                 "\t% UPDATE keep the key, pubclass and keywords of the existing"
                 " entry; take the",
                 "\t% UPDATE published metadata below; drop pubstate and any"
                 " preprint-DOI annote"]
    else:
        key = auto_key
        lines = ["@article{%s," % key,
                 "\t%% TODO %s" % verdict_note,
                 "\t% TODO set pubclass, keywords, and group if this is software",
                 "\tpubclass     = {A1},"]
    lines += [
             "\ttitle        = {%s}," % re.sub(r"<[^>]+>", "", c.get("title") or ""),
             "\tauthor       = {%s}," % author_field(c)]
    if year:
        lines.append("\tyear         = %s," % year)
    if month:
        lines.append("\tmonth        = {%s}," % month)
    for bib_name, csl in (("journal", "container-title"), ("volume", "volume"),
                          ("number", "issue"), ("pages", "page")):
        v = c.get(csl)
        if v:
            lines.append("\t%-12s = {%s}," % (bib_name, v))
    if c.get("ISSN"):
        lines.append("\tissn         = {%s}," % c["ISSN"][0])
    lines.append("\tdoi          = {%s}," % doi)
    if updating:
        lines[-1] = lines[-1].rstrip(",")
    else:
        lines.append("\tkeywords     = {bioscience}")
    lines.append("}")
    return "\n".join(lines)


# ---------------------------------------------------- placeholder lookups

def resolve(d):
    """CSL-JSON for a DOI, with list-valued fields flattened; None if unknown."""
    body = fetch("https://doi.org/" + d, "application/vnd.citationstyles.csl+json")
    try:
        c = json.loads(body)
    except Exception:
        return None
    c.setdefault("DOI", d)
    for k in ("title", "container-title"):
        if isinstance(c.get(k), list):
            c[k] = c[k][0] if c[k] else ""
    return c


def published_version(block):
    """DOI of the published version of a placeholder entry, found on Crossref
    by exact (normalised) title with LL among the authors; None if none yet."""
    title = field(block, "title") or ""
    if not norm(title):
        return None
    own = (field(block, "doi") or "").strip().lower()
    url = ("https://api.crossref.org/works?rows=5&select=DOI,title,type,author"
           "&query.bibliographic=%s&query.author=%s"
           % (urllib.parse.quote(title), ME))
    try:
        items = json.loads(fetch(url))["message"]["items"]
    except Exception:
        return None
    for it in items:
        t = (it.get("title") or [""])[0]
        doi = (it.get("DOI") or "").lower()
        if (norm(t) == norm(title) and doi and doi != own
                and it.get("type") != "posted-content"
                and any(ME.lower() == (a.get("family") or "").lower()
                        for a in it.get("author") or [])):
            return doi
    return None


# -------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-b", "--bib", default=BIB)
    ap.add_argument("--orcid", default=ORCID)
    ap.add_argument("--no-orcid", action="store_true",
                    help="use only the DOIs given by --extra-dois")
    ap.add_argument("--extra-dois", metavar="FILE",
                    help="one DOI per line, e.g. harvested from email")
    ap.add_argument("--no-placeholders", action="store_true",
                    help="do not look up placeholder entries on Crossref")
    ap.add_argument("-o", "--output", help="write the drafts here")
    ap.add_argument("--updates", metavar="FILE",
                    help="write drafts that complete existing entries here")
    ap.add_argument("--duplicates", metavar="FILE",
                    help="write possible duplicates, for a decision, here")
    args = ap.parse_args()

    blocks = bib_entries(args.bib)
    bib_dois = {(field(b, "doi") or "").strip().lower() for b in blocks}
    bib_dois.discard("")
    bib_titles = {norm(field(b, "title")): b for b in blocks}
    bib_titles.pop("", None)

    dois = []
    if not args.no_orcid:
        works = json.loads(fetch("https://pub.orcid.org/v3.0/%s/works" % args.orcid,
                                 "application/json"))
        for w in works.get("group", []):
            for i in (w.get("external-ids", {}).get("external-id") or []):
                if i.get("external-id-type") == "doi":
                    dois.append(i["external-id-value"].strip().lower())
    if args.extra_dois:
        for line in open(args.extra_dois, encoding="utf-8"):
            d = re.sub(r"^https?://(dx\.)?doi\.org/", "", line.strip(), flags=re.I)
            if d.startswith("10."):
                dois.append(d.lower())

    # Placeholders: look for their published version by title, whatever
    # the other sources say.
    placeholders = [b for b in blocks if is_placeholder(b)]
    if not args.no_placeholders:
        for b in placeholders:
            d = published_version(b)
            if d:
                dois.append(d)
            time.sleep(0.15)

    seen, todo = set(), []
    for d in dois:
        if d not in seen and d not in bib_dois:
            seen.add(d)
            todo.append(d)
    sys.stderr.write("%d DOIs from the sources, %d not already recorded, "
                     "%d placeholder entries\n"
                     % (len(set(dois)), len(todo), len(placeholders)))

    declined = load_declined()
    proposed, updates, skipped = [], [], []
    for d in todo:
        c = resolve(d)
        if c is None:
            skipped.append((d, "", "could not be resolved"))
            continue
        verdict, reason = classify(c, bib_dois, bib_titles, declined)
        {"propose": proposed, "update": updates}.get(verdict, skipped).append(
            (d, c, reason))
        time.sleep(0.15)

    dups = possible_duplicates([bib_work(b) for b in blocks],
                               [csl_work(c) for _, c, _ in proposed],
                               load_distinct())
    # a preprint that may be a version of a recorded work waits for a decision
    matches = {}
    for _, a, b in dups:
        matches.setdefault(a["id"].lower(), []).append(b["id"])
    held = [x for x in proposed if x[1].get("type") == "posted-content"
            and (x[1].get("DOI") or "").lower() in matches]
    proposed = [x for x in proposed if x not in held]
    skipped += [(d, c, "possible preprint of "
                 + ", ".join(matches[(c.get("DOI") or "").lower()]))
                for d, c, _ in held]

    print("\n=== proposed (%d) ===" % len(proposed))
    for d, c, reason in sorted(proposed, key=lambda x: str(x[1].get("container-title"))):
        print("\n  %s  [%s]" % (d, reason))
        print("    %s" % (c.get("title") or "")[:88])
        print("    %s %s" % ((c.get("container-title") or "-")[:52],
                             (c.get("issued", {}).get("date-parts") or [[None]])[0]))

    print("\n=== updates to existing entries (%d) ===" % len(updates))
    for d, c, key in updates:
        print("\n  %s  -> complete %s" % (d, key))
        print("    %s" % (c.get("title") or "")[:88])
        print("    %s %s" % ((c.get("container-title") or "-")[:52],
                             (c.get("issued", {}).get("date-parts") or [[None]])[0]))

    dup_lines = []
    for r, a, b in dups:
        dup_lines.append("- `%s` and `%s` (title similarity %.2f)\n"
                         "    - %s\n    - %s"
                         % (a["id"], b["id"], r, a["title"], b["title"]))
    print("\n=== possible duplicates (%d) ===" % len(dups))
    for line in dup_lines:
        print("  " + line.replace("\n", "\n  "))

    print("\n=== skipped (%d) ===" % len(skipped))
    for d, c, reason in sorted(skipped, key=lambda x: x[2]):
        title = (c.get("title") if isinstance(c, dict) else "") or ""
        print("  %-34s %-46s %s" % (reason[:34], title[:46], d))

    print("\n=== placeholder entries, no published version found yet (%d) ==="
          % (len(placeholders) - len({k for _, _, k in updates})))
    done = {k for _, _, k in updates}
    for b in placeholders:
        if bib_key(b) not in done:
            print("  %-24s %-8s %s" % (bib_key(b),
                  (field(b, "pubstate") or field(b, "pubclass") or "").strip(),
                  (field(b, "title") or "")[:60]))

    stamp = time.strftime("%Y-%m-%d")
    if args.output and proposed:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write("%% Candidates for lahti.bib, drafted %s.\n"
                     "%% Review every TODO before moving an entry across.\n\n"
                     % stamp)
            for d, c, reason in proposed:
                fh.write(draft(c, reason) + "\n\n")
        sys.stderr.write("wrote %s\n" % args.output)
    if args.duplicates and dup_lines:
        with open(args.duplicates, "w", encoding="utf-8") as fh:
            fh.write("\n".join(dup_lines) + "\n")
        sys.stderr.write("wrote %s\n" % args.duplicates)
    if args.updates and updates:
        with open(args.updates, "w", encoding="utf-8") as fh:
            fh.write("%% Published versions of placeholder entries in lahti.bib,"
                     " drafted %s.\n%% Complete each existing entry in place"
                     " (same key); do not add a new one.\n\n" % stamp)
            for d, c, key in updates:
                fh.write(draft(c, "published version of %s" % key, key=key)
                         + "\n\n")
        sys.stderr.write("wrote %s\n" % args.updates)


if __name__ == "__main__":
    main()
