# Cleaning

Cleaning is the first stage after conversion, and it always runs. It repairs
the typical defects of the converters without an LLM. Therefore it runs on
every input, `md` included, and in every mode. The stage has no flag of its
own.

## How the stage edits the text

Cleaning repairs defects with deterministic rules. The same input gives the
same result, and a second cleaning pass changes nothing. A rule repairs a
defect only when the defect is unambiguous. An ambiguous defect stays in the
text and goes into the findings, which quality evaluation uses.

Constants in the code set the thresholds of the rules. A table under each group
of rules lists them. The module paths start at `src/raw2md/`.

## What cleaning repairs

### 1. Headings

| Defect | Before | After |
|---|---|---|
| Bold anywhere in a heading, and italics over the whole heading; italics over a part stay, because they can mark a variable | `## 2.3 **Load** Tables`, `## *2.3 Load Tables*` | `## 2.3 Load Tables` |
| A symbol before the number; `№` and `§` stay | `## ● 4 Maintenance` | `## 4 Maintenance` |
| A letter-spaced heading; repaired only when the word also occurs in the document without spaces | `## I n t r o d u c t i o n` | `## Introduction` |
| A numbered heading merged with a paragraph; the title is 60 characters at most, and each word starts with a capital letter | `### 3.1 Problem Statement. The pump runs…` | `### 3.1 Problem Statement`, with the paragraph on its own |
| A heading longer than 200 characters | `## <long line>` | the same line as a plain paragraph |
| A running head recognized as a heading: the number and the title repeat while the section is still open | a second `## 5.2 Filters` | deleted; a repeat without the number stays |
| The heading `Contents` repeated on each page of a table of contents, at any level; only a running head can stand between the copies, and a copy with more text after the word stays | `## Contents`, the rows, `#### CONTENTS.`, the rows | `## Contents`, with all the rows under it |
| A top level that `raw2md-engine` gives to a few headings in a larger type, deep in the document: 20 headings or more, and more than the level holds, come before the first one; the other levels move up by one | `## Preface`, `## Chapter 1`, …, `# 5 Mill Road` | `# Preface`, `# Chapter 1`, …, `# 5 Mill Road` |
| The level does not match the depth of the number | `## 4`, `## 4.1`, `#### 4.3.1` | `# 4`, `## 4.1`, `### 4.3.1` |
| Headings of one number form at different levels, or at the level of the section that holds them | `## 1 Intro`, `## (1) Scope`, `## (2) Terms`, `## 2 Methods` | `## 1 Intro`, `### (1) Scope`, `### (2) Terms`, `## 2 Methods` |
| A lost heading: a separate paragraph with a multi-level number that continues the numbering of the adjacent headings | `4.2 Valves` between `## 4.1` and `## 4.3` | `## 4.2 Valves` |
| An unnumbered heading at the level of its section or higher | `## Notes` under `## 4.1 Pumps` | `### Notes` |
| A heading series (`Chapter 1`, `Chapter 2`, and so on) or a heading with 3 copies or more at different levels | `## Chapter 1`, `### Chapter 2`, `## Chapter 3` | all at the level of the majority |
| A heading series that a table of contents repeats as headings: the copies right after the heading `Contents`, up to the first number that comes back, do not count in the majority; the series must also follow them in the body and repeat a number of the copies | `### CONTENTS.`, `#### CHAPTER I.`, …, `#### CHAPTER VII.`, then `### CHAPTER I.` with `#### GEARS.` under it | the chapters stay above their sections |
| A skipped level of the structure | `#`, then `###` | `#`, then `##` |
| A docx without heading styles: bold numbered paragraphs, when 3 numbers or more follow in sequence under a section number | `**1.1 Pumps**`, `**1.2 Valves**`, `**1.3 Seals**` | `## 1.1 Pumps`, and so on |
| A docx without heading styles: paragraphs in capital letters, when the document has 3 such paragraphs or more | `PUMPS` | `## PUMPS` |

The level rules change only the number of `#` signs in the markup. The text of
the heading does not change.

Cleaning takes the level of a heading from four sources. They are, from the
most reliable: the PDF bookmarks, the table of contents in the text, the
numbering, and the nesting of sections. A less reliable source does not
overwrite a level that a more reliable source set. Some sources and rules have
extra conditions:

- **PDF bookmarks** set the levels of the whole document when the text holds at
  least half of the bookmarks, and 3 at least.
- **Bookmarks that only label the pages** (`Page 1`, `Page 2`, and so on) do
  not count, and the PDF is treated as one without bookmarks. Such bookmarks
  meet three conditions. Their number is at least 90% of the number of pages.
  At most 10% of them have no digit. Without the digits, the different titles
  are at most 10% of the bookmarks. A presentation with a bookmark for each
  slide (`1 Intro`, `2 Goals`) keeps its bookmarks.
- **The table of contents in the text** counts only when the PDF has no
  bookmarks. At least half of its entries, and 3 at least, must also be
  headings in the text. Otherwise the numbering and the nesting set the
  levels. The lines of the table of contents stay in place. The table of
  contents can be a table or a nested list.
- **A table of contents written as a table.** The level of an entry is its
  dotted number (`6.1.3`). An entry without one takes the level of the table
  column where it starts.
- **A table of contents written as a nested list** (`- 1.1 Seals 6` under
  `- 1 Pumps 5`). The nesting gives the level of an entry. `raw2md-engine`
  [writes this form](reference.md#table-of-contents). Cleaning recognizes it
  by the page numbers at the ends of the entries:
  - At least 3 entries, and more than half of the entries, end with a page
    number, and these page numbers do not fall from one entry to the next.
  - At least two thirds of all the numbers at the ends keep this order. A
    number that breaks the order belongs to the title (`Chapter 7`).
  - A list that continues on the next page counts as one list. When a page
    starts inside a chapter, the dotted numbers of its entries put them at
    the correct level.
  - A list without nesting can set the levels only by the numbers of its
    entries.
- **A space inside the number of an entry** does not change the level: the
  tool reads `4. 2.1 Seal rings` as section `4.2.1`. The text of the entry
  stays as it is. A single number after the space can also be a part of the
  title, as in `4. 3 types of seals`. The tool joins it only in two cases:
  another entry continues the same number (`5. 1 Loads`, `5. 2 Stress`), or a
  heading in the text has the same words and the whole number
  (`## 5.1 Loads`). A digit before a letter is always a part of the title
  (`4. 3D printing`).
- **A column of page numbers before the titles** is not a level. The tool
  finds it by the page label of `keywords.yaml` in the header row
  (`| PAGE | CHAPTER VI. |`). Without the label, each cell of the column must
  hold a page number alone or a mark such as `-`. Also, no row with a number
  there may end on a page: in `| 1 | Pumps | 5 |`, the `1` numbers the
  chapter.
- **A cell with a section number alone before the title**
  (`| § 20. | Valves | 112 |`) puts the entry one level below the entries
  whose title starts in the same column. This works only when such a cell in
  the table of contents holds `§`. Without it, the cell can hold the number of
  a chapter (`| 1. | Pumps | 5 |`).
- **The form of a number** is the shape of the number before the title: a word
  with a dotted number (`Section 1.1:`), an arabic number in parentheses or
  before `)` or `、` (`(2)`, `2)`, `2、`), or a CJK number (`第一章`, `（一）`,
  `一、`). Headings of one form are peers. A form takes its level where its
  numbering starts at 1: one level under the nearest heading of another form
  above it. A number that continues the number of that heading (`2 Beta`, then
  `(3) Gamma`) puts the form beside it. A form needs 2 different numbers, and a
  caption word (`Figure 1.1:`) makes no form. The rule makes no new heading.
- **A docx without styles**: the rules in the last two rows of the table work
  only on a `docx` or `md` input. The document must also have no heading at
  all.

| Threshold | Constant | Module |
|---|---|---|
| 1 occurrence: the word of a letter-spaced heading occurs in the text without spaces | `_SPACED_TITLE_WITNESS_MIN` | `cleaning/headings.py` |
| 60 characters: the title of a merged heading | `_RUN_IN_TITLE_MAX_LENGTH` | `cleaning/headings.py` |
| 200 characters: the length of a heading | `_HEADING_MAX_LENGTH` | `cleaning/headings.py` |
| 20 headings: before the first heading of a top level in a larger type | `_STRAY_TOP_RUNG_MIN_LEAD` | `cleaning/headings.py` |
| 3 copies: a heading series | `_HEADING_CLASS_MIN_SIZE` | `cleaning/headings.py` |
| 3 copies: a repeated heading | `_REPEATED_TITLE_MIN_COPIES` | `cleaning/headings.py` |
| 2 different numbers: a number form | `_NUMBER_FORM_MIN_NUMBERS` | `cleaning/headings.py` |
| 3 numbers in sequence: a docx without styles | `_LADDER_MIN` | `cleaning/headings.py` |
| 3 paragraphs in capital letters: a docx without styles | `_CAPS_SEED_MIN` | `cleaning/headings.py` |
| half of the PDF bookmarks, or of the entries of the table of contents, among the headings | `_OUTLINE_SKELETON_MIN_SHARE` | `cleaning/headings.py` |
| 3 PDF bookmarks, or 3 entries of the table of contents, among the headings | `_OUTLINE_SKELETON_MIN_TITLES` | `cleaning/headings.py` |
| 2 different numbers after the same start: a space inside the number of an entry | `_NUMBER_GAP_MIN_CONTINUATIONS` | `cleaning/headings.py` |
| 90% of the number of pages: bookmarks that label the pages | `_LABEL_MIN_ENTRIES_PER_PAGE` | `source_outline.py` |
| 10% of the bookmarks without a digit: bookmarks that label the pages | `_LABEL_MAX_UNNUMBERED_SHARE` | `source_outline.py` |
| 10% of the bookmarks with different titles: bookmarks that label the pages | `_LABEL_MAX_NAMES_SHARE` | `source_outline.py` |

### 2. Formulas

Cleaning repairs the markup of a formula, but not its content. A misrecognized
symbol stays: its repair is the task of [inspection](inspection.md).

| Defect | Before | After |
|---|---|---|
| A backslash joined to the closing `$$`; an escaped sign such as `5\$` stays | `$$ x = a + b \$$` | `$$ x = a + b$$` |
| A number directly before a formula, without a space; the notation `$5-$6` stays | `3$S$` | `3 $S$` |
| An inline formula longer than 16 characters, with a sign such as `=` or `<`, as a separate paragraph | `$E = m c^2 + a b c d$` | `$$E = m c^2 + a b c d$$` |
| `$` signs around a text environment | `$\begin{tabular}…\end{tabular}$` | `\begin{tabular}…\end{tabular}` |
| A formula of one symbol; a letter formula such as `$R$` stays | `$\varnothing$`, `${^\circ}$` | `∅`, `°` |
| A formula of spaces only | `gap $\,\,\,$ here` | `gap here` |
| A formula cut into parts | `$$ y = a x^2 + b x $$`, `$$ + c $$` | `$$ y = a x^2 + b x + c$$` |
| A formula wrapped across lines that the row above does not join: the next line starts with a sign such as `<`, or repeats the sign at the end of the line above. A formula with a number or with `,`, `.`, `;` at the end stays | `$$ x = y^2 + z^2 $$`, `$$ < w + 1 $$` | `$$\begin{aligned} & x = y^2 + z^2 \\ & < w + 1 \end{aligned}$$` |
| An equation number under the formula or after it, also as a separate paragraph; a number between two formulas stays | `$$ F = m a $$`, `(12)` | `$$ F = m a \tag{12}$$` |
| An equation number at the head of a display formula, separated by `\quad` or `\qquad`; a label that repeats in the formula, such as `(1) \quad … (2) \quad`, stays | `$$(3)\quad a = b + c$$` | `$$a = b + c \tag{3}$$` |
| A clause number at the head of a display formula, separated by `\quad` or `\qquad` | `$$64.2. \quad a = b + c$$` | `64.2.` on a line above `$$a = b + c$$` |
| A punctuation mark under the formula | `$$ s = v t $$`, `.` | `$$ s = v t.$$` |
| A condition under the formula, also as a separate paragraph or formula; a reference such as `[See 45.]` stays | `$$ x = y $$`, `$$[n \neq 1]$$` | `$$ x = y \quad [n \neq 1]$$` |
| Commands that KaTeX does not support | `\mbox{max}`, `\textsc{max}`, `\eqno(3)` | `\text{max}`, `\text{max}`, `\tag{3}` |
| A mark in square brackets at the end of a formula, such as a cross-reference | `a = b \eqno[7.3]` | `a = b \tag*{\([7.3]\)}` |
| The `\label` command | `x = 1 \label{eq:1}` | `x = 1` |
| A double subscript | `x_{a}_{b}` | `x_{a}{}_{b}` |
| A quotation mark instead of a double prime | `t"` | `t''` |
| An HTML tag inside a formula | `$<sup>^{\ast}</sup>$` | `$^{\ast}$` |
| `\left` without a matching `\right` | `$\left( a + b$` | `$\left( a + b \right.$` |
| `\left` or `\right` without a bracket | `$a + b \right$` | `$a + b$` |
| The tail of a cut environment | `a & = b \end{split}` | `a = b` |
| A line of the symbol legend inside a formula | `$$v - \text{flow velocity, m/s}$$` | `$v$ - flow velocity, m/s` |
| A display formula in a table row | `$$…\left\| y \right\|$$` in a cell | the formula on one line, with `\|` escaped |
| A `pandoc` formula in a cell of an HTML table | `<td><span class="math inline">$x$</span></td>` | blank lines around the cell content; the formula renders |

Cleaning applies a `\left` or `\right` repair only when the formula renders
after it. Otherwise the formula stays as it was.

| Threshold | Constant | Module |
|---|---|---|
| 16 characters: an inline formula as a separate paragraph | `_PARAGRAPH_FORMULA_MIN` | `cleaning/math.py` |

### 3. Lists

| Defect | Before | After |
|---|---|---|
| A numbered list recognized as a bulleted list; the numbers run in sequence | `- 1. Drain`, a nested `- 2. Remove`, `- 3. Fit` | `1. Drain`, `2. Remove`, `3. Fit` |
| The same list with blank lines between the items; the blank lines stay | `- 1. Drain`, a blank line, `- 2. Fit` | `1. Drain`, a blank line, `2. Fit` |
| An item one level deeper than the item before it, and its number is the next number of the same scheme; the item moves with its nested items | `- (1) Oil`, a nested `- (2) Water` | `- (1) Oil`, `- (2) Water` |
| A single item one level deeper after two items or more; two such items or more count as a real nested list | `- Oil`, `- Water`, a nested `- Air` | `- Oil`, `- Water`, `- Air` |
| A bold number without a space in a list item | `- **10.**Check` | `- **10.** Check` |
| The `•` symbol at the start of a line | `• Stainless steel` | `- Stainless steel` |
| The `❚` glyph at the end of an item or on a line of its own | `- Oil ❚` | `- Oil` |

Numbers with a gap (`2023.`, `2025.`) stay as they are. They are the text of
the author, not a parsed list.

A numbering scheme is arabic numbers, Latin letters, or Cyrillic letters, each
with `.`, with `)`, or in parentheses. A letter is a single one. Roman numbers
are not a scheme, because `i`, `v`, and `x` are also letters: `i)` after `h)`
stays nested. An item also stays nested when indented text after a blank line
continues the last item of the list.

A [table of contents written as a nested list](#1-headings) keeps its markers
and its nesting, because the nesting gives the levels of the headings. The
heading `Contents` is not necessary for this. Therefore a list of steps whose
items end with rising numbers (`- 1. Set to 5`, `- 2. Raise to 10`,
`- 3. Raise to 15`) also stays as it is.

| Threshold | Constant | Module |
|---|---|---|
| 3 page numbers in order: a list is a table of contents | `_CONTENTS_LIST_MIN_PAGES` | `cleaning/contents_lists.py` |
| two thirds of the numbers at the ends of the entries in order: a list is a table of contents | `_CONTENTS_LIST_MIN_RISING_SHARE` | `cleaning/contents_lists.py` |

### 4. Tables

| Defect | Before | After |
|---|---|---|
| Records laid out in several column groups, with a repeated header row | `\| No. \| Size \| No. \| Size \|` | `\| No. \| Size \|`, with the records one under another |
| A table cut by a page break: the header row repeats, and no text separates the parts | two tables with the same header row | one table |
| A body row that stacks several rows: the first cell and 2 other cells hold the same number of values, 2 or more, with `<br>` between them, and so does each other filled cell; an empty cell stays empty in each new row; the row stays as it is when a value after the first starts with a lowercase letter or `(`, because such a line ends the value above it | `\| M6<br>M8 \| 10<br>12 \| 1.2<br>1.5 \|` | `\| M6 \| 10 \| 1.2 \|`, `\| M8 \| 12 \| 1.5 \|` |
| The wrapped lines of a row written as a row of their own: the first cell is empty, each filled cell stands under a filled cell and starts with a lowercase letter, and its first word does not fit beside the line above in the width of the column; a column of numbers stays empty in the row | `\| Pump \| Steel housing with \| 12 \|`, `\| \| a cast cover \| \|` | `\| Pump \| Steel housing with a cast cover \| 12 \|` |
| A table without data rows | `\| Size \| Weight \|`, `\|---\|---\|` | `Size Weight` |
| All values written into one cell of the header row; each column holds values of one kind | `\| Size \| Weight \| M6<br>10<br>M8<br>12… \|` | the rows `\| M6 \| 10 \|`, `\| M8 \| 12 \|`, and so on |
| Text attached to the header row | `The sizes are: \| Size \| Weight \|` | the paragraph `The sizes are:` and the table |
| Rows with `\|` and no delimiter row; at least 2 rows and 2 columns; a block where a row opens with a list marker (`-`, `1.`) stays a list, and the rows of a display formula written over several lines stay in the formula | `\| Size \| Weight \|`, `\| M6 \| 10 \|` | `\|---\|---\|` under the first row |
| The delimiter row as the first line of the block | `\|---\|---\|` above the rows | the delimiter row under the first row |
| An empty column | `\| Size \| \| Weight \|` | `\| Size \| Weight \|` |
| A column of `$` signs: the table has 2 rows or more, the column is not the last, and each `$` stands beside a value | `\| Pump \| \$ \| 120 \|` | `\| Pump \| \$120 \|` |
| Dot leaders in a cell of a pipe table; the conditions are below the table | `\| Pumps ........ \| 12 \|` | `\| Pumps \| 12 \|` |
| The values of two adjacent cells written into one cell, and the other cell is empty; a number with group spaces, such as `17 440` or `1 250 000`, stays whole | `\| 1,000.0 1,027.3 \| \|` | `\| 1,000.0 \| 1,027.3 \|` |
| The values of a row shifted across the columns; repaired only when the kinds of values allow exactly one layout | a part number and the sizes in one cell | each value in its own column |
| Rows of a table left as lines of text under it: each line fills the leading one-word columns of the table in their kinds, and the rest of the line goes into the one column left; the conditions are below the table | table rows such as `\| K-10 \| 50 \| 20 \| 1.5 \|`, then the line `K-12 60 25 1.8` | the row `\| K-12 \| 60 \| 25 \| 1.8 \|` in the table |
| A table of contents in one column | `\| 1 Pumps ........ 5 \|` | `1 Pumps 5` |
| `<br>` in a cell of the table of contents | `1 Pumps and<br>valves` | `1 Pumps and valves` |
| An entry of the table of contents split across two table rows | the title and the page on different rows | one row |
| Cells padded with spaces to the column width | cells of different lengths aligned with spaces | a table up to 120 characters wide stays aligned; a wider table gets one space around each value |

The rules for a table of contents work only between the heading `Contents` and
the next heading. A table of contents that runs over several pages counts as
one part: cleaning deletes the repeated heading `Contents` first, so the rules
reach the rows of every page. Another heading between the pages still ends the
part. These rules do not apply to the nested list that `raw2md-engine`
[writes for a table of contents](reference.md#table-of-contents). The table
rules do not change the values in the cells, except for the dot leaders and the
`$` signs.

A dot leader is a run of one mark: `.`, `-`, `_`, or `…`. The run holds 4
marks or more, or 2 or 3 marks with spaces between them. Two `…` are enough,
and so are two `_` after a space. A run stays between digits (`1...10`), at the
start of a value (`-.25`), and when it mixes marks (`Brig.-Gen.`). The short
runs `Gen..`, `etc...`, and `0 ... 90` also stay. A line of a cell that holds
only marks, 3 or more, goes with its `<br>`. Code, formulas, and addresses
keep their marks.

The width of a column for a row of wrapped lines is the longest line in the
column, in characters. A column of short codes stacks its values as grouped
rows, not as wrapped lines. Therefore the rule does not join a cell in a column
whose longest line is shorter than 8 characters. A wrapped line that starts
with a capital letter or a digit stays a row of its own, because the text alone
cannot tell it from a new value.

A line of text goes back into the table above it only when the source has a
text layer that prints the line as one line. The table must have at least 3
leading columns in which each cell is one word, at least 2 of these columns
must hold a digit in each row, and at most one column can follow them. The
lines go in order up to the first line that does not fit. A heading, a list
item, and a table row are never taken.

On the `raw2md-engine` route, the engine repairs two of these defects before
cleaning, because it knows the position of each line on the page:

- **A table cut by a page break or a column.** The engine joins the table
  that ends a page with the table that starts the next page. It also joins
  the table that ends a column with the table that starts the next column of
  the same page, when each column of one part lines up with its column of
  the other part. Only running heads, footers, and hidden blocks can stand
  between the parts. At a page break, the footnotes that close the first page
  can also stand there, and they go after the joined table. The column counts
  must be equal, or differ by one when the narrower part lines up with the
  columns of the wider part. The second part must repeat the header row of the first part cell for cell, or start
  with a data row. The repeated rows go. A second part that starts with a
  header row of its own stays a separate table. A header row that changes at
  the repeat counts as a header row of its own. The recognition can mark a
  data row as a header row. Two rules for such a row are below this list.
- **The lines of a cell.** The engine joins two lines of a cell with a space
  when the second line starts right under the first, and its first word does
  not fit in the free width of the first line in the column. Otherwise the
  second line is a new value, and the engine writes `<br>` between the two. On
  a page that OCR reads, a cell keeps each line as a value, because the
  recognizer gives no position for a line in the cell.

The engine reads a marked first row of the second part as a data row when each
filled cell has the form of its column in the first part: a number under
numbers, or the same code that each row of the column holds. A mark for a
missing value (`-`, `/`, `*`, or `_`) counts as a number. A column of 3 values
or more holds numbers when 80% of its values or more are numbers. A cell over
several columns takes any form. A row that fills only the first column, such as
a section label with empty values, reads as a data row when the next row that
fills another column reads as a data row. A row of words over columns of
numbers stays a header row.

A table of words has no column of numbers or codes. At a page break, a marked
first row also reads as a data row when all of these conditions are true:

- the two parts have the same number of columns;
- each edge of a column moves by 2% of the page width at most;
- no cell repeats a header cell of the same column in the first part;
- no words stand over a column of numbers or codes in the second part, or in a
  column of numbers of the first part;
- at least one cell holds 5 words or more, and so does the median data cell of
  its column in the first part.

For example, the row `| Valve | A part that stops flow |` continues a table
with the row `| Inlet | The side of the supply |`. A row of short titles, such
as `| Tool | Purpose |`, stays a header row. Two Han characters count as one
word. A new table of words whose header row meets all the conditions joins the
table before it by mistake. Its header row then becomes a data row.

The cleaning rule for a cut table stays on every route. It joins the tables of
the other routes and the parts that the engine keeps apart.

| Threshold | Constant | Module |
|---|---|---|
| 2 rows: rows with `\|` and no delimiter row | `_DELIMITERLESS_MIN_ROWS` | `cleaning/tables.py` |
| 2 columns: rows with `\|` and no delimiter row | `_DELIMITERLESS_MIN_WIDTH` | `cleaning/tables.py` |
| 8 characters: the shortest column where a row of wrapped lines joins | `_MIN_WRAPPED_COLUMN` | `cleaning/tables.py` |
| 3 columns: the leading one-word columns that a line of text fills | `_TEXT_ROW_MIN_KEYED` | `cleaning/tables.py` |
| 2 columns: the leading columns with a digit in each row | `_TEXT_ROW_MIN_VALUE_COLUMNS` | `cleaning/tables.py` |
| 120 characters: the width of an aligned table | `_TABLE_WIDTH_CEILING` | `cleaning/tables.py` |

### 5. Text

| Defect | Before | After |
|---|---|---|
| Navigation markup of `marker` | `See Table [2,](#page-49-0)` | `See Table 2,` |
| A file path instead of the image caption | `![C:\Users\me\pump.png](media/image1.png)` | `![](media/image1.png)` |
| A line of punctuation marks only; `---` and a single mark stay | `.,;:` | deleted |
| A soft hyphen (U+00AD) between two letters, which `raw2md-engine` writes in place of a hyphen at a line end; the conditions are below the table | `cross` + U+00AD + `linked`, with `cross-linked` elsewhere in the text | `cross-linked` |
| Invisible characters: the zero-width characters (U+200B to U+200D), the byte order mark (U+FEFF), and a soft hyphen that does not stand between two letters | `pres` + U+200B + `sure`, which looks like `pressure` on screen | `pressure` |
| Bold over a whole paragraph longer than 120 characters, with two sentences or more | `**The pump must be stopped… housing.**` | no `**` |
| A bold letter attached to a word | `**I**nterface` | `Interface` |
| A letter of another alphabet in a word; a word whose letters all exist in both alphabets does not change | `Cоntrol` (a Cyrillic `о`) | `Control` |
| A space inside a Roman numeral | `Fig. V II.11` | `Fig. VII.11` |
| A space inside a clause number; the sequence `1. 2. 3.` stays | `82. 1. Scope` | `82.1. Scope` |
| A space after the decimal point or between the digit groups of a number; the conditions are below the table | `22. 03%`, `3, 690, 874. 26` | `22.03%`, `3,690,874.26` |
| No space after the `#` signs of a heading, when the text does not come from `raw2md-engine` | `##Text` | `## Text` |
| A `#` sign joined to a word when `raw2md-engine` converts the file; the engine writes each heading with a space, so the sign is text, such as a hashtag | `#Summer` | `\#Summer` |
| A running head: a title and a page number repeat 4 times or more, one page apart | `Hydraulic Pump Manual`, `Page 14` | deleted |
| A running line without a page number, such as a scan stamp: the same line repeats 10 times or more, one page apart, each copy is a paragraph of its own, and the lines next to it differ each time; a line that the text also shows as a heading, a list item, or in bold stays | `Scanned by the city archive` on each page | deleted |
| A word break with a hyphen; the join needs a confirmation from the PDF text layer, or a joined word that occurs in the text 2 times or more; `S7-200` is not joined | `actu-`, `ator` | `actuator` |
| The same word break inside a line, with the same conditions; a hyphen that stands for a repeated part of a compound stays, as in `pre- and post-processing` | `trans- mission` | `transmission` |
| A hyphen in a compound word; repaired when the other spelling occurs 3 times more often | `costeffective`, `load-ing` | `cost-effective`, `loading` |
| A letter-spaced word; repaired when the spelling without spaces occurs in the text 2 times or more | `i m p o r t a n t` | `important` |
| A paragraph broken into lines: 6 short paragraphs or more in a row, where a phrase breaks off and continues with a lowercase letter | `The pump is started`, `only after the tank`, and so on | `The pump is started only after the tank …` |
| A paragraph cut in two by a page, an image, or a caption; LLM-OCR and `md` input only | `The pump feeds the tank while the`, `![Pump](pump.png)`, `Figure 2. The pump.`, `valve stays closed.` | `The pump feeds the tank while the valve stays closed.`, then the image and the caption |
| A paragraph in a script without letter case, such as Chinese, cut in two by a page; LLM-OCR only | `泵启动前，必须检查油位，确认阀门关闭，然后`, a page break, `打开电源。` | `泵启动前，必须检查油位，确认阀门关闭，然后打开电源。` |
| Two fields of a title block in one paragraph: a bold lead, such as a name or a field label, and the text after it; the conditions are below the table | `**Ann Reed** Institute of Fluids, Eastport` | `**Ann Reed**`, then `Institute of Fluids, Eastport` as a paragraph of its own |
| Consecutive blank lines and spaces at the end of a line | | one blank line; the spaces deleted |

The join of a cut paragraph reads the text at the cut. The first half has 4
words or more. It ends without a sentence mark (`.`, `!`, `?`, `…`, `:`, `;`,
or their CJK forms), a number, a link, or an address. The second half starts
with a lowercase letter and does not open an item (`b)`) or a symbol legend
(`k =`). In LLM-OCR mode, the second half starts on the next page. In an `md`
input, any paragraph break counts. Only blank lines, images, and captions can
stand between the halves. A caption starts with a word from the
`caption_labels` list of `keywords.yaml` and a number, arabic or roman
(`Fig. IV.2`). A heading, a list item, a table, a formula, or a protected zone
stops the join.

A script without letter case, such as Chinese or Japanese, has no lowercase
letter. In such a script, the text shows a continuation when all of these
conditions are true:

- the cut is a page break, or a column break on the `raw2md-engine` route;
- the first half ends without a sentence mark, on a letter or a comma of any
  width (`,`, `，`, `、`);
- the first half holds 20 characters or more, spaces not counted;
- the second half starts with a letter without case, and not with an item
  number (`1、`, `三.`).

The halves join without a space where Han characters, kana, or fullwidth
punctuation meet, and with a space otherwise. Cleaning and `raw2md-engine`
apply the same text tests at the cut.

The rule does not join two cases:

- a hyphen at the cut: the word break rule above joins it when it can
  confirm the joined word;
- the `raw2md-engine` and `docx` routes: the engine joins such a paragraph by
  the page layout, and a `docx` has no pages.

On the `raw2md-engine` route, the engine reads the page layout and the text at
the cut. It does not join two blocks of one page by the text of a script
without letter case alone, because the text cannot tell a cut paragraph from
two paragraphs there. A text block on 3 pages or more is a running head or a
watermark, and the engine joins it to nothing. Such a block holds 3 words or
more, or 11 letters or more, so a running head without spaces between the
words also counts. The engine also joins the lines of one paragraph without a
space where Han characters, kana, or fullwidth punctuation meet at the end of
a line. Hangul, Latin, and fullwidth letters and digits keep the space.

On the `raw2md-engine` route, a footnote at the bottom of its column goes to
the end of the page, after the text of the other columns. A footnote with other
content below it in the same column stays in its place. For example, a note
`Prices without tax.` above a table stays above the table. Another footnote, a
running head, a footer, a hidden block, or a text without a letter, such as a
page number, does not count as content.

On the `raw2md-engine` route, a soft hyphen between two letters stands for a
hyphen at a line end that the engine does not judge. Cleaning decides each
such mark on every route by the spellings in the text, in this order:

1. The hyphen stays when the text spells the word with a hyphen 3 times or
   more.
2. The mark goes when the PDF text layer holds the joined word, or the text
   holds it 2 times or more.
3. The hyphen stays when the text or the PDF text layer spells the word with
   a hyphen at least once.
4. Otherwise, the mark goes.

A word with two soft hyphens or more loses all of them. The rule also reads
the cells of an HTML table. A word in a formula, in code, or in an address
does not count as a spelling.

A bold lead goes apart from its paragraph only when the source has a text
layer that prints the lead as a line of its own and the text after the lead
on the next line. The lead opens the paragraph, after a field code such as
`(65)` at most, and holds at least 2 words with a letter. A number or one
word in bold, such as `**4.10.**` or `**Note**`, stays with its text.

The repair of a split number needs a witness, because a space after `.` alone
proves nothing: `2. 4 bolts` is a list item, and `1969. 744 pages` is a year
and a page count. The space goes when one of these witnesses is present:

- the number stands alone in a table cell, or alone on one `<br>` line of a
  cell, with a sign, brackets, or `%` at most;
- the part before the point ends a run of three-digit groups
  (`3, 690, 874. 26`);
- a `%` follows the number;
- a letter without case, such as a Han character, or a fullwidth character
  stands next to the number, with one space at most between them.

The space stays at the start of a line or a cell, where the number opens a
list item, unless the number fills the cell alone. It also stays when a letter
with case touches the number (`PCS7. 5`), and when a `.`, a digit, or a `,` and
a digit follow the fraction (`5. 18. Next`, `307. 491, 497`). The space after the
comma between three-digit groups goes only in a number with a fraction,
because `15, 227` can be two page numbers. Code, formulas, and addresses do not
change.

| Threshold | Constant | Module |
|---|---|---|
| 120 characters: a bold paragraph | `_WHOLE_PARAGRAPH_EMPHASIS_MIN_CHARS` | `cleaning/prose.py` |
| 2 sentences: a bold paragraph | `_WHOLE_PARAGRAPH_EMPHASIS_MIN_SENTENCES` | `cleaning/prose.py` |
| 4 repeats: a running head | `_FURNITURE_MIN_PAIRS` | `cleaning/prose.py` |
| 10 repeats: a running line without a page number | `_RUNNING_LINE_MIN_COPIES` | `cleaning/prose.py` |
| 2 times: the joined word of a word break or of a soft hyphen in the text | `_MERGED_FORM_MIN_COUNT` | `cleaning/prose.py` |
| 3 times: the spelling with a hyphen that keeps a soft hyphen as `-` | `_HYPHEN_FORM_BLOCK_THRESHOLD` | `cleaning/prose.py` |
| 3 times more often: the spelling of a compound word | `_COMPOUND_MAJORITY_RATIO` | `cleaning/prose.py` |
| 2 times: a letter-spaced word without spaces in the text | `_SPACED_WITNESS_MIN` | `cleaning/prose.py` |
| 6 paragraphs: a paragraph broken into lines | `FLATTENED_PARAGRAPH_MIN_RUN` | `cleaning/segments.py` |
| 4 words: the first half of a cut paragraph | `_CUT_FIRST_HALF_MIN_WORDS` | `cleaning/prose.py` |
| 2 words: the bold lead of a title field | `_PRINTED_LEAD_MIN_WORDS` | `cleaning/prose.py` |
| 20 characters: the first half of a cut paragraph without letter case | `_CASELESS_MIN_CHARS` | `mdtext/seams.py` |

### 6. Repeats

Recognition sometimes falls into a loop and prints the same piece many times in
a row. Cleaning cuts such a repeat down to one copy.

| Repeat | Threshold | Before | After |
|---|---|---|---|
| A piece of 3 to 80 characters in a formula | 6 times | `\sum_{i}\sum_{i}…\sum_{i}` | `\sum_{i}` |
| A piece of 3 to 80 characters in the text | 10 times | `abc abc … abc` | `abc` |
| The same inline formula in a row | 6 times if the formula holds one of `\ { } _ ^`, otherwise 20 | `$v_1$ $v_1$ … $v_1$` | `$v_1$` |
| A line or a block in a row | 3 copies | three identical lines | one line |

Two copies in a row do not count as a repeat. Table rows and the lines of a
multi-line formula do not count either. If the cut leaves only a fragment of a
formula, cleaning deletes the whole formula. The repeat then goes into the
findings as `broken-formula`.

The [marks of lost charts and diagrams](reference.md#charts-of-a-word-file) are
not a repeat. Each mark stands for a separate object, so cleaning keeps all of
them:

| In the text | After |
|---|---|
| three `[diagram not converted]` in a row, as paragraphs, lines, list items, or quote lines | all three stay |
| 12 `[chart not converted]` on one line or in one table cell | all 12 stay |
| `[diagram not converted] Press the button.`, three identical paragraphs | one paragraph: the other text makes it a repeat |

| Threshold | Constant | Module |
|---|---|---|
| 3 characters: the shortest piece | `_LOOP_MIN_PERIOD` | `mdtext/loops.py` |
| 80 characters: the longest piece | `_LOOP_MAX_PERIOD` | `mdtext/loops.py` |
| 6 times: a piece in a formula; an inline formula with `\ { } _ ^` | `_LOOP_MIN_REPEATS` | `mdtext/loops.py` |
| 10 times: a piece in the text | `_PROSE_LOOP_MIN_REPEATS` | `mdtext/loops.py` |
| 20 times: an inline formula without `\ { } _ ^` | `_SPAN_RUN_PLAIN_MIN_REPEATS` | `mdtext/loops.py` |
| 3 copies: a line or a block | `_REPEATED_COPY_MIN_RUN` | `cleaning/findings.py` |

### 7. Recognition errors

Cleaning repairs recognition errors only when `raw2md-engine` converts a `pdf`
or a `djvu`. The engine recognizes the text of a page image, and a recognition
error often changes one letter into a similar one. The `pandoc` converter
copies the text of a `docx`, and the model of LLM-OCR mode writes whole words.
In such a text, a word that occurs once near a frequent word is usually a real
word, for example another grammatical form of the frequent word. Therefore
cleaning does not apply these repairs to a `docx`, in LLM-OCR mode, or to an
`md` input. When `raw2md-engine` converts a `pdf`, the repairs also apply to
the pages that the engine reads from the text layer of the file.

The repairs rely on a correct spelling that occurs in the text at least as
often as the threshold. The `cleaning.witness_min` field in `settings.json`
sets the threshold: 20 by default, and 2 at least. A lower threshold repairs
more words. However, it can replace a word that the document really uses only
once.

| Defect | Before | After | Condition |
|---|---|---|---|
| A code lost its case; a code is a word with a digit and 2 letters or more | `ru9101100` | `RU9101100` | `RU9101100` occurs in the text at least as often as the threshold |
| A word of 6 letters or more occurs once and differs by one letter from a frequent word | `pressuse` | `pressure` | `pressure` occurs in the text at least as often as the threshold, and no other word is that close |
| A Cyrillic word written with Latin letters of the same shape; a word in capitals only, a word joined to a hyphen, and a word next to a Latin word stay | `HeT` | `Нет` | `нет` occurs in the text at least as often as the threshold and more often than `HeT` |

| Threshold | Constant | Module |
|---|---|---|
| 20 times: the default threshold | `DEFAULT_WITNESS_MIN` | `cleaning/ocr.py` |
| 2 times: the lowest threshold | `_WITNESS_MIN_FLOOR` | `settings.py` |
| 2 letters: a code | `_MIN_CODE_LETTERS` | `cleaning/ocr.py` |
| 6 letters: a word that cleaning can repair | `_MIN_REPAIRABLE_WORD` | `cleaning/ocr.py` |

### 8. Images and links

The repairs of images and links depend on the run mode. Without image
extraction, an image link points to a file that does not exist. In LLM-OCR
mode, the model invents images and links that the source does not have.

| Mode | Before | After |
|---|---|---|
| `--disable-image-extraction` | `![Pump housing](missing.png)`, `<img src="missing.png" alt="Pump">` | the caption as a separate paragraph; the link deleted |
| LLM-OCR: an image that the tool did not cut out of the page | `![Pump](img.png)` | deleted with its caption |
| LLM-OCR: a figure that the tool cut out of the page | `![](book/_page_0_Picture_0.png)` | unchanged |
| LLM-OCR: an external link | `[site](https://example.com)` | `site` |
| LLM-OCR: a model placeholder in place of an image | `[Image of a pump]` | deleted; if it repeats the caption, the caption stays without the brackets |

The model markers `[unreadable]` and `[?]` stay. Outside LLM-OCR mode,
external links do not change.

## What cleaning does not change

Cleaning edits the whole document, except for:

- the YAML header;
- code blocks;
- HTML tables. Cleaning does not change the markup of the table. In the cells,
  it makes four repairs only. It deletes a file path from `alt`. In LLM-OCR
  mode (for example, `-e gemini_api`), it deletes the images and links that the
  model invented, and it keeps the figures that the tool cut out of the page. It decides a soft hyphen between two letters, as in the
  text. It also puts blank lines around the content of a cell with a formula,
  so that the formula renders.

## When a repair does not apply

### Findings

Findings are defects that cleaning detects but does not repair, because the
repair would be ambiguous. [Quality evaluation](quality.md) puts each finding
into its check. It counts some defects from the text itself.

| Finding | What it is | Quality evaluation |
|---|---|---|
| `hyphenation` | a word break that nothing confirms as a join | `hyphenation` |
| `hyphenation-gap` | the same word break, with the second half after a blank line, an image, or a page break | `hyphenation` |
| `flattened-block` | 6 lines or more in a row, each up to 25 characters long; an unnumbered heading longer than 200 characters | `flattened_blocks` |
| `flattened-paragraphs` | a paragraph broken into lines that the join rule did not repair | `flattened_blocks` |
| `run-in-heading` | a heading merged with a paragraph, with a function word in its title (`Design for Assembly`) | `flattened_blocks` |
| `broken-formula` | a formula cut because of a repeat; an unclosed environment | `lost_formulas` |
| `broken-table` | a row with a different number of cells; the values of a row in one cell; a table without a header row | counted from the text |
| `broken-image` | a link to an image file that does not exist | counted from the text |
| `letter-spacing` | a letter-spaced word whose spelling without spaces does not occur in the text | not counted |

| Threshold | Constant | Module |
|---|---|---|
| 6 lines: `flattened-block` | `FLATTEN_MIN_RUN` | `cleaning/segments.py` |
| 25 characters: `flattened-block` | `FLATTEN_MAX_CHARS` | `cleaning/segments.py` |
| 200 characters: `flattened-block` | `_HEADING_MAX_LENGTH` | `cleaning/headings.py` |

## Settings

Some rules find the parts of a document by keywords, for example `Contents`,
`Page`, `Appendix`, and `Fig.`. The [`keywords.yaml`](reference.md#keywordsyaml)
file holds the word list. To add the words of your language, run
`raw2md keywords edit`.

The `cleaning.witness_min` threshold in `settings.json` controls the repair of
recognition errors. The threshold has an effect only when `raw2md-engine`
converts a `pdf` or a `djvu`. Section 7, [Recognition errors](#7-recognition-errors),
describes it.

## How to see the result

Three places show the result of the stage:

- the difference between `conversion.md` and `cleaning.md` in the
  `<name>.debug/` folder, after a run with `--debug` (`-d`): everything that
  cleaning did;
- the log `~/.raw2md/logs/raw2md.log`: the number of findings of each kind, and
  each finding with its line number;
- the header of the result: `status`, `score`, and `issues`, where quality
  evaluation sums up the findings.
