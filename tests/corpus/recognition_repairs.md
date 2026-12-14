# Reader repairs

The section holds the legitimate form of shapes that a block reader can get
wrong: a formula with moduli over several lines, a number beside a formula, a
hyphen at a line end, and a word of Latin look-alike letters. A repair must
leave each of them as it is.

## Formulas

A system of two rows, each with a modulus bar, written over lines of its own:

$$\begin{array}{rl}
1.1. & y = \ln | x | + c \\
& = \ln | t | - c
\end{array}$$

A product in the head is not an equation number:

$$(2) x = y$$

A numbered list inside a formula is not an equation number:

$$2) \quad s = 1; \quad 3) \quad t = 2.$$

A bracketed mark at the end of a formula is set in math mode:

$$a = b. \tag*{\([\mathrm{See}\ 12.3_{a}]\)}$$

A number that the formula already carries as a tag stays in the tag:

$$F = m a \tag{4}$$

## Hyphens

A dangling half of two compounds has no joined form: the pre- and
post-processing steps run in sequence. The same holds for a chain, such as
a front- and rear-mounted seal.

A hyphen at the end of a line is a plain break when the next line opens in
lowercase and the joined word is not in the text, so a hand-
written label keeps its hyphen here.

## Look-alike letters

The English word He is Latin, and so is the code Ex that marks a zone. The
label Oa names a point on the drawing, and the abbreviation CP names a
profile. None of them is a Cyrillic word.

Не двигайте деталь. Не снимайте крышку.

He said that the cover stays on.
