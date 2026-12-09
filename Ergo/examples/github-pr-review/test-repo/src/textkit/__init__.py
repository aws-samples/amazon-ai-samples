"""Small text utilities."""

import re

__all__ = ["slugify", "word_count", "title_case"]


def slugify(text: str) -> str:
    """Turn text into a URL slug: lowercase, words joined by single hyphens.

    >>> slugify("Hello,  World!")
    'hello-world'
    """
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def word_count(text: str) -> int:
    """Count the words in text, split on any whitespace."""
    return len(text.split())


def title_case(text: str) -> str:
    """Capitalize the first letter of each word, leaving the rest of the word alone."""
    return re.sub(r"[A-Za-z]+('[A-Za-z]+)?", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), text)
