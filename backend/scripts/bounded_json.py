"""Limit nesting in receipts, prompt events and recall rows before decoding."""

import json
from typing import TextIO


# Count open objects and arrays, including the outermost one. The standard
# decoder's recursion limit varies across Python versions.
MAX_DEPTH = 128


def loads(text: str) -> object:
    """Check depth in one pass and leave JSON syntax and values to json.loads."""
    depth = 0
    in_string = False
    chars = iter(text)
    for char in chars:
        if char == '"':
            in_string = not in_string
        elif in_string:
            if char == "\\":
                next(chars, None)  # Skip the escaped character, even a quote or backslash.
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError(f"JSON nesting exceeds {MAX_DEPTH} levels")
        elif char in "]}":
            depth -= 1
    return json.loads(text)


def load(stream: TextIO) -> object:
    return loads(stream.read())
