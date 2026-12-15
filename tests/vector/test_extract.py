"""The extractor port: bounds, refusals and the plain-text extractor."""

import pytest
from batten.vector import (
    ExtractLimits,
    Locator,
    Passage,
    PlainText,
    VectorError,
    extract_passages,
)


class Fixed:
    media_types = frozenset({"application/pdf"})

    def __init__(self, *passages, error=None):
        self.passages, self.error = passages, error

    async def extract(self, data, media_type, limits):
        if self.error:
            raise self.error
        return self.passages


def page(number, text="words"):
    return Passage(text, Locator("page", number, number))


async def test_plain_text_is_packed_into_passages_that_point_into_the_text():
    text = "﻿First para.\n\nSecond para.\n\n" + "long words here " * 20 + "\n\n  End."
    body = text.removeprefix("﻿")
    got = await extract_passages(
        PlainText(60), text.encode(), "Text/Markdown; charset=utf-8"
    )
    assert got[0].text == "First para.\n\nSecond para."
    assert all(body[p.locator.start : p.locator.end] == p.text for p in got)
    assert all(0 < len(p.text) <= 60 for p in got)
    assert " ".join(p.text for p in got).split() == body.split()  # nothing lost


@pytest.mark.parametrize("data", [b"", b" \n\n \n"])
async def test_an_empty_document_has_no_passages(data):
    assert await extract_passages(PlainText(), data, "text/plain") == ()


async def test_a_word_longer_than_a_passage_is_cut():
    got = await extract_passages(PlainText(4), b"abcdefghij", "text/plain")
    assert [p.text for p in got] == ["abcd", "efgh", "ij"]


@pytest.mark.parametrize(
    ("data", "kind", "limits", "code"),
    [
        (b"x", "application/pdf", ExtractLimits(), "unsupported_media_type"),
        (b"\xff\xfe", "text/plain", ExtractLimits(), "unreadable"),
        (b"a\x00b", "text/plain", ExtractLimits(), "unreadable"),
        (b"four", "text/plain", ExtractLimits(max_bytes=3), "limit_exceeded"),
        (
            b"a b c d",
            "text/plain",
            ExtractLimits(max_passages=2, max_chars=2),
            "limit_exceeded",
        ),
    ],
)
async def test_plain_text_refusals(data, kind, limits, code):
    with pytest.raises(VectorError, match=code):
        await extract_passages(PlainText(), data, kind, limits)


async def test_pages_from_another_extractor_are_checked():
    kind = "application/pdf"
    good = (page(1), page(1), page(3))
    assert await extract_passages(Fixed(*good), b"", kind) == good
    for bad in (
        (page(2), page(1)),
        (page(0),),
        (page(1, " "),),
        (page(1), Passage("x", Locator("offset", 1, 2))),
    ):
        with pytest.raises(VectorError, match="unreadable"):
            await extract_passages(Fixed(*bad), b"", kind)
    with pytest.raises(VectorError, match="limit_exceeded"):
        await extract_passages(Fixed(page(1, "x" * 8_001)), b"", kind)
    with pytest.raises(VectorError, match="unreadable") as caught:
        await extract_passages(Fixed(error=RuntimeError("secret")), b"", kind)
    assert "secret" not in repr(caught.value)
