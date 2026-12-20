"""Explicit topic hints only. Never infer a project from caller text."""
import re

WORD = re.compile(r"^(?:[A-Za-z]{2,24}|[\u3400-\u9fff]{2,12})$")


def request_terms(args):
    supplied = args.get("intent_terms", [])
    if (not isinstance(supplied, list) or len(supplied) > 8 or
            not all(isinstance(t, str) and WORD.fullmatch(t) for t in supplied)):
        raise ValueError("expected at most eight short topic words")
    return supplied
