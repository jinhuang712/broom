"""A TOML file as nested dicts: `tomllib` where Python has it (3.11 on), else a small reader of the same shape.

The small reader covers what a Cargo.toml's dependency tables need and reads everything else past without keeping it:
tables (`[a.b]`, `[target.'cfg(unix)'.dev-dependencies]`, dotted and quoted keys), `key = value` pairs with dotted
keys, strings (basic, literal, and the triple-quoted kinds), inline tables and arrays, which may span lines. A number,
a date or a bool is kept only as a bool (`true`, `false`) or None. A string turns `\\"`, `\\\\`, `\\n` and `\\t` into the
character they stand for and keeps any other escape as written, which a crate name or a path never holds. An
array of tables (`[[bin]]`) is read past and left out. A file it can't read gives `{}`, as `tomllib` raising does.
"""

from __future__ import annotations

from typing import Dict, List

Table = Dict[str, object]  # what a TOML table parses to
END_OF_VALUE = ",]}#\n\r"  # what ends a bare value (a number, a date, a bool)
INLINE, ANY = " \t", " \t\r\n"  # what `skip` passes: spaces, or line breaks too
ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t"}


def load(text: str) -> Table:
    """`text` parsed as TOML, or `{}` when it isn't valid."""
    try:
        import tomllib  # Python 3.11 on
    except ImportError:
        return parse_subset(text)
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def parse_subset(text: str) -> Table:
    """`text` read by the small reader (what `load` falls back to), `{}` when it can't be read."""
    try:
        return Reader(text).document()
    except (ValueError, IndexError, TypeError):
        return {}


def descend(table: Table, keys: List[str]) -> Table:
    """The table `keys` lead to from `table`, each made when it is not there."""
    for key in keys:
        below = table.setdefault(key, {})
        if not isinstance(below, dict):
            raise ValueError(f"{key} is not a table")
        table = below
    return table


class Reader:
    """One pass over a TOML text, holding the place it has read to."""

    def __init__(self, text: str) -> None:
        self.s = text
        self.i = 0

    def document(self) -> Table:
        """The whole text as nested dicts."""
        root: Table = {}
        table = root
        while True:
            self.skip(ANY)
            if self.i >= len(self.s):
                return root
            if self.s[self.i] == "[":
                table = self.header(root)
            else:
                self.pair(table)

    def skip(self, blank: str) -> None:
        """Past comments and the characters `blank`."""
        while self.i < len(self.s):
            c = self.s[self.i]
            if c == "#":
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self.i += 1
            elif c in blank:
                self.i += 1
            else:
                return

    def header(self, root: Table) -> Table:
        """Read a `[table]` or `[[array]]` header; the table its pairs go to (a throwaway one for an array)."""
        array = self.s.startswith("[[", self.i)
        self.i += 2 if array else 1
        keys = self.keys()
        closing = "]]" if array else "]"
        if not self.s.startswith(closing, self.i):
            raise ValueError("a header is not closed")
        self.i += len(closing)
        return {} if array else descend(root, keys)

    def pair(self, table: Table) -> None:
        """Read `key = value` into `table`."""
        keys = self.keys()
        if self.s[self.i] != "=":
            raise ValueError("a key without a value")
        self.i += 1
        value = self.value()
        descend(table, keys[:-1])[keys[-1]] = value

    def keys(self) -> List[str]:
        """A dotted key: its parts, quoted or bare."""
        parts: List[str] = []
        while True:
            self.skip(INLINE)
            c = self.s[self.i]
            if c in "\"'":
                parts.append(self.string())
            else:
                start = self.i
                while self.i < len(self.s) and (self.s[self.i].isalnum() or self.s[self.i] in "-_"):
                    self.i += 1
                if start == self.i:
                    raise ValueError("a key is missing")
                parts.append(self.s[start:self.i])
            self.skip(INLINE)
            if self.s[self.i] != ".":
                return parts
            self.i += 1

    def value(self) -> object:
        """A value: a str, a dict, a list, a bool, or None for what the reader keeps no use of."""
        self.skip(INLINE)
        c = self.s[self.i]
        if c in "\"'":
            return self.string()
        if c == "{":
            return self.inline_table()
        if c == "[":
            return self.array()
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in END_OF_VALUE:
            self.i += 1
        word = self.s[start:self.i].strip()
        if not word:
            raise ValueError("a value is missing")
        return {"true": True, "false": False}.get(word)

    def string(self) -> str:
        """A quoted string, one line or triple-quoted, starting at its opening quote."""
        quote = self.s[self.i]
        triple = self.s.startswith(quote * 3, self.i)
        self.i += 3 if triple else 1
        out: List[str] = []
        while True:
            c = self.s[self.i]
            if triple and self.s.startswith(quote * 3, self.i):
                self.i += 3
                return "".join(out)
            if not triple and c == quote:
                self.i += 1
                return "".join(out)
            if not triple and c == "\n":
                raise ValueError("a string is not closed")
            self.i += 1
            if c == "\\" and quote == '"':
                out.append(ESCAPES.get(self.s[self.i], "\\" + self.s[self.i]))
                self.i += 1
            else:
                out.append(c)

    def inline_table(self) -> Table:
        """`{ key = value, ... }`, which may span lines."""
        self.i += 1
        table: Table = {}
        while True:
            self.skip(ANY)
            if self.s[self.i] == "}":
                self.i += 1
                return table
            self.pair(table)
            self.skip(ANY)
            if self.s[self.i] == ",":
                self.i += 1

    def array(self) -> List[object]:
        """`[ value, ... ]`, which may span lines."""
        self.i += 1
        items: List[object] = []
        while True:
            self.skip(ANY)
            if self.s[self.i] == "]":
                self.i += 1
                return items
            items.append(self.value())
            self.skip(ANY)
            if self.s[self.i] == ",":
                self.i += 1

