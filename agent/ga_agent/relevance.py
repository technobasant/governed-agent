"""Relevance rule: is the finding an answer to the question that was asked?

Grounding proves every number came from a query. It cannot tell whether the query measured
the thing the question was about: an average of supplier lead times grounds perfectly as an
answer to "how long does delivery take".

R1 `unsupported_measure` closes that gap from the question's side. If the question asks for
a measure the warehouse does not hold (the catalog lists them, with the phrases that name
them) and the finding is answered, the answer is a proxy. Severity is "review": a valid
answer is never rejected here, a person looks.

The catalog is data the rule reads (`catalog/metrics.v1.yaml`), not prompt text; the model
is never shown it.
"""

from __future__ import annotations

from ga_agent.catalog import not_held_matches
from ga_agent.policy import Violation
from ga_core.models import Finding


def check_relevance(finding: Finding, question: str) -> list[Violation]:
    out: list[Violation] = []

    if finding.status == "answered":
        held_back = not_held_matches(question)
        if held_back:
            names = ", ".join(n.id for n in held_back)
            missing = " ".join(n.missing for n in held_back)
            out.append(
                Violation(
                    "unsupported_measure",
                    f"the question asks for {names}, which the warehouse does not hold "
                    f"({missing}); the answer is a proxy",
                    "review",
                )
            )
    return out
