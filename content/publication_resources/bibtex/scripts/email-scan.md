# Detecting new publications from email

Run this alongside `publist_candidates.py`. ORCID is the better source and
needs no mailbox access, so start there; email earns its place by carrying
things ORCID cannot know yet — acceptances, submissions, and papers whose
DOI has not yet propagated.

This is a runbook rather than a script because reading a mailbox needs the
Gmail connector, not a shell. Give it to a scheduled agent, or follow it by
hand.

## 1. Search

Publisher article-status mail, which is where a real publication shows up:

    newer_than:90d ({from:elsevier.com OR from:nature.com OR from:springer.com
      OR from:wiley.com OR from:oup.com OR from:frontiersin.org
      OR from:mdpi.com OR from:biomedcentral.com OR from:plos.org
      OR from:biorxiv.org OR from:medrxiv.org}
      OR subject:{"share your article" "now published" "has been published"
                  "accepted for publication" "your article" proof})

Journal office mail, which catches a manuscript months earlier:

    newer_than:90d subject:{"receipt of new" "co-author" "manuscript"
                            "has been submitted" "decision"}

## 2. Keep and discard

Keep:

  - "Share your article [CLNESP_105108] published in Clinical Nutrition ESPEN"
    -- an Elsevier article ID; the DOI is 10.1016/j.<journal>.<year>.<id>
  - "now published", "has been published", "accepted for publication"
  - "Receipt of New Paper by <journal>" naming LL as co-author -- a
    SUBMISSION. Not published, so not an entry yet, but worth knowing: it
    becomes `pubstate = {submitted}` if you track those.

Discard, they carry no new work:

  - ResearchGate "someone just recommended your article" -- these are about
    papers you already have, and they are the bulk of the volume
  - Google Scholar citation alerts -- papers citing you, not by you
  - reviewer certificates, Scopus access, conference calls, marketing

## 3. Extract

Pull DOIs with `10\.\d{4,9}/[^\s<>")]+` from the body, strip trailing
punctuation, and lowercase. Where a publisher gives an article ID rather
than a DOI, resolve the title through Crossref instead:

    https://api.crossref.org/works?rows=3&query.bibliographic=<title>&query.author=Lahti

Write one DOI per line to `email-dois.txt`.

## 4. Hand over

    python3 publist_candidates.py --extra-dois email-dois.txt -o candidates.bib \
        --updates updates.bib

The same filters then apply: anything already in lahti.bib by DOI or title,
any conference abstract, any correction, and anything without LL in the
author list is dropped, with the reason printed. Once the peer-reviewed
version is in lahti.bib, its preprint is never proposed, even under a
different title: only the final published version is listed. Every other
preprint is screened against lahti.bib by co-authors and title; a possible
match is listed as a possible duplicate and not proposed until a person has
decided (same work: add its DOI to `declined.txt`; two works: `distinct`). One exception: when the
title matches a placeholder entry (in press, submitted, preprint, or a
peer-reviewed entry without a DOI), the published version is not dropped but
written to `updates.bib`, to complete that entry in place, with the same key.

Titles that are similar but not identical -- a manuscript retitled between
preprint and print, or a conference paper and its journal version -- are
listed as possible duplicates (`--duplicates duplicates.md`). They are never
merged automatically: a person decides "replace <old> <new>" (one work: the
old key takes the new metadata, the other entry goes) or "distinct <a> <b>"
(two works: the pair goes into `distinct.txt` and is not raised again).

## 5. Review

`candidates.bib` and `updates.bib` are drafts, never commits. An update keeps
the entry's key, type, pubclass and keywords and takes the published
metadata (authors, journal, volume, number, pages, month, doi); it drops
`pubstate` and any preprint-DOI `annote`. Every entry carries TODO lines
for the fields metadata cannot decide: `pubclass`, `keywords`, and `group`
for software. Move the entries you want into lahti.bib by hand, then run
`~/Seafile/Team/publication-list.sh` and push.
