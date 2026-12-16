"""Parse SEC submission rows and extract readable release blocks."""

import re
from datetime import datetime

from bs4 import BeautifulSoup

_DATE = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2},?\s+\d{4}"
)
_NUMBER = r"\d[\d,]*(?:\.\d+)?"


def _parse_date(text):
    try:
        return datetime.strptime(text.replace(",", ""), "%B %d %Y").date()
    except ValueError:
        return None


_BLOCK_TAGS = ("p", "div", "li", "h1", "h2", "h3", "h4")


def _filings(payload, as_of_date):
    keys = ("form", "filingDate", "accessionNumber", "items")
    for form, filed, accession, items in zip(*(payload.get(key, []) for key in keys), strict=False):
        if (
            filed <= as_of_date
            and form in {"8-K", "8-K/A"}
            and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
        ):
            relevant = set(re.findall(r"\d\.\d{2}", items))
            if relevant & {"2.02", "7.01"}:
                yield filed, accession, relevant

def _blocks(html):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["script", "style", "ix:header"]):
        tag.decompose()
    return [
        " ".join(tag.get_text(" ", strip=True).split())
        for tag in soup.find_all(_BLOCK_TAGS)
        if not tag.find(_BLOCK_TAGS)
    ]
