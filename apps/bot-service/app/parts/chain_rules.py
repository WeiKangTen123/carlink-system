"""The price book's family rules (parts/history._FAMILY_RULES), searched
in one pass over the text.

A rule like "front\\b.*(\\barch\\b.*\\b(garnish|...)|mud ?flap)" makes
Python's re try every "front" and, from each, every "arch" -- quadratic
or worse on a long text. Telegram words reach these rules
(conversation/flow._named_any, F6), and one 4,000-character message of
"front arch front arch ..." took about 5 s per part checked; re holds the
GIL, so the whole bot stalled. compile_rule gives the same answer as
re.search -- the same match or none, at the same start and end -- in
linear time.

How: "." never matches a newline and no piece of these rules can, so a
match lies within one line. On a line, re.search's leftmost match of
"P0.*P1.* ... .*Tail" starts at the first P0 from which the rest can
follow, and ends where the tail ends at its rightmost place on the line
(each ".*" is greedy). Whether the rest can follow needs, right to left,
the rightmost place each piece can start with room for the pieces after
it: a few searches per line, never one per pair of words.

The grammar is these rules' own: alternatives ("|") of chains of plain
pieces joined by ".*"; only a chain's last piece may hold a ".*", inside
one group (the arch trim rules). Anything else is refused at import.
Each plain piece is assumed to match at most one way from a given start
(true of these rules: their words); scripts/test_family_rules_linear.py
checks the answers against re.search on thousands of wordings.
"""

from __future__ import annotations

import re

# A plain piece must never match a newline, nor depend on the text's ends
# beyond the line: no "\s" or other classes that hold one, no lone "."
# or "[^...]", no anchors, no look-arounds or inline flags.
_UNSAFE = re.compile(r"\\[sSWDnZA]|\[\^|\(\?[^:]|[\^$]")


def _scan(pattern: str):
    """Each character of the pattern with its group depth and whether it
    is outside a [...] class and not escaped: (index, char, depth, bare)."""
    depth = 0
    i = 0
    in_class = False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            yield i, ch, depth, False
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            yield i, ch, depth, False
        elif ch == "[":
            in_class = True
            if pattern[i + 1:i + 2] == "]":  # "[]...]": the "]" is a member
                i += 1
            yield i, ch, depth, False
        elif ch == "(":
            yield i, ch, depth, True
            depth += 1
        elif ch == ")":
            depth -= 1
            yield i, ch, depth, True
        else:
            yield i, ch, depth, True
        i += 1


def _split(pattern: str, sep: str) -> list[str]:
    """The pattern cut at each `sep` ("|" or ".*") outside every group."""
    parts, last = [], 0
    for i, ch, depth, bare in _scan(pattern):
        if bare and depth == 0 and i >= last and pattern.startswith(sep, i):
            parts.append(pattern[last:i])
            last = i + len(sep)
    parts.append(pattern[last:])
    return parts


def _has_dot(pattern: str) -> bool:
    return any(bare and ch == "." for _, ch, _, bare in _scan(pattern))


def _has_chain(pattern: str) -> bool:
    return any(bare and ch == "." and pattern.startswith(".*", i) for i, ch, _, bare in _scan(pattern))


def _whole_group(piece: str) -> str | None:
    """The inside of the one group that is the whole piece, or None."""
    if not (piece.startswith("(") and piece.endswith(")")):
        return None
    for i, ch, depth, bare in _scan(piece):
        if bare and ch == ")" and depth == 0:
            if i != len(piece) - 1:
                return None
    inner = piece[1:-1]
    return inner[2:] if inner.startswith("?:") else inner


class _Plain:
    """A piece with no ".*": re itself."""

    def __init__(self, pattern: str, flags: int):
        if _has_dot(pattern) or _UNSAFE.search(pattern):
            raise ValueError(f"chain_rules: a piece that may match a newline or an end: {pattern!r}")
        self.rx = re.compile(pattern, flags)

    def starts(self, text: str, lo: int, hi: int) -> list[tuple[int, int]]:
        """Every place in text[lo:hi] the piece matches from, with its end
        (each search from one past the last start: overlaps count)."""
        out = []
        m = self.rx.search(text, lo, hi)
        while m is not None:
            out.append((m.start(), m.end()))
            m = self.rx.search(text, m.start() + 1, hi)
        return out

    def rightmost(self, text: str, lo: int, hi: int):
        found = self.starts(text, lo, hi)
        return found[-1] if found else None

    def first(self, text: str, lo: int, hi: int):
        m = self.rx.search(text, lo, hi)
        return (m.start(), m.end()) if m else None

    def first_anywhere(self, text: str):
        m = self.rx.search(text)
        return (m.start(), m.end()) if m else None


class _Chain:
    """Pieces joined by ".*": plain ones, then the tail (any node)."""

    def __init__(self, pieces: list, tail):
        self.pieces = pieces
        self.tail = tail

    def _bound(self, text: str, lo: int, hi: int):
        """On the line text[lo:hi]: the rightmost place the first piece may
        end for the rest to follow, and the end of the whole match -- or
        None when nothing after the first piece can follow."""
        tail = self.tail.rightmost(text, lo, hi)
        if tail is None:
            return None
        bound, end = tail
        for piece in reversed(self.pieces[1:]):
            room = [start for start, stop in piece.starts(text, lo, hi) if stop <= bound]
            if not room:
                return None
            bound = room[-1]
        return bound, end

    def first(self, text: str, lo: int, hi: int):
        bound = self._bound(text, lo, hi)
        if bound is None:
            return None
        for start, stop in self.pieces[0].starts(text, lo, hi):
            if stop <= bound[0]:
                return start, bound[1]
        return None

    def rightmost(self, text: str, lo: int, hi: int):
        bound = self._bound(text, lo, hi)
        if bound is None:
            return None
        room = [start for start, stop in self.pieces[0].starts(text, lo, hi) if stop <= bound[0]]
        return (room[-1], bound[1]) if room else None

    def first_anywhere(self, text: str):
        """The first line holding a match, from the first piece's next place."""
        pos = 0
        size = len(text)
        while pos <= size:
            m = self.pieces[0].rx.search(text, pos)
            if m is None:
                return None
            line_start = text.rfind("\n", pos, m.start()) + 1 or pos
            line_end = text.find("\n", m.start())
            line_end = size if line_end < 0 else line_end
            hit = self.first(text, max(line_start, pos), line_end)
            if hit is not None:
                return hit
            pos = line_end + 1
        return None


class _Alt:
    """Alternatives: at a place, the first that matches from it."""

    def __init__(self, branches: list):
        self.branches = branches

    @staticmethod
    def _pick(found, rightmost: bool):
        best = None
        for hit in found:  # in the branches' order: a tie keeps the earlier
            if hit is not None and (best is None or (hit[0] > best[0] if rightmost else hit[0] < best[0])):
                best = hit
        return best

    def first(self, text: str, lo: int, hi: int):
        return self._pick((b.first(text, lo, hi) for b in self.branches), rightmost=False)

    def rightmost(self, text: str, lo: int, hi: int):
        return self._pick((b.rightmost(text, lo, hi) for b in self.branches), rightmost=True)

    def first_anywhere(self, text: str):
        return self._pick((b.first_anywhere(text) for b in self.branches), rightmost=False)


def _parse(pattern: str, flags: int):
    branches = _split(pattern, "|")
    if len(branches) > 1:
        return _Alt([_parse_branch(b, flags) for b in branches])
    return _parse_branch(pattern, flags)


def _parse_branch(branch: str, flags: int):
    pieces = _split(branch, ".*")
    nodes = []
    for n, piece in enumerate(pieces):
        if piece.startswith(("?", "+", "*", "{")) or not piece:
            raise ValueError(f"chain_rules: a lazy, possessive or empty \".*\" in {branch!r}")
        if not _has_chain(piece):
            nodes.append(_Plain(piece, flags))
            continue
        inner = _whole_group(piece)
        if inner is None or n != len(pieces) - 1:
            raise ValueError(f"chain_rules: a \".*\" outside the last piece's one group in {branch!r}")
        nodes.append(_parse(inner, flags))
    if len(nodes) == 1:
        return nodes[0]
    if not all(isinstance(node, _Plain) for node in nodes[:-1]):
        raise ValueError(f"chain_rules: a \".*\" inside a piece before the last in {branch!r}")
    return _Chain(nodes[:-1], nodes[-1])


class Hit:
    """What search found: re.Match's start(), end(), span() and group(0)."""

    __slots__ = ("string", "_start", "_end")

    def __init__(self, string: str, start: int, end: int):
        self.string, self._start, self._end = string, start, end

    def _whole(self, group) -> None:
        if group != 0:
            raise IndexError("chain_rules: only the whole match (group 0)")

    def start(self, group=0) -> int:
        self._whole(group)
        return self._start

    def end(self, group=0) -> int:
        self._whole(group)
        return self._end

    def span(self, group=0) -> tuple[int, int]:
        self._whole(group)
        return self._start, self._end

    def group(self, group=0) -> str:
        self._whole(group)
        return self.string[self._start:self._end]

    def __repr__(self) -> str:
        return f"<chain_rules.Hit span={self.span()!r} match={self.group()!r}>"


class ChainRule:
    """A rule with ".*" (compile_rule): search(text) answers as
    re.search(pattern, text, flags) would, in one pass."""

    def __init__(self, pattern: str, flags: int = 0):
        self.pattern = pattern
        self.flags = flags
        self._node = _parse(pattern, flags)

    def search(self, string: str) -> Hit | None:
        hit = self._node.first_anywhere(string)
        return Hit(string, *hit) if hit is not None else None

    def __repr__(self) -> str:
        return f"chain_rules.ChainRule({self.pattern!r})"


def compile_rule(pattern: str, flags: int = 0):
    """re.compile(pattern, flags) for a rule with no ".*"; a ChainRule
    (same answers, linear time) for one with."""
    if not _has_chain(pattern):
        return re.compile(pattern, flags)
    return ChainRule(pattern, flags)
