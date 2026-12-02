"""Candidate model and provider interface.

Shared contract. FROZEN after the F1b contract fix: phase 2 workers must not edit this file.
A change goes through the conductor. Rule helpers belong in candidates/rules.py.
"""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel

from sqlprove.datasets import TableSchema
from sqlprove.metrics import PlanStats

STRATEGIES: tuple[str, ...] = (
    "explicit_projection",
    "partition_range",  # function/cast on a partition column becomes a range
    "derive_partition_filter",  # correlated-column filter -> partition filter
    "filter_pushdown",  # includes filters applied after GROUP BY or a window
    "decorrelate_subquery",
    "remove_redundant_distinct",
    "remove_redundant_order_by",
    "consolidate_scans",
    "use_compacted_table",
    "remove_cast_in_predicate",
    "approx_count_distinct",
    "llm",
)


class Candidate(BaseModel):
    sql: str
    strategy: str
    rationale: str
    source: Literal["rule", "llm"]


class CandidateProviderError(Exception):
    """A provider could not produce candidates (network, credentials or invalid JSON).

    The caller records the error and continues with the rule-based candidates only.
    """


class CandidateProvider(Protocol):
    def generate(
        self,
        sql: str,
        schema: dict[str, TableSchema],
        plan_stats: PlanStats | None,
        n: int,
    ) -> list[Candidate]:
        """Return up to `n` candidates for `sql`.

        Raises CandidateProviderError on network errors, credential errors or invalid JSON
        in the model answer. It does not return [] to hide those failures.
        """
        ...
