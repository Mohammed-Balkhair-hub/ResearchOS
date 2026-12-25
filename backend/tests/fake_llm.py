"""A deterministic stand-in for the LLM client.

It answers every structured request with schema-valid, obviously synthetic content, so the
key-dependent pipeline stages (triage, labels, stance audit, matrix, chat, gaps, critique) can be
exercised end to end without an API key or any spend. Used by the tests and by
`backend/tests/stub_server.py`; never imported by the application itself.
"""

from __future__ import annotations

import json
import re
from typing import AsyncIterator

from core import query_builder, scope
from core.llm_client import LLMClient, LLMContext, _Reply


class FakeLLM(LLMClient):
    calls: list[str]

    def __init__(self, db) -> None:
        super().__init__(db)
        self.calls = []
        self.prompts: dict[str, str] = {}  # purpose → the last prompt sent for it
        self.scope_answer: dict | None = None  # a test's own reading of the direction, in place of the built-in one
        self.more_terms: list[dict] = []  # what the model says the papers found call each part
        self.judge_knows: dict[int, list[str]] = {}  # part number → words a real judge would recognise it by without being told

    def ready(self) -> bool:
        return True

    def _resolve(self, tier: str) -> tuple[str, str, str]:
        return "anthropic", f"fake-{tier}", "test-key"

    def model_for(self, tier: str) -> str:
        return f"fake-{tier}"

    async def _invoke(self, provider, model, key, tier, system, prompt, max_tokens, schema, purpose, ctx) -> _Reply:
        self._check_budget(ctx)
        self.calls.append(purpose)
        self.prompts[purpose] = prompt
        text = json.dumps(self._answer(schema.__name__ if schema else "", prompt, purpose)) if schema else "ok"
        reply = _Reply(text, len(prompt) // 4, len(text) // 4, model, cost_usd=0.0001)
        self._log(ctx, provider, model, tier, purpose, reply, cached=False, latency_ms=1)
        return reply

    async def text(self, tier: str, prompt: str, *, system: str = "", purpose: str, ctx: LLMContext | None = None,
                   max_tokens: int = 4000, cache: bool = True) -> str:
        self._check_budget(ctx)
        self.calls.append(purpose)
        answer = "**In one sentence** Stub notes.\n\n**Problem** Stub.\n\n**Key idea** Stub.\n\n**Limitations** Stub."
        self._log(ctx, "anthropic", f"fake-{tier}", tier, purpose, _Reply(answer, len(prompt) // 4, 40, f"fake-{tier}", 0.0001),
                  cached=False, latency_ms=1)
        return answer

    async def stream(self, tier: str, prompt: str, *, system: str = "", purpose: str, ctx: LLMContext | None = None,
                     max_tokens: int = 8000) -> AsyncIterator[str]:
        self.calls.append(purpose)
        answer = (
            "**Synthetic answer** (stub model). The sources describe sparse dictionary methods [1] and their "
            "evaluation [2]. The reconstruction objective is $\\mathcal{L} = \\lVert x - \\hat{x} \\rVert_2^2 + "
            "\\lambda \\lVert f \\rVert_1$.\n\n| Aspect | Source |\n|---|---|\n| Method | [1] |\n| Evaluation | [2] |\n"
        )
        if purpose == "reader_tutor":
            # Beside a paper the tutor points at pages, not at numbered sources.
            answer = ("**Synthetic answer** (stub model). The passage says a small dictionary is a prefix of a larger one (p. 2). "
                      "The limits are listed near the end (pp. 3-4). As background, $k$-sparse coding keeps the top $k$ activations.")
        for i in range(0, len(answer), 40):
            yield answer[i : i + 40]
        self._log(ctx, "anthropic", f"fake-{tier}", tier, purpose, _Reply(answer, len(prompt) // 4, len(answer) // 4, f"fake-{tier}", 0.0002),
                  cached=False, latency_ms=1)

    @staticmethod
    def _numbers(prompt: str) -> list[int]:
        return sorted({int(n) for n in re.findall(r"^\[(\d+)\] ", prompt, flags=re.M)})

    def _answer(self, schema: str, prompt: str, purpose: str) -> dict:
        nums = self._numbers(prompt) or [1]
        if schema == "LLMQueryPlan":
            base = re.search(r"<direction>(.*?)</direction>", prompt, re.S)
            words = (base.group(1) if base else "research topic").split()
            return {"queries": [" ".join(words[:6])], "scope_note": "synthetic"}
        if schema == "LLMScope":
            if self.scope_answer is not None:
                return self.scope_answer
            # One part per subject word: crude, but every word of the direction is kept, as a careful reading would.
            base = re.search(r"<direction>(.*?)</direction>", prompt, re.S)
            words = [w for w in query_builder.keywords(base.group(1) if base else "research topic")[0] if len(w) > 2][:4]
            return {"reading": "Synthetic reading of the direction.", "field_words": words[:1], "out_of_scope": [], "ambiguity": "", "angles": [],
                    "parts": [{"name": w, "words": [w], "terms": [w], "required": True} for w in words]}
        if schema == "LLMMoreTerms":
            return {"parts": self.more_terms}
        if schema == "LLMTriage" and "\nPart 1 (" in prompt:
            # Judge part by part from the text, the way the real prompt asks.
            parts = [(m.group(2) == "required", [t.strip() for t in m.group(3).split(";")])
                     for m in re.finditer(r"^Part (\d+) \((required|optional)\): .*?\. Also called: (.*)$", prompt, flags=re.M)]
            items = []
            for m in re.finditer(r"^\[(\d+)\] (.*?)(?=^\[\d+\] |\Z)", prompt, flags=re.M | re.S):
                about = [i + 1 for i, (_, terms) in enumerate(parts) if scope.mentions(m.group(2), terms + self.judge_knows.get(i + 1, []))]
                whole = all((i + 1) in about for i, (needed, _) in enumerate(parts) if needed)
                items.append({"n": int(m.group(1)), "score": 9 if whole else 4, "reason": "synthetic verdict", "parts": about})
            return {"items": items}
        if schema == "LLMTriage":
            return {"items": [{"n": n, "score": 9 - (n % 5), "reason": "synthetic relevance"} for n in nums]}
        if schema == "LLMClusterLabels":
            ids = [int(x) for x in re.findall(r"^Cluster (\d+) \(", prompt, flags=re.M)]
            return {"clusters": [{"id": i, "label": f"Synthetic Theme {i + 1}", "summary": "Stub summary of this cluster."} for i in ids]}
        if schema == "LLMStanceBatch":
            stances = ["supporting", "extending", "mentioning", "contrasting"]
            return {"items": [{"n": n, "stance": stances[n % 4], "confidence": 0.8, "rationale": "synthetic"} for n in nums]}
        if schema == "LLMMatrix":
            return {"problem": "Stub problem statement.", "method": "Stub method description.", "key_contribution": "Stub contribution.",
                    "datasets": ["StubSet-1"], "metrics": ["accuracy"], "baselines": ["baseline-A"], "results": "Stub: 91.2% vs 88.0%.",
                    "limitations": "Stub limitation.", "future_work": "Stub future work.", "code_url": ""}
        if schema == "LLMCustomAnswers":
            return {"answers": [{"key": k, "answer": "Stub answer."} for k in re.findall(r'- key "([^"]+)"', prompt)]}
        if schema == "LLMSubproblems":
            m = re.search(r"Research direction: (.*)", prompt)
            words = [w for w in re.findall(r"[a-z0-9\-]+", (m.group(1) if m else "research topic").lower()) if len(w) > 2][:6] or ["research", "topic"]
            thirds = [nums[0::3], nums[1::3], nums[2::3]]
            cores = [" ".join(words[:3]), " ".join(words[1:3]) or words[0], " ".join(words[:2])]
            return {"subproblems": [
                {"name": f"Synthetic Sub-Problem {i + 1}", "definition": "Stub definition of a technical sub-problem.",
                 "core_query": cores[i], "alt_queries": [" ".join(words[:2])], "paper_ns": thirds[i]}
                for i in range(3)
            ]}
        if schema == "LLMSubfieldAssessment":
            core = re.search(r"match “([^”]+)”", prompt)
            queries = [core.group(1) if core else "research topic", "dictionary learning features"]

            def words_of(n: int) -> str:
                """The first words the prompt shows for paper n, so the grounding check has something real to find."""
                shown = re.search(rf"^\[{n}\] .*\n\s+(?:Abstract|What it does \(abstract\)): (.{{30,70}})\b", prompt, flags=re.M)
                return shown.group(1) if shown else ""

            first, second, third = nums[0], nums[min(1, len(nums) - 1)], nums[min(2, len(nums) - 1)]
            return {"summary": "Stub: early results exist; several aspects remain open.",
                    "solved": [{"point": "Stub solved aspect, offline only.", "n": first}],
                    "open": [
                        # Two papers say it in their own words; a third is named with words it never wrote.
                        {"point": "Stub open aspect A.", "n": second, "basis": "limitation", "quote": words_of(second),
                         "also": [{"n": third, "quote": words_of(third)}, {"n": first, "quote": "words this paper never wrote"}],
                         "solved_k": 1, "differs": "Stub: the streaming case is not covered.", "check_queries": queries},
                        {"point": "Stub open aspect B.", "n": 0, "basis": "assumption", "quote": "", "check_queries": queries},
                        {"point": "Stub open aspect C, already solved elsewhere.", "n": second, "basis": "future_work", "quote": words_of(second), "check_queries": queries},
                        {"point": "Stub open aspect D, partially done by later work.", "n": 0, "basis": "unexplored", "quote": "", "check_queries": queries},
                        # Presented as a reported limitation, but the quoted words are not in the paper.
                        {"point": "Stub open aspect E.", "n": third, "basis": "limitation", "quote": "words that are not in the paper at all", "check_queries": queries},
                    ],
                    "crowded": False}
        if schema == "LLMDuplicates":
            return {"groups": []}  # the stub's points are all different; tests that merge supply their own answer
        if schema == "LLMPointCheck":
            claim = re.search(r"<claim>(.*?)</claim>", prompt, re.S)
            text = claim.group(1) if claim else ""
            if "already solved" in text:
                return {"verdict": "addressed", "solver_n": nums[0], "findings": [{"n": nums[0], "relation": "solves", "note": "Stub: does exactly this."}],
                        "residual": "", "note": "Stub: result 1 already does this.", "followup_query": ""}
            if "partially done" in text:
                return {"verdict": "partially_addressed", "solver_n": 0, "findings": [{"n": nums[0], "relation": "partial", "note": "Stub: covers half."}],
                        "residual": "Stub open aspect D, narrowed to the half that nobody has done.", "note": "Stub: half is done.", "followup_query": ""}
            return {"verdict": "open", "solver_n": 0, "findings": [], "residual": "", "note": "Stub: nothing found does this.", "followup_query": ""}
        if schema == "LLMPlainFrontier":
            # One listed gap gets no summary, as a real model sometimes skips one: the gap must still be shown.
            return {"about": "Stub: what this sub-problem is after.",
                    "gaps": [{"n": n, "title": f"Stub title {n}.", "plain": f"Stub: gap {n} in plain words."} for n in nums if "never summarised" not in prompt or n != 1]}
        if schema == "LLMFieldBrief":
            # One term that is in the material and one that is not: only the first may reach the reader.
            return {"goal": "Stub: what the field is after.", "approaches": ["Stub approach one.", "Stub approach two."], "settled": "Stub: what is settled.",
                    "active": "Stub: where the activity is.",
                    "terms": [{"term": "Stub open aspect", "meaning": "Stub: a placeholder gap."}, {"term": "quantum annealing", "meaning": "Not in the scan."}]}
        if schema == "LLMGapAnalysis":
            # Two analogues: one whose keywords find the test corpus's other community, one that finds nothing.
            # One belief is empty, as a model sometimes returns: it must not become a spark.
            return {"root_cause": "Stub: the methods assume the input never changes.", "general_problem": "Stub: keeping a model current.",
                    "abstract_problem": "Stub: keep an estimate consistent while its inputs change.", "dissolve": "Stub: what if nothing had to be stored?",
                    "beliefs": [{"belief": "Stub belief: the input never changes.", "held_by": "K1", "if_false": "Stub: updates become free."}, {"belief": " "}],
                    "analogues": [
                        {"field": "control theory", "problem": "Stub: tracking a drifting state.", "mechanism": "Stub: a recursive filter.",
                         "why_same": "Stub: both track a moving target.", "query": "circuit discovery attribution"},
                        {"field": "statistics", "problem": "Stub: deciding when data has changed.", "mechanism": "Stub: sequential testing.",
                         "why_same": "Stub: both decide under drift.", "query": "zzz nothing matches this"}]}
        if schema == "LLMIdeas":
            gaps = [int(n) for n in re.findall(r"^\[G(\d+)\] ", prompt, flags=re.M)] or [1]
            angle = (re.findall(r"^\[(A\d+)\] ", prompt, flags=re.M) or ["A1"])[0]
            outside = (re.findall(r"^\[(X\d+)\] ", prompt, flags=re.M) or re.findall(r"^\[(M\d+)\] ", prompt, flags=re.M) or ["S1"])[0]

            def idea(title, pitch, **more):
                return {"title": title, "insight": "Stub: the field stores what it could recompute.", "pitch": pitch, "gap_n": gaps[0],
                        "mechanism": "Stub: build it this way.", "why_it_could_work": "Stub: because of [K1].",
                        "why_not_done": "Stub: nobody tried.", "experiment": "Stub: laptop check." if "NO GPU" in prompt else "Stub: StubSet-1, baseline-A, accuracy.",
                        "risk": "Stub: it may not converge.", "kill": "Stub: no gain over baseline-A.", "queries": ["sparse autoencoders features", "dictionary learning features"], **more}

            # Each route answers with its own move. Between them: one clean idea, one that gets revised, one a paper
            # already does, one that is only an audit, one that is partly done and cannot be repaired, one with a fatal
            # flaw, and the first idea again in other words.
            if "MAKE THE GAP DISAPPEAR" in prompt:
                return {"ideas": [idea("Stub idea: a fresh mechanism", "Stub: does what the closest work cannot.", rests_on=["B1", angle, "Z9"])]}
            if "DROP A BELIEF" in prompt:
                return {"ideas": [idea("Stub idea that only audits", "Stub: measures how often methods fail.", why_it_could_work="Stub: [T1] shows the disagreement.")]}
            if "CARRY A MECHANISM OVER" in prompt:
                return {"ideas": [
                    idea("Stub idea ported from outside", "Stub: borrows a classic step.", correspondence="Stub: their state becomes our scene.",
                         why_it_could_work=f"Stub: the structure matches [{outside}].", rests_on=f"[{outside}]"),
                    idea("Stub idea that is already done", "Stub: repeats existing work.", gap_n=gaps[-1], queries=["sparse autoencoders features"])]}
            if "COLLAPSE A TRADE-OFF" in prompt:
                return {"ideas": [idea("Stub idea that is partly done", "Stub: extends a published half.", gap_n=99, queries=[])]}
            return {"ideas": [idea("Stub idea with a fatal flaw", "Stub: cannot work.", claim="Stub: the bound holds for all inputs."),
                              idea("A mechanism fresh: stub idea", "Stub: the first idea again in other words.")]}
        if schema == "LLMIdeaCheck":
            idea = re.search(r"<idea>(.*?)</idea>", prompt, re.S)
            text = idea.group(1) if idea else ""
            if "already done" in text:
                return {"verdict": "done", "solver_n": nums[0], "findings": [{"n": nums[0], "relation": "same", "note": "Stub: this paper does it."}],
                        "difference": "", "note": "Stub: result 1 already does this."}
            if "partly done" in text:
                return {"verdict": "partly_done", "solver_n": 0, "findings": [{"n": nums[0], "relation": "partial", "note": "Stub: covers half."}],
                        "difference": "Stub: the other half is new.", "note": "Stub: half exists."}
            return {"verdict": "novel", "solver_n": 0, "findings": [], "difference": "", "note": "Stub: nothing found does this."}
        if schema == "LLMIdeaPanel":
            titles = {int(n): title for n, title in re.findall(r"^\[(\d+)\] (.*?) \(route: ", prompt, flags=re.M)}
            reviews = []
            for n, title in titles.items():
                if "only audits" in title:
                    reviews.append({"n": n, "constructive": False, "objection": "Stub: it proposes no method.", "severity": "minor"})
                elif "fatal flaw" in title:
                    reviews.append({"n": n, "objection": "Stub: the mechanism cannot work.", "severity": "Fatal", "novelty": 9})
                elif "ported" in title:
                    reviews.append({"n": n, "objection": "Stub: the borrowed step is unstable here.", "objection_kind": "Soundness", "severity": "serious",
                                    "fix": "Stub: constrain it.", "novelty": 5, "soundness": 2, "significance": 4, "simplicity": 4})
                elif "partly done" in title:
                    # A serious objection about novelty, on a patch: it is not revised, it keeps the objection.
                    reviews.append({"n": n, "objection": "Stub: this is the baseline with a gate added.", "objection_kind": "novelty", "severity": "serious",
                                    "patch": True, "trivial_baseline": "Stub: nearest neighbour."})
                else:
                    reviews.append({"n": n, "objection": "Stub: needs one more ablation.", "severity": "minor", "novelty": 4, "soundness": 4, "significance": 3})
            # Best first: the ported idea, then the rest in reverse order of proposal. One candidate is left out of the ranking.
            first = [n for n, t in titles.items() if "ported" in t]
            rest = [n for n in sorted(titles, reverse=True) if n not in first]
            return {"reviews": reviews, "ranking": first + rest[:-1]}
        if schema == "LLMIdeaRevision":
            block = prompt.split("A tough reviewer's strongest objection")[0].split("An idea proposed for the target gap:")[-1]
            if "ported" in block:
                return {"repaired": True, "change": "Stub: constrained the borrowed step.",
                        "idea": {"title": "Stub idea ported from outside, repaired", "pitch": "Stub: borrows a classic step, constrained.", "gap_n": 1,
                                 "mechanism": "Stub: the constrained version.", "correspondence": "Stub: their state becomes our scene.",
                                 "why_it_could_work": "Stub: the structure matches [K1].", "why_not_done": "Stub.", "experiment": "Stub.", "risk": "Stub.",
                                 "kill": "Stub.", "rests_on": ["K1"], "queries": ["sparse autoencoders features"]}}
            return {"repaired": False, "change": "", "idea": None}
        if schema == "LLMReadingGuide":
            # Quotations lifted from the pages shown, one per kind, plus two that must be thrown away:
            # one that is not in the paper at all and one that repeats a passage already marked.
            pages = [(int(n), body.split()) for n, body in re.findall(r"=== Page (\d+) ===\n(.*?)(?=\n\n=== Page|\n</paper>)", prompt, flags=re.S)]
            kinds = ["problem", "claim", "result", "conclusion", "method", "definition", "setup", "evidence", "figure",
                     "assumption", "limitation", "weak_point", "open_question"]
            marks, cursor = [], {}
            for i, kind in enumerate(kinds):
                n, words = pages[i % len(pages)]
                start = cursor.get(n, 0)
                cursor[n] = start + 14
                # A model reads "repre- sentation" and writes "representation", and is often a page off.
                quote = " ".join(words[start:start + 12]).replace("- ", "")
                marks.append({"kind": kind, "page": n + (1 if i == 2 else 0), "quote": quote, "note": f"Stub: why this {kind} matters."})
            marks.append({"kind": "claim", "page": 1, "quote": "a sentence the authors never wrote anywhere in this particular paper at all", "note": "Stub."})
            marks.append({"kind": "limitation", "page": marks[0]["page"], "quote": marks[0]["quote"], "note": "Stub: a repeat."})
            marks.append({"kind": "a kind that does not exist", "page": 1, "quote": marks[1]["quote"], "note": "Stub."})
            return {"category": "Stub: a method paper.", "context": "Stub: builds on dictionary learning.", "contributions": ["Stub contribution."],
                    "correctness": "Stub: the assumptions look reasonable.", "clarity": "Stub: clearly written.", "marks": marks,
                    "check_1": ["Stub: what problem does it address?"], "check_2": ["Stub: how does the method work?"],
                    "check_3": ["Stub: what does it assume?"]}
        if schema == "LLMReadingPlan":
            # A deliberately uneven plan: the size follows the candidates, not a fixed number.
            stages = ["foundations", "core", "core", "frontier", "frontier", "evaluation", "context"]
            chosen = nums[: max(3, (len(nums) * 2) // 3)]
            return {"items": [{"n": n, "stage": stages[i % len(stages)], "depth": "deep" if i < 2 else "read",
                               "why": f"Stub reason {n}.", "look_for": "Stub: what to watch for."} for i, n in enumerate(chosen)],
                    "rationale": f"Stub: {len(chosen)} papers cover this niche.", "not_covered": "Stub: nothing on hardware."}
        if schema == "LLMStudyImpact":
            return {"items": [{"study_n": 1, "paper_n": 1, "relevant": True, "note": "Stub: bears on the gap."}]}
        if schema == "LLMWatch":
            # The test corpus says what each new paper does; anything else is worth a read at most twice.
            items, plain = [], 0
            for n, block in re.findall(r"^\[(\d+)\] (.*\n.*)", prompt, flags=re.M):
                if "closes this gap" in block:
                    items.append({"n": int(n), "relation": "solves", "note": "Stub: does what the gap says is missing."})
                elif "part of this gap" in block:
                    items.append({"n": int(n), "relation": "narrows", "note": "Stub: does the offline half; streaming is still open."})
                elif "unrelated field" in block:
                    items.append({"n": int(n), "relation": "unrelated", "note": ""})
                elif plain < 2:
                    plain += 1
                    items.append({"n": int(n), "relation": "relevant", "note": "Stub: a new method aimed at the same goal."})
            return {"items": items, "summary": f"Stub: {len(items)} of {len(nums)} new papers matter."}
        if schema == "LLMQueries":
            gap = re.search(r"<gap>(.*?)</gap>", prompt, re.S)
            if gap:  # study planning: stay on the reader's topic so live runs with the stub are meaningful
                words = [w for w in re.findall(r"[a-z0-9\-]+", gap.group(1).lower()) if len(w) > 3][:8] or ["research"]
                return {"queries": [" ".join(words[:4]), " ".join(words[2:6]) or words[0]]}
            return {"queries": ["sparse autoencoder evaluation", "dictionary learning features"]}
        if schema == "LLMCritique":
            return {"verdict": "needs_work", "summary": "Stub review summary.", "novelty": 6, "feasibility": 7, "impact": 5,
                    "closest_prior_work": [{"n": nums[0], "overlap": "stub overlap"}], "fatal_flaws": [],
                    "weaknesses": [{"issue": "Stub weakness", "severity": "high", "mitigation": "Stub mitigation"}],
                    "reviewer_questions": ["Stub question?"], "strengthening_moves": ["Stub move"],
                    "kill_experiment": "Stub kill experiment.", "pivots": ["Stub pivot"]}
        raise AssertionError(f"FakeLLM has no answer for schema {schema} ({purpose})")
