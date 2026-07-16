"""Cheap deterministic token estimator. We only need a stable upper-bound-ish
count to enforce the injection budget; ~4 chars/token is the standard rough
cut for English + numbers and errs slightly high on dense markdown."""


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4 + text.count("\n"))
