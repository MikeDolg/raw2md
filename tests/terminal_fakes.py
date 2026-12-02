"""A captured stream that passes for a terminal, and the screen it would show.

The progress block draws only on a terminal and redraws in place with cursor
codes, so a test reads the screen that the codes leave, not the raw text.
"""

from __future__ import annotations

import io
import re

# Cursor up, erase down, a color, a line break, a return, or plain text.
_PIECE = re.compile(r"\x1b\[(\d*)([AJ])|\x1b\[[\d;]*m|\r|\n|[^\x1b\r\n]+")


class FakeTerminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def screen(output: str) -> list[str]:
    """The lines that `output` leaves on a screen with no scrolling limit."""
    lines = [""]
    row = col = 0
    for match in _PIECE.finditer(output):
        piece = match.group(0)
        if piece == "\r":
            col = 0
        elif piece == "\n":
            row, col = row + 1, 0
            if row == len(lines):
                lines.append("")
        elif match.group(2) == "A":
            row = max(row - int(match.group(1) or 1), 0)
        elif match.group(2) == "J":
            lines[row] = lines[row][:col]
            del lines[row + 1 :]
        elif not piece.startswith("\x1b"):
            line = lines[row].ljust(col)
            lines[row] = line[:col] + piece + line[col + len(piece) :]
            col += len(piece)
    return lines
