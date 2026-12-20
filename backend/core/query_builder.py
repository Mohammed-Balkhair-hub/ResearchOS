"""Turning a research direction written in plain language into queries scholarly search engines accept.

OpenAlex and arXiv match every word of a query literally, so a sentence such as

    "3d novel view sythesesi for example using 3dgs all recent techniques with all variatns and trade-offs"

returns nothing: one misspelling or one filler word is enough. This module does, without an LLM,
what a librarian would do with that sentence:

  1. keep the subject terms and drop request filler ("for example", "all recent techniques", …),
     including misspelled filler;
  2. correct misspelled subject terms against the vocabulary of the literature itself (the titles
     and abstracts a typo-tolerant first search brings back);
  3. propose complementary queries from the phrases that literature keeps using;
  4. score how well a paper matches the subject terms, so ranking does not rest on citation counts
     alone when no model is available to judge relevance.

Everything here is pure and offline; the network calls live in discovery.py.
"""

from __future__ import annotations

import difflib
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from .schemas import PaperRecord

_TOKEN = re.compile(r"[a-z0-9](?:[a-z0-9+\-./]*[a-z0-9+])?")

STOPWORDS = frozenset(
    """a an and are as at be been being but by can could did do does doing for from had has have having how i if in into is it
    its me my no nor not of on or our out over own so some such than that the their them then there these they this those
    through to too under until up us very was we were what when where which while who whom why will with within without
    would you your also am any both each few more most other same only just about above after again against below between
    during further here off once s t d ll re ve""".split()
)

# Request wording is removed in two passes, deliberately conservative: dropping a real subject term
# ("radiance *fields*", "domain adaptation", "neural architecture *search*") is worse than keeping filler.
#
# 1. Phrases that are unmistakably about the request itself.
_QUANT = r"(?:all|any|every|recent|latest|newest|new|modern|different|various|several|existing|current|main|best|common|popular|other|major|possible|known|available|its|their|the)"
_GENERIC_NOUN = r"(?:techniques?|methods?|methodolog(?:y|ies)|approach(?:es)?|algorithms?|variants?|variations?|versions?|papers?|works?|studies|models?|solutions?|ideas?)"
_REQUEST_PHRASES = re.compile(
    r"\b(?:"
    r"for example|for instance|such as|e\.g\.?|i\.e\.?|and so on|etc\.?|as well as|"
    r"state[- ]of[- ]the[- ]art|pros and cons|trade[- ]?offs?|advantages and disadvantages|strengths and weaknesses|"
    r"i(?: would|'d)? (?:want|need|like) (?:to (?:know|find|learn|understand|see|explore|study))?(?: about)?|"
    r"(?:find|show|give|tell|get) me|looking for|interested in|help me(?: (?:find|understand))?|"
    r"(?:a |an |the )?(?:survey|overview|review|summary|list|comparison) of|"
    r"(?:papers?|articles?|works?|research|literature|studies) (?:on|about|related to|regarding|in)|"
    rf"(?:with |and |of )?{_QUANT}(?:\s+(?:of\s+)?{_QUANT})*\s+{_GENERIC_NOUN}"
    r")\b",
    re.I,
)

# 2. Single words that are essentially never the subject of a research direction.
FILLER = frozenset(
    """example examples instance etc using used utilizing utilising including especially particularly mainly mostly
    specifically generally all every various several many multiple numerous different recent recently latest newest new
    newer modern emerging please want need technique techniques approach approaches tradeoff tradeoffs trade-off trade-offs
    pros cons advantages disadvantages comparison compare comparing versus vs best better good popular important related
    relevant regarding concerning""".split()
)
# Misspelled request wording ("variatns", "techniqes") is recognised only for words the literature
# itself never uses, so a real term such as "variational" is never mistaken for "variations".
_FUZZY_FILLER = sorted(
    {w for w in FILLER if len(w) >= 6}
    | set("techniques methods approaches algorithms variants variations versions papers tradeoffs limitations examples comparisons".split())
)


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


def _is_filler(token: str) -> bool:
    return token in STOPWORDS or token in FILLER


def looks_like_misspelled_filler(token: str) -> bool:
    return len(token) >= 6 and token.isalpha() and bool(difflib.get_close_matches(token, _FUZZY_FILLER, n=1, cutoff=0.84))


def keywords(direction: str) -> tuple[list[str], list[str]]:
    """Split a direction into (subject terms in order, the request wording that was dropped)."""
    text = (direction or "").lower()
    dropped: list[str] = []

    def strip(match: re.Match) -> str:
        phrase = re.sub(r"\s+", " ", match.group(0)).strip()
        if phrase and phrase not in dropped:
            dropped.append(phrase)
        return " "

    text = _REQUEST_PHRASES.sub(strip, text)
    kept: list[str] = []
    for token in tokenize(text):
        if len(token) < 2 and not token.isdigit():
            continue
        if _is_filler(token):
            if token not in STOPWORDS and token not in dropped:
                dropped.append(token)
        elif token not in kept:
            kept.append(token)
    if not kept:  # the whole sentence looked like request wording; keep anything that is not a stopword
        kept = list(dict.fromkeys(t for t in tokenize(direction) if t not in STOPWORDS and len(t) > 1))
        dropped = []
    return kept[:12], dropped


def vocabulary(records: list[PaperRecord]) -> Counter[str]:
    """Document frequency of every term across the titles and abstracts of `records`."""
    df: Counter[str] = Counter()
    for rec in records:
        df.update(set(tokenize(f"{rec.title} {rec.abstract}")))
    return df


@dataclass
class Interpretation:
    terms: list[str]  # corrected subject terms, in the user's order
    corrections: dict[str, str] = field(default_factory=dict)  # misspelling → correction
    unsupported: list[str] = field(default_factory=list)  # terms the literature never uses (kept, but relaxed first)
    phrases: list[str] = field(default_factory=list)  # complementary queries drawn from the literature
    dropped: list[str] = field(default_factory=list)  # request filler that was ignored

    @property
    def query(self) -> str:
        return " ".join(self.terms)

    @property
    def relaxed_query(self) -> str:
        """The query without the terms the literature does not know."""
        kept = [t for t in self.terms if t not in self.unsupported]
        return " ".join(kept if len(kept) >= 2 else self.terms)

    def describe(self) -> str:
        parts = [f"Searching for “{self.query}”"]
        if self.corrections:
            parts.append("corrected " + ", ".join(f"“{a}” → “{b}”" for a, b in self.corrections.items()))
        if self.dropped:
            parts.append("ignored request wording: " + ", ".join(self.dropped[:10]))
        if self.phrases:
            parts.append("also searching: " + " · ".join(self.phrases))
        return "; ".join(parts) + "."


def correct_terms(terms: list[str], vocab: Counter[str]) -> tuple[list[str], dict[str, str], list[str], list[str]]:
    """Fix misspellings using the literature's own vocabulary.

    A term the first-pass results never use is (a) dropped if it is misspelled request wording,
    (b) replaced by the closest term the literature does use when one is close enough, or otherwise
    (c) kept but reported as unsupported. Returns (terms, corrections, unsupported, dropped).
    """
    if not vocab:
        return terms, {}, [], []
    known = [w for w, n in vocab.items() if n >= 2 and len(w) >= 4 and w.isalpha()]
    out: list[str] = []
    corrections: dict[str, str] = {}
    unsupported: list[str] = []
    dropped: list[str] = []
    for term in terms:
        if vocab.get(term, 0) > 0:
            out.append(term)
            continue
        if looks_like_misspelled_filler(term):
            dropped.append(term)
            continue
        match: list[str] = []
        if len(term) >= 5 and term.isalpha():
            candidates = [w for w in known if w[0] == term[0] and abs(len(w) - len(term)) <= 2]
            match = difflib.get_close_matches(term, candidates, n=3, cutoff=0.76)
        if match:
            best = max(match, key=lambda w: (round(difflib.SequenceMatcher(None, term, w).ratio(), 2), vocab[w]))
            corrections[term] = best
            if best not in out:
                out.append(best)
        else:
            out.append(term)
            unsupported.append(term)
    if not out:
        return terms, {}, [], []
    return out, corrections, unsupported, dropped


def key_phrases(records: list[PaperRecord], limit: int = 2) -> list[str]:
    """The multi-word phrases the first-pass titles keep repeating, longest first, without overlaps."""
    if len(records) < 6:
        return []
    counts: Counter[tuple[str, ...]] = Counter()
    for rec in records:
        words = tokenize(rec.title)
        grams: set[tuple[str, ...]] = set()
        for n in (3, 2):
            for i in range(len(words) - n + 1):
                gram = tuple(words[i : i + n])
                if _is_filler(gram[0]) or _is_filler(gram[-1]) or any(len(w) < 2 for w in gram):
                    continue
                grams.add(gram)
        counts.update(grams)
    threshold = max(3, round(len(records) * 0.12))
    ranked = sorted((g for g, n in counts.items() if n >= threshold), key=lambda g: (counts[g], len(g)), reverse=True)
    chosen: list[tuple[str, ...]] = []
    for gram in ranked:
        # Prefer "3d gaussian splatting" over its own fragments "3d gaussian" / "gaussian splatting".
        longer = next((g for g in ranked if len(g) > len(gram) and set(gram) <= set(g) and counts[g] >= 0.7 * counts[gram]), None)
        if longer is not None:
            gram = longer
        if any(set(gram) <= set(c) or set(c) <= set(gram) for c in chosen):
            continue
        chosen.append(gram)
        if len(chosen) >= limit:
            break
    return [" ".join(g) for g in chosen]


def interpret(direction: str, first_pass: list[PaperRecord]) -> Interpretation:
    """Combine the steps above. `first_pass` is whatever a typo-tolerant (any-word) search returned."""
    terms, dropped = keywords(direction)
    corrected, corrections, unsupported, misspelled = correct_terms(terms, vocabulary(first_pass))
    phrases = [p for p in key_phrases(first_pass) if p != " ".join(corrected)]
    return Interpretation(corrected, corrections, unsupported, phrases, dropped + misspelled)


def lexical_relevance(queries: list[str], records: list[PaperRecord]) -> list[float]:
    """0..1 per record: how much of the subject vocabulary it uses, rare terms and title hits weighing most."""
    weights: dict[str, float] = {}
    for rank, query in enumerate(queries):
        for term in tokenize(query):
            if term not in STOPWORDS:
                weights[term] = max(weights.get(term, 0.0), 1.0 if rank == 0 else 0.6)
    if not weights or not records:
        return [0.0] * len(records)
    titles = [set(tokenize(r.title)) for r in records]
    bodies = [set(tokenize(r.abstract or r.tldr)) for r in records]
    n = len(records)
    idf = {t: math.log(1.0 + n / (1.0 + sum(1 for i in range(n) if t in titles[i] or t in bodies[i]))) + 0.2 for t in weights}
    total = sum(weights[t] * idf[t] for t in weights) or 1.0
    scores = []
    for title, body in zip(titles, bodies):
        hit = sum(weights[t] * idf[t] * (1.0 if t in title else 0.6 if t in body else 0.0) for t in weights)
        scores.append(min(1.0, hit / total))
    return scores
