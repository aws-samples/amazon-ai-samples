from textkit import slugify, title_case, word_count


def test_slugify():
    assert slugify("Hello World") == "hello-world"
    assert slugify("Hello,  World!") == "hello-world"


def test_word_count():
    assert word_count("one two three") == 3
    assert word_count("") == 0
    assert word_count("one\ntwo") == 2


def test_title_case():
    assert title_case("hello world") == "Hello World"
    assert title_case("don't stop") == "Don't Stop"
