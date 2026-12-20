"""Per-job context shared by every pipeline stage."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from .db import Database
from .llm_client import LLMClient, LLMContext

if TYPE_CHECKING:
    from .discovery import Sources


@dataclass
class RunContext:
    db: Database
    llm: LLMClient
    sources: "Sources"
    wid: str
    run_id: str
    kind: str
    emit: Callable[[dict], None]  # push an event to the workspace's subscribers
    set_progress: Callable[[str, float], None]
    stage: str = ""
    notes: dict = field(default_factory=dict)  # scratch space stages use to pass facts to the delta report

    @property
    def billing(self) -> LLMContext:
        return LLMContext(workspace_id=self.wid, run_id=self.run_id)

    def log(self, message: str, level: str = "info", stage: str | None = None) -> None:
        self.emit(self.db.add_event(self.wid, level, stage or self.stage, message))

    def progress(self, stage: str, fraction: float) -> None:
        self.stage = stage
        self.set_progress(stage, max(0.0, min(1.0, fraction)))
