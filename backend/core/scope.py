"""Reading a research direction before searching for it.

A direction such as "diffusion models for crystal structure prediction" has parts: a method, an object,
a setting. A search that drops one of them returns a neighbouring field and nothing says so. This
module writes the reading down first:

  parts          each idea a paper must be about to belong, with the terms the literature uses for it
  out of scope   neighbouring topics that share words with the direction
  field words    the words that tie a paper to this field and not to all of science

Everything downstream works from that record. Queries are built so that every required part is in
every query. Each paper is judged part by part, so "about two of the three parts" is a different
answer from "on topic". The record is stored with the workspace and shown to the user, who is the
only one who can say whether the reading is the one they meant.

The model does the reading; the code checks it. A distinctive word of the direction that appears
in no part's terms was generalised away ("crystal structure" became "materials"), and gets a part of its own.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from . import query_builder
from .llm_client import LLMError
from .runtime import RunContext

MAX_PARTS = 4
MAX_TERMS = 8

# Words of a direction that name research activity, not a subject. Losing one from the reading is harmless.
_ACTIVITY = frozenset(
    """model models modeling modelling method methods approach approaches analysis study studies system systems framework
    frameworks learning based using novel new towards via survey review benchmark recent technique techniques application
    applications problem problems task tasks data deep neural network networks research design evaluation performance
    improved efficient robust""".split()
)


# Method words that many fields share. One of them cannot tie a paper to a field.
_METHOD = frozenset(
    """generative adversarial diffusion transformer transformers bayesian probabilistic stochastic statistical supervised
    unsupervised reinforcement optimization optimisation simulation inversion prediction classification segmentation
    detection estimation reconstruction regression clustering uncertainty machine artificial intelligence algorithm algorithms
    autoencoder autoencoders convolutional recurrent attention embedding embeddings inference training""".split()
)


class LLMPart(BaseModel):
    name: str = Field(description="2-4 words naming this part of the topic")
    words: list[str] = Field(default_factory=list, description="The words of the direction this part comes from, copied as written")
    terms: list[str] = Field(description="4-8 terms the literature uses for this part, as they appear in titles and abstracts: the "
                                         "usual term first, then synonyms, narrower terms and older names. One to three words each.")
    required: bool = Field(default=True, description="False only for a part that narrows or illustrates the topic without defining it")


class LLMScope(BaseModel):
    """How a research direction is read before it is searched."""

    reading: str = Field(description="One sentence: the topic as you read it, in plain words")
    parts: list[LLMPart] = Field(description="2-4 parts")
    out_of_scope: list[str] = Field(default_factory=list, description="Up to 4 neighbouring topics that share words with the direction but are not it, each in a few words")
    ambiguity: str = Field(default="", description="Empty, or one sentence: a word of the direction that could mean two things, and which reading you took")
    field_words: list[str] = Field(default_factory=list, description="2-4 single words that tie a paper to this field as opposed to all of science. Not method words that other fields share.")
    angles: list[str] = Field(default_factory=list, description="3-5 further keyword queries (3-7 words, no operators), each naming every required part")


class LLMPartTerms(BaseModel):
    n: int = Field(description="The part's number")
    terms: list[str] = Field(default_factory=list, description="Up to 5 further terms these papers use for this part that are not listed yet")


class LLMMoreTerms(BaseModel):
    parts: list[LLMPartTerms] = Field(default_factory=list)


def _clean(term: str) -> str:
    """A term as it can go into a query: lower case, no operators, no characters the engines read as syntax."""
    term = re.sub(r"[\"'()\[\]{}:,;|*?!<>=~^\\]+", " ", (term or "").lower())
    term = re.sub(r"\b(?:and|or|not)\b", " ", term)
    return re.sub(r"\s+", " ", term).strip(" -./")


def _stem(word: str) -> str:
    """Enough of a word to recognise its other forms, and no less: "model" must not match "modern"."""
    if len(word) <= 5:
        return word[:-1] if len(word) > 3 and word.endswith("s") else word
    return word[: max(5, len(word) - 3)]


def _pieces(text: str) -> list[str]:
    """Words of a text, with hyphenated compounds also split ("micro-structural" gives "micro" and "structural")."""
    out: list[str] = []
    for token in query_builder.tokenize(text):
        out.append(token)
        if "-" in token or "/" in token:
            out += [p for p in re.split(r"[-/]", token) if p]
    return out


def _same(a: str, b: str) -> bool:
    """Whether two words are forms of one word ("structural" and "structure", "models" and "model")."""
    return a == b or a.startswith(_stem(b)) or b.startswith(_stem(a))


def distinctive_words(direction: str) -> list[str]:
    """The words of a direction that carry its subject: not request wording, not activity words, not fragments."""
    subject, _ = query_builder.keywords(direction)
    out: list[str] = []
    for token in subject:
        for word in ([token] if "-" not in token and "/" not in token else re.split(r"[-/]", token)):
            if len(word) >= 5 and word.isalpha() and word not in _ACTIVITY and word not in query_builder.STOPWORDS and word not in out:
                out.append(word)
    return out


def mentions(text: str, terms: list[str]) -> bool:
    """Whether a text uses any of the terms. A phrase must appear with its words in order; word forms are tolerated."""
    words = _pieces(text)
    if not words:
        return False
    for term in terms:
        want = query_builder.tokenize(term)
        if not want:
            continue
        if len(want) == 1:
            if any(_same(w, want[0]) for w in words):
                return True
            continue
        for i in range(len(words) - len(want) + 1):
            if all(_same(words[i + j], want[j]) for j in range(len(want))):
                return True
    return False


def normalise(direction: str, raw: LLMScope) -> dict:
    """The model's reading as a stored record, with what the code had to add."""
    parts: list[dict] = []
    for part in raw.parts[:MAX_PARTS]:
        terms = list(dict.fromkeys(t for t in (_clean(t) for t in part.terms) if t and len(t) > 2 and len(t.split()) <= 4))[:MAX_TERMS]
        if not terms:
            continue
        parts.append({"name": re.sub(r"\s+", " ", part.name).strip()[:60] or terms[0], "words": [w.strip().lower() for w in part.words if w.strip()][:6],
                      "terms": terms, "required": bool(part.required), "restored": False})
    if parts and not any(p["required"] for p in parts):
        parts[0]["required"] = True

    # A distinctive word of the direction that no part's terms contain was read as something broader.
    restored: list[str] = []
    for word in distinctive_words(direction):
        if any(_same(word, piece) for p in parts for t in p["terms"] for piece in _pieces(t)):
            continue
        if any(_same(word, piece) for p in parts for piece in _pieces(p["name"])):
            # Named, but searched under other words only: search the word itself as well.
            owner = next(p for p in parts if any(_same(word, piece) for piece in _pieces(p["name"])))
            owner["terms"] = [word, *owner["terms"]][:MAX_TERMS]
            continue
        if len(parts) < MAX_PARTS + 1:
            parts.append({"name": word, "words": [word], "terms": [word], "required": True, "restored": True})
            restored.append(word)

    field_words = [w for w in dict.fromkeys(_clean(w) for w in raw.field_words) if w and " " not in w and len(w) > 2 and w not in _ACTIVITY and w not in _METHOD][:4]
    return {
        "reading": re.sub(r"\s+", " ", raw.reading).strip()[:400],
        "parts": parts,
        "out_of_scope": [re.sub(r"\s+", " ", o).strip()[:120] for o in raw.out_of_scope if o.strip()][:4],
        "ambiguity": re.sub(r"\s+", " ", raw.ambiguity).strip()[:300],
        "field_words": field_words,
        "angles": [q for q in (_clean(q) for q in raw.angles) if q][:5],
        "restored": restored,
    }


async def read(ctx: RunContext, direction: str, notes: str = "") -> dict | None:
    """Ask the model how it reads the direction. None without a model, or when the call fails."""
    if not ctx.llm.ready():
        return None
    base = re.sub(r"\s+", " ", direction).strip()
    try:
        raw = await ctx.llm.structured(
            "workhorse", LLMScope,
            "A researcher wants a literature map for this direction:\n"
            f"<direction>{base}</direction>\n"
            + (f"<notes>{notes.strip()}</notes>\n" if notes.strip() else "")
            + "\nBefore anything is searched, say how you read it.\n\n"
            "1. Split the direction into its parts (2 to 4). A part is one idea a paper must be about to belong to the topic: "
            "typically a method, the object it is applied to, and a setting or constraint. For 'diffusion models for protein "
            "structure prediction' the parts are diffusion models and protein structure prediction.\n"
            "2. Every subject word of the direction belongs to exactly one part. Do not fold a word into its neighbour and do "
            "not replace a specific word with a broader one: 'neuromorphic' is not 'neural', and a qualifier such as "
            "'structural', 'causal' or 'sparse-view' is a part or the core of one, never decoration. A compound such as "
            "'micro-structural' carries both of its words.\n"
            "3. Read each word as a specialist of that discipline would. If a word is a technical term there, use that sense and "
            "list the terms that sense goes by. If a word could reasonably mean two different things, take the specialist's "
            "reading and say so in `ambiguity`, naming the other reading.\n"
            "4. For each part list the terms the literature uses for it, as they appear in titles and abstracts. The first term "
            "is the usual one. Include the direction's own word, correctly spelled. Synonyms and narrower terms are what find "
            "the papers that phrase it differently, so do not stop at one.\n"
            "5. `required` is false only for a part that narrows or illustrates the topic without defining it, such as a named "
            "example system or an application mentioned in passing.\n"
            "6. `out_of_scope`: neighbouring topics that a keyword search for this direction would also return, and that the "
            "researcher did not ask for.\n"
            "7. `field_words`: single words that a paper of this field uses and a paper of another field would not.\n"
            "8. `angles`: further keyword queries. Each must name every required part with one of its terms."
            + ("\nThe notes say what the researcher wants in or out. They decide where the two disagree with your own reading." if notes.strip() else ""),
            system="You are an expert research librarian. You are careful about what a topic does and does not include.",
            purpose="scope_reading", ctx=ctx.billing, max_tokens=3000,
        )
    except LLMError as exc:
        ctx.log(f"The model could not read the direction into parts ({exc}); searching by its words instead.", "warn")
        return None
    scope = normalise(base, raw)
    if len(scope["parts"]) < 1:
        return None
    return scope


def required(scope: dict) -> list[dict]:
    return [p for p in scope.get("parts") or [] if p.get("required")]


def groups(scope: dict, per_part: int = 14, learned: bool = True) -> list[list[str]]:
    """One list of alternative terms per required part: a paper must use a term from each.

    `learned` adds the words taken from the papers found. They widen a search, which is what they are
    for. They are left out wherever the terms decide what belongs: a word that on-topic papers use
    ("stratigraphy") is not a word that only on-topic papers use."""
    return [(p["terms"] + (p.get("learned") or [] if learned else []))[:per_part] for p in required(scope) if p.get("terms")]


def parts_named(scope: dict, text: str) -> int:
    """How many of the required parts this text names, by the reading's own terms."""
    return sum(1 for p in required(scope) if mentions(text, p["terms"]))


def own_words(scope: dict, query: str) -> list[str]:
    """The words of a query that the reading's terms do not already cover: what makes a sub-problem
    this sub-problem, once the topic itself is taken as given."""
    covered = [piece for p in scope.get("parts") or [] for t in p["terms"] for piece in _pieces(t)]
    return [w for w in query_builder.tokenize(query) if w not in query_builder.STOPWORDS and not any(_same(w, c) for c in covered)]


def _covers(query: str, part: dict) -> bool:
    return mentions(query, part["terms"])


def queries(scope: dict, limit: int = 10) -> list[str]:
    """Keyword queries in which every required part is named, each with different terms for the parts.

    The engines match every word of a query, so a query that leaves a part out returns the neighbouring
    field. Rotating the terms is what finds the papers that phrase a part differently.
    """
    parts = required(scope)
    if not parts:
        return []
    out: list[str] = []
    longest = max(len(p["terms"]) for p in parts)
    for i in range(min(longest, 6)):
        # Short terms where several parts are combined: an eight-word query matches almost nothing.
        chosen = [p["terms"][i % len(p["terms"])] for p in parts]
        words = " ".join(chosen).split()
        if len(words) > 8:
            chosen = [min(p["terms"][: i + 1] or p["terms"][:1], key=lambda t: len(t.split())) for p in parts]
        out.append(" ".join(chosen))
    for angle in scope.get("angles") or []:
        missing = [p for p in parts if not _covers(angle, p)]
        repaired = " ".join([angle, *(min(p["terms"][:3], key=lambda t: len(t.split())) for p in missing)])
        if len(repaired.split()) <= 9:
            out.append(repaired)
    return list(dict.fromkeys(re.sub(r"\s+", " ", q).strip() for q in out if q.strip()))[:limit]


def boolean(term_groups: list[list[str]]) -> str:
    """The groups as one search expression: any term of a group, and every group."""
    return " AND ".join("(" + " OR ".join(f'"{t}"' if " " in t else t for t in group) + ")" for group in term_groups if group)


def describe(scope: dict) -> str:
    parts = "; ".join(f"{p['name']}{'' if p['required'] else ' (optional)'}" for p in scope["parts"])
    return f"Read as: {scope['reading']} Parts: {parts}."


def part_lines(scope: dict) -> str:
    """The parts as a model is shown them when it judges papers."""
    return "\n".join(
        f"Part {i + 1} ({'required' if p['required'] else 'optional'}): {p['name']}. Also called: {'; '.join(p['terms'][:8])}"
        for i, p in enumerate(scope["parts"])
    )


def lexical_share(scope: dict, texts: list[str]) -> list[dict]:
    """For each part, the share of these texts that use one of its terms."""
    total = max(1, len(texts))
    return [{"name": p["name"], "required": p["required"], "share": round(sum(1 for t in texts if mentions(t, p["terms"])) / total, 3)}
            for p in scope["parts"]]
