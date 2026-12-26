from __future__ import annotations

import re

PREFIX = "user:"
LONGEST = 128
_SPACE = re.compile(r"[\s\x00-\x1f\x7f]")


def principal_problem(text: str) -> str | None:
    if not text.startswith(PREFIX):
        return f"must start with `{PREFIX}`, in lower case"
    if len(text) > LONGEST:
        return f"is longer than {LONGEST} characters"
    if len(text) == len(PREFIX):
        return "names nobody after `user:`"
    if _SPACE.search(text):
        return "contains white space or a control character"
    return None


def fold_principal(principal: str) -> str:
    return principal.casefold()
