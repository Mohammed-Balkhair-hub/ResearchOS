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

from core.llm_client import LLMClient, LLMContext, _Reply


class FakeLLM(LLMClient):
    calls: list[str]

    def __init__(self, db) -> None:
        super().__init__(db)
        self.calls = []

    def ready(self) -> bool:
        return True

    def _resolve(self, tier: str) -> tuple[str, str, str]:
        return "anthropic", f"fake-{tier}", "test-key"

    def model_for(self, tier: str) -> str:
        return f"fake-{tier}"

    async def _invoke(self, provider, model, key, tier, system, prompt, max_tokens, schema, purpose, ctx) -> _Reply:
        self._check_budget(ctx)
        self.calls.append(purpose)
        text = json.dumps(self._answer(schema.__name__ if schema else "", prompt, purpose)) if schema else "ok"
        reply = _Reply(text, len(prompt) // 4, len(text) // 4, model, cost_usd=0.0001)
        self._log(ctx, provider, model, tier, purpose, reply, cached=False, latency_ms=1)
        return reply

    async def stream(self, tier: str, prompt: str, *, system: str = "", purpose: str, ctx: LLMContext | None = None,
                     max_tokens: int = 8000) -> AsyncIterator[str]:
        self.calls.append(purpose)
        answer = (
            "**Synthetic answer** (stub model). The sources describe sparse dictionary methods [1] and their "
            "evaluation [2]. The reconstruction objective is $\\mathcal{L} = \\lVert x - \\hat{x} \\rVert_2^2 + "
            "\\lambda \\lVert f \\rVert_1$.\n\n| Aspect | Source |\n|---|---|\n| Method | [1] |\n| Evaluation | [2] |\n"
        )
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
        if schema == "LLMGapList":
            return {"gaps": [
                {"title": f"Synthetic gap {i + 1}", "description": "Stub description of what is missing.", "gap_type": t,
                 "evidence": [{"n": nums[0], "note": "stub"}, {"n": nums[min(1, len(nums) - 1)], "note": "stub"}],
                 "why_now": "Stub.", "proposed_approach": "Stub approach.", "first_experiment": "Stub experiment.",
                 "novelty": 4, "feasibility": 3, "impact": 4}
                for i, t in enumerate(["unexplored", "contradiction", "evaluation"])
            ]}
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
            return {"summary": "Stub: early results exist; several aspects remain open.",
                    "solved": [{"point": "Stub solved aspect.", "n": nums[0]}],
                    "open": [{"point": "Stub open aspect A.", "n": nums[min(1, len(nums) - 1)]}, {"point": "Stub open aspect B.", "n": 0}],
                    "crowded": False}
        if schema == "LLMClaims":
            m = re.search(r"Sub-problem: (.*?) —", prompt)
            name = m.group(1) if m else "sub-problem"
            def claim(kind: str) -> dict:
                return {"title": f"Synthetic gap ({kind.lower()}) in {name}",
                        "claim": f"No published method does the {kind} thing for {name} under realistic conditions.",
                        "why_it_matters": "Stub.", "gap_type": "unexplored",
                        "evidence": [{"n": nums[0], "note": "stub"}], "proposed_approach": "Stub approach.",
                        "first_experiment": "Stub experiment.", "kill_queries": ["sparse autoencoders interpretability", "dictionary learning features"],
                        "novelty": 4, "feasibility": 3, "impact": 4}
            return {"claims": [claim("NARROW"), claim("RULEOUT")]}
        if schema == "LLMVerification":
            m = re.search(r"<claim>(.*?)</claim>", prompt, re.S)
            text = m.group(1) if m else ""
            if "RULEOUT" in text:
                return {"verdict": "solved", "solver_n": nums[0], "findings": [{"n": nums[0], "relation": "solves", "note": "Stub: does exactly this."}],
                        "note": "Stub: result 1 already does this.", "residual_claim": "", "followup_queries": []}
            if "NARROW" in text:
                return {"verdict": "partially_solved", "solver_n": 0, "findings": [{"n": nums[0], "relation": "partial", "note": "Stub: covers the easy case."}],
                        "note": "Stub: the easy case is covered.",
                        "residual_claim": "No published method handles the hard case (narrowed) under realistic conditions.",
                        "followup_queries": ["autoencoders interpretability study"]}
            return {"verdict": "open", "solver_n": 0, "findings": [], "note": "Stub: nothing found does this.", "residual_claim": "", "followup_queries": []}
        if schema == "LLMQueries":
            return {"queries": ["sparse autoencoder evaluation", "dictionary learning features"]}
        if schema == "LLMNovelty":
            return {"verdict": "partially_addressed", "rationale": "Stub rationale.", "overlaps": [{"n": nums[0], "overlap": "stub overlap"}]}
        if schema == "LLMCritique":
            return {"verdict": "needs_work", "summary": "Stub review summary.", "novelty": 6, "feasibility": 7, "impact": 5,
                    "closest_prior_work": [{"n": nums[0], "overlap": "stub overlap"}], "fatal_flaws": [],
                    "weaknesses": [{"issue": "Stub weakness", "severity": "high", "mitigation": "Stub mitigation"}],
                    "reviewer_questions": ["Stub question?"], "strengthening_moves": ["Stub move"],
                    "kill_experiment": "Stub kill experiment.", "pivots": ["Stub pivot"]}
        if schema == "LLMGapImpact":
            return {"items": [{"gap_n": 1, "paper_n": 1, "relation": "partially", "note": "stub"}]}
        raise AssertionError(f"FakeLLM has no answer for schema {schema} ({purpose})")
