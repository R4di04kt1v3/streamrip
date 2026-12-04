"""Conservative text comparison: the original stays, a comparable form is derived.

Nothing here rewrites metadata. A record keeps the server's or the service's
string; these functions produce a second form used only to decide whether two
strings are *plausibly* the same, and say which kind of difference a title
carries.

Rules, in order:

1. **NFKC.** Full-width Latin and half-width katakana fold to their canonical
   forms (a full-width "Live" folds to "Live"); CJK text is untouched.
2. **Quote and dash folding.** Curly quotes and typographic dashes become their
   ASCII forms.
3. **Case folding.** ``str.casefold()``, so ``ß``/``ss`` behave consistently.
4. **Punctuation to space**, except an apostrophe, which is dropped so ``don't``
   equals ``dont``. Letters, digits and **combining marks** are kept: in
   Japanese, が and か are different characters, and stripping a mark would claim
   they are the same. Nothing is transliterated or romanized.
5. **Whitespace collapsed.**

Version and edition qualifiers are *never* deleted from the comparison of two
recordings: they are read out of the title and compared separately, using
streamrip's own version detection (`client.audio_match.version_tags`) and its
edition recognition (`metadata.util.edition_of`). A live take, a remix and a
studio recording can therefore share a base title without being the same
recording — and a deluxe edition can differ from its original without being a
different work.
"""

import unicodedata

from ..client.audio_match import (
    _version,
    similarity,
    simplify_title,
    version_tags,
)
from ..metadata.util import edition_of

_FOLDS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u00b4": "'",
        "\u0060": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
    }
)


def fold(text: str | None) -> str:
    """The comparable form of a string: width, case and punctuation alike.

    Not a title matcher on its own, and not for display. Two strings with the
    same `fold` differ only in the ways this project is willing to ignore.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).translate(_FOLDS).casefold()
    characters: list[str] = []
    for character in text:
        if character == "'":
            continue  # so "don't" is "dont", not "don t"
        if (
            character.isalnum()
            or character.isspace()
            or unicodedata.category(character).startswith("M")
        ):
            characters.append(character)
            continue
        characters.append(" ")
    return " ".join("".join(characters).split())


def name_key(text: str | None) -> str:
    """An artist's comparable name. Aliases are compared as names of their own."""
    return fold(text)


def title_key(title: str | None) -> str:
    """The comparable form of a title's main part.

    Bracketed parts and " - Remastered 2011" style suffixes are streamrip's own
    `simplify_title`; they are left out here because the qualifiers they hold
    are compared separately (`recording_tags`, `edition`). A title that is only
    brackets keeps them, as `simplify_title` does.
    """
    return fold(simplify_title(title or "")) or fold(title)


def recording_tags(title: str | None) -> frozenset[str]:
    """The versions a title names, as streamrip reads them.

    ``{"live"}`` for "Song (Live)"; ``{"remix"}`` for "Song - Someone Remix".
    Reusing streamrip's table means a title is read the same way here as when a
    playlist transfer looks a track up.
    """
    return version_tags(title or "")


def title_qualifiers(title: str | None) -> str:
    """What `title_key` leaves out: the parts of a title that can name a version.

    Streamrip's own `_version` reads them — what is bracketed, and what follows
    " - " — so a title is read here exactly as the playlist matcher reads it.
    """
    return fold(_version(title or ""))


def qualifiers_clash(left: str | None, right: str | None) -> bool:
    """Whether two titles name two different versions of one recording.

    Only when *both* titles qualify themselves. "Song (Live)" next to "Song" may
    be one recording with the tag on one side only, but "(English Version)" and
    "(Japanese Version)" are two recordings, and so are "(Part 1)" and
    "(Part 2)": `title_key` drops both qualifiers, so without this they would be
    the same recording on the strength of a folded main title.

    Version words streamrip knows are compared as tags (`recording_tags`), which
    is a conflict of its own; this is what is left of the qualifier text.
    """
    theirs = title_qualifiers(left)
    ours = title_qualifiers(right)
    return bool(theirs and ours and theirs != ours)


def edition(title: str | None) -> str | None:
    """The edition a title names ("From Zero (Deluxe Edition)" is a Deluxe Edition)."""
    return edition_of(title or "")


def alike(left: str | None, right: str | None) -> float:
    """How alike two strings are, 0 to 1, through streamrip's own similarity.

    Used as *supporting* evidence only: nothing in this project is confirmed on
    a similarity score, which is why no score threshold from another project is
    carried over here.
    """
    return similarity(fold(left), fold(right))


def title_alike(left: str | None, right: str | None) -> float:
    """How alike two titles are, comparing the main parts too.

    "Song (Deluxe Edition)" and "Song" agree on their main part; comparing only
    the whole strings would miss it, and comparing only the main parts would
    lose the qualifiers, so the better of the two is taken.
    """
    return max(alike(left, right), similarity(title_key(left), title_key(right)))


def same_text(left: str | None, right: str | None) -> bool:
    """Whether two strings differ only in the ways `fold` ignores."""
    left_key, right_key = fold(left), fold(right)
    return bool(left_key) and left_key == right_key
