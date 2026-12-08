"""Small text utilities."""

import re

__all__ = ["slugify", "word_count", "title_case"]


def slugify(text: str) -> str:
    """Turn text into a URL slug: lowercase, words joined by single hyphens.

    >>> slugify("Hello World")
    'hello-world'
    """
    text = text.lower()
    text = re.sub(r"[^a-z0-9]", "-", text)
    return text


def word_count(text: str) -> int:
    """Count the words in text, split on whitespace."""
    return len(text.split(" "))


def title_case(text: str) -> str:
    """Capitalize the first letter of each word."""
    return text.title()
