# Reference

This reference describes the commands and flags of raw2md, the result files,
the header, the service files, the exit codes, and the environment
requirements. The guides to [cleaning](cleaning.md),
[inspection](inspection.md), [post-processing](post.md), and
[quality evaluation](quality.md) describe what each stage does.

## Usage

```text
raw2md [INPUT] [flags]        # convert a file or a folder
raw2md resume [show|path]     # continue an interrupted run
raw2md init [MODEL ...]       # create the missing service files, download the weights
raw2md settings <action>      # path | show | edit | check
raw2md prompts  <action>      # path | show | edit | check
raw2md keywords <action>      # path | show | edit | check
raw2md doctor                 # check the tools and the settings
```

`INPUT` is a file with an extension (`raw2md book.pdf`) or a folder
(`raw2md scans`, `./scans`, `D:/books/scans`). Without `INPUT`, the tool
processes the current folder. To give a folder whose name matches a
subcommand, give it as a path: `./resume`.

| Input | Converter | Result |
|---|---|---|
| `pdf` | `raw2md-engine`, or the model from `-e` | `md` and an image folder |
| `djvu` | `ddjvu` to PDF, then as `pdf` | the same as for `pdf` |
| `docx` | `pandoc` | `md` and an image folder |
| `md` | none: the file goes to cleaning without conversion | `md` |

The tool does not go into the subfolders of a folder. It takes the files from
the top of the folder and skips the files of other formats without a message.
The queue puts the largest work first. The files whose pages the tool can
count, `pdf` and `djvu`, come first, with the most pages first. The other
files follow, the largest first: `docx`, `md`, and a source whose pages the
tool cannot count. Files with the same count or size go in alphabetical order.

The tool always cleans an `md` file that you give explicitly. In a folder, the
tool treats an `md` file with a raw2md header as an earlier result. It skips
such a file if the results go into the same folder. To clean such files again,
set another folder with `-o`.

## Flags

| Short | Flag | What it does | Default |
|---|---|---|---|
| `-o` | `--output-dir DIR` | writes the results to `DIR`, not next to the source | the source folder |
| `-e` | `--engine <engine>` | the engine for `pdf` and `djvu`: `raw2md-engine`, or a model key for LLM-OCR mode; `pandoc` always converts `docx` | `raw2md-engine` |
| `-i` | `--llm-inspection <model>` | turns on inspection; only for `pdf` and `djvu` | `none` |
| `-p` | `--llm-post <model>` | turns on post-processing | `none` |
| `-s` | `--skip-existing` | keeps a finished result and does not convert the file again | replaces the result |
| `-d` | `--debug` | saves the text after each stage next to the result | off |
| `-t` | `--threads N` | the number of [engine workers](#engine-workers): a number from 1, or `auto` | `auto` |
| `-v` | `--version` | prints the version and exits | – |
| `-h` | `--help` | prints the list of flags and exits | – |
| – | `--llm-latex-fix` | lets inspection rewrite any formula; rejected without `-i` | off |
| – | `--disable-image-extraction` | does not extract images; the links to them are deleted, and the captions stay; the [charts of a Word file](#charts-of-a-word-file) leave no picture and no mark | extracts |
| – | `--no-yaml` | removes the header from the result | with the header |
| – | `--cuda on\|off` | `on`: the GPU if CUDA is available, otherwise the CPU with a log entry; `off`: the CPU only | `on` |
| – | `--no-log-file` | does not write the detailed log | writes the log |

The model in `-e`, `-i`, and `-p` is a key from `settings.json`. The key must
be in `operations.<operation>.allowed` for its operation: `ocr` for `-e`,
`inspection` for `-i`, and `post` for `-p`. Otherwise the run ends with an
argument error. The flags of the LLM stages are independent: you can turn on
each stage without the others.

`-e marker`, the engine name of raw2md 0.1.x, ends with an argument error that
names `raw2md-engine`.

In LLM-OCR mode, the model recognizes the whole page and marks each figure with
its box on the page. The tool cuts the figure out of the page image into the
image folder and puts a link to it in place of the mark. A mark with an
invalid box, such as a box outside the page, is deleted with a log entry. With
`--disable-image-extraction`, the tool deletes every mark and cuts nothing.

The `-e` and `-i` flags have no effect on `docx` and `md`. A `docx` file always
goes through `pandoc`, and an `md` file skips conversion. Inspection
compares the text with the pages of the source, and these formats have no
pages. Therefore the header keeps `inspection: none`.

## Engine workers

An engine worker is a separate process that converts files. A worker runs
`raw2md-engine`, `pandoc`, and the `djvu` chain. It loads the engine model
once for the run. The main process does the other stages: cleaning, quality
evaluation, inspection, post-processing, and the write of the result. It also
converts the files of LLM-OCR mode (`-e <model>`) and takes the `md` inputs.

While the main process works on a file, the workers convert the next files.
The converted files that wait for the main process, together with the files
in conversion, are K + 1 at most, where K is the number of workers. The main
process takes the converted files in the order in which their conversion ends.
It sends one LLM request at a time, whatever the number of workers.

| Value of `-t` | Workers |
|---|---|
| `auto` | as many as the measurements allow, up to `raw2md-engine.max_threads` from `settings.json` |
| `N` | at most `N`, as many as the measurements allow; `max_threads` has no effect |

The run starts one worker at the first file that a worker converts. The worker
measures itself twice, in its first `pdf` or `djvu`:

| Measure | When |
|---|---|
| early | the counter of the first `OCR` phase advances for the first time |
| late | the first `OCR` phase ends |

An `OCR` phase without a counter gives the late measure only. A file without an
`OCR` phase gives one measure, at the end of the file. A measure holds the peak
VRAM of the worker, the free VRAM of the card, and the memory of the worker.

The cores of the process are the smallest of these numbers:

- the physical cores of the machine;
- on Linux, the cores that the CPU affinity of the process allows;
- in a Linux container, the CPU quota of its cgroup, rounded down, at least 1.

When a file waits and every worker is busy, the tool starts one more worker if
all these conditions hold:

- the number of workers stays within `-t N`, or within `max_threads` under
  `auto`;
- the process has two cores for each worker, the new one included;
- on CUDA, the free VRAM is at least 1.2 times the largest peak of a worker;
- the available RAM is at least 1.2 times the largest memory of a worker; in a
  Linux container, the memory limit of the container counts too.

The tool considers the next worker after the early measure, because the engine
reserves the memory of the `OCR` pass at its start. If the late measure shows
a larger peak, the tool uses the larger peak from then on. If the early measure
fails the VRAM or the RAM condition, the tool waits for the late measure of
that worker. A later part of the file can still exceed the measured peak by
more than the margin of 1.2. Then the new worker runs out of VRAM, and the
failure rule below applies.

The next worker measures itself in the same way before the tool considers one
more. The first condition that fails stops the start of workers for the rest
of the run. The console shows it as a warning with its numbers and with the
cores of the process and their source:

```text
WARNING: engine workers: 1 of auto; free VRAM 7.9 GB is under 1.2 x 8.5 GB, the peak of a worker; cores 7 (cgroup quota)
```

The source is `physical cores`, `affinity`, or `cgroup quota`. The limit of
`-t N` goes to the log only, because you set it. Each new worker writes the
measurements behind it to the log. Without CUDA, the conditions are the same,
except for VRAM. Apple MPS runs one worker, with a warning under
`-t N` above 1. A worker whose files never load the engine model, such as a
worker with `docx` files only, measures nothing, so the run keeps one worker
and writes a warning.

With K workers and C cores of the process, each worker uses `max(2, C / K)` CPU
threads. A run with one worker keeps the default thread count of torch, unless
the affinity or the quota makes C smaller than the physical cores. Then the
worker uses C threads.

If a worker runs out of VRAM or ends unexpectedly, the tool writes a warning.
The failed worker leaves the run, and the run has one worker fewer to its end.
A single worker gets a replacement instead. The file of the failed worker goes
back to the start of the queue once. A second failure of the same file is an
error of the file. After a failure, the run starts no more workers.

## Text layer of a PDF

For each page of a `pdf`, `raw2md-engine` takes the text layer of the file or
recognizes the page image. The engine treats a page as a scan when one image
covers 90% of the page or more. The text layer of a scan comes from another OCR
program. A page goes to recognition when one of these checks fails:

| Check | Pages | When it fails |
|---|---|---|
| text | all | the page has no text layer, or the layer is mostly spaces, line breaks, and signs |
| layout | all | the layer has lines in less than a quarter of the blocks outside figures and tables |
| lines | all | a line lies far outside the page, or it overlaps two or more other lines; outside scans, close lines that only touch pass |
| symbols | all | the layer holds a symbol, such as `μ` or `°`, as a control code, so the text would lose it |
| fonts | all except scans | a font of the layer gives wrong characters, although the page looks right |
| scan | scans | the lines of the layer differ too much from the page image |

For the lines check, the tool cuts 13% of the height of each line at the top and
at the bottom, because the frame of a line is taller than its letters. On a
scan, the frame does not follow the print. There, the tool cuts nothing and
compares boxes that are one font size tall.

The symbols check does not count a code inside a word, which stands for a
ligature such as `fl`. It also does not count a code in a figure, a formula, a
page header, or a page footer.

For the last two checks, the recognition model reads a few lines from the page
image. The tool compares the letters and digits of the reading with the layer:

- **Fonts.** The model reads up to 3 lines of each font. If they differ too much,
  the pages with a line of plain text or a table in that font go to recognition.
- **Scan.** The model reads 3 lines of each scan page that passes the other
  checks. Lines in tables, figures, and formulas do not count. The model reads a
  line of more than 110 characters, or a line that another line covers, only
  when the other lines are not enough. A page with no line to compare goes to
  recognition.

On a page that keeps its text layer, the engine still reads these parts from the
page image:

| Part | Pages | When the reading replaces the layer |
|---|---|---|
| a display formula | all | it holds a formula |
| a text block that the layer leaves out, such as a label drawn as curves or a paragraph pasted as an image | all | it holds a letter or a digit |
| a line or a table cell with a font that gives wrong characters inside the lines of other fonts, such as a symbol font | all except scans | it holds a letter or a digit, or one symbol in place of one character |
| a table of contents that holds such a font | all except scans | always, and the model reads all of it |
| a text block or a table cell with the signs of a misread formula | scans | it holds a formula |
| a line with `^` or U+FFFD, the marks of a character that the OCR program did not read | scans | it holds text, and no such mark outside its formulas |

A reading that repeats the same text many times never replaces the layer. A
reading that stops at the length limit of the model replaces the layer only for
a display formula. These two rules do not apply to a
[table of contents](#table-of-contents).

The checks have limits, and these defects can reach the result:

- wrong characters of a font that occurs only in tables, because the model has
  no line to judge the font by;
- a loss of a ligature that the layer holds as a control code;
- a loss of text that is not in the layer, when the layout model finds no block
  around it;
- errors in a few words of a scan whose other lines are right;
- a loss of italic or bold type in a line that the model reads again.

The scan check can also send a page with a sound layer to recognition. This
happens on a page with almost no text outside its tables, figures, and formulas.

To recognize all page images instead, use LLM-OCR mode (`-e <model>`).

A `djvu` file goes to `raw2md-engine` as page images, so every page goes to
recognition.

## Result files

The tool writes the result next to the source, under the same name with the
`md` extension. The images go into a folder with the same name, without an
extension. The folder appears only when the document has something to extract.

```text
book.pdf          # source
book.md           # result
book/             # images
book.debug/       # stage snapshots, only with -d
```

In a `pdf` or a `djvu` that `raw2md-engine` converts, the text inside a picture
stays in the image file only. The frame of a picture can also cover a paragraph
or a caption, and those lines stay in the `md`. Two limits apply:

- a label of a drawing reaches the `md` when the layout model marks it as text;
- a line of a paragraph is lost when the frame of a page header or a page footer
  covers more of it than the frame of the paragraph, because the `md` holds no
  page headers and page footers.

The image links are relative and use the `/` separator. Therefore you can move
the result together with the image folder. In a link path, these characters
become `%xx`: the spaces, the no-break space and the other Unicode spaces
included, the control characters, and `%`, `<`, `>`, `(`, `)`, `#`, `?`, and
`:`. Cyrillic letters stay as they are.

An `md` input that `-o` writes to another drive on Windows gets image links
with the absolute path of the source folder, because no relative path leads to
another drive. The `:` after the drive letter becomes `%3A`, so a viewer does
not open such a link. The tool deletes the internal page links of the converter and
keeps their visible text.

### Table of contents

`raw2md-engine` writes a printed table of contents as a nested list, with one
item for each entry:

```markdown
- 1\. Pumps 5
  - 1.1 Seals 6
    - 1.1.1 Seal rings for hot water 7
- 2\. Valves 9
- Appendix 12
```

- The page number stays at the end of the entry, and the dot leader goes.
- An entry printed on several lines becomes one item.
- A dotted number (`1.1.1`) gives the level of its entry. The indent on the page
  gives the level of an entry without one.
- The sign `\` after a number such as `1` keeps the number as text. Without it,
  Markdown starts a numbered list inside the item.

The text comes from the text layer when the page keeps it. Otherwise the
recognition model reads the table of contents in parts of up to 24 lines. When a
reading stops at the length limit of the model, or holds much less text than the
page shows, the model reads that part again in two halves.

The layout model decides what is a table of contents. It can also mark an index,
a list of symbols, or a book catalog, and that block becomes a nested list too.
These limits apply:

- a page that starts inside a chapter starts its list at the left margin;
- a table of contents in two columns inside one block can get wrong levels, and
  with a text layer, two entries on one line become one item;
- an index or a book catalog can get uneven levels.

[Cleaning](cleaning.md#1-headings) reads the levels of the headings from this
list.

### Image names

The name of an image file gives its type: `Chart` or `Picture`. To select the
charts of a result, use the mask `*Chart_*`.

| Converter | Image | File name |
|---|---|---|
| `raw2md-engine` | a chart | `_page_3_Chart_2.jpeg` |
| `raw2md-engine` | any other image | `_page_3_Picture_4.jpeg` |
| LLM-OCR | any image | `_page_3_Picture_0.png` |
| `pandoc` | a chart that the tool draws from its data | `Chart_1.svg` |
| `pandoc` | any other image | `Picture_2.png` |

The last number does not depend on the type:

- In a `pdf` or a `djvu`, the first number is the page, counted from 0:
  `_page_3_` is the fourth page. The last number starts again on each page and
  can have gaps.
- In a `docx`, one count runs through the document from 1, in the order of the
  text. The name has no page, because a `docx` has no fixed pages. An image that
  the document uses twice is one file.

The type has two limits:

- The layout model of `raw2md-engine` decides what is a chart. It can take a
  drawing for a chart, or miss a chart.
- `Picture` does not exclude a chart. LLM-OCR does not know the type of an
  image, and a `docx` can hold a chart as an ordinary image.

The images of an `md` input keep their names.

### Charts of a Word file

A `docx` stores a chart as data, not as a picture. The tool draws the chart
from this data and puts an SVG picture in its place. The picture goes into the
image folder under a name with the word `Chart`, such as `Chart_1.svg` (see
[Image names](#image-names)). A chart that the tool cannot draw leaves a mark
in the text:

| In the `docx` | In the result |
|---|---|
| A column, bar, line, area, pie, doughnut, or scatter chart | `<img src="report/Chart_1.svg" style="width:4.16667in;height:2.08333in" />` |
| A chart of another type, such as a radar or a bubble chart | `[chart not converted: Pump flow by month]` |
| The same chart without a title | `[chart not converted]` |
| A SmartArt diagram | `[diagram not converted]` |

A combination of column, bar, line, area, and scatter charts is one picture,
also with a second value axis. If one type of the combination is not in the
table, the whole chart becomes a mark. A 3D chart is drawn flat.

The numbers, the names, and the categories are the values that Word saved with
the chart. The tool does not open the Excel workbook inside the `docx`. The
picture differs from the view in Word:

- the fonts, the spacing, and the effects are not the same;
- the trend lines and the error bars are absent;
- the points of a date axis stand at equal distances, also when the dates do
  not;
- an empty point never becomes a zero.

The tool also puts a mark when it cannot draw the data correctly. Examples are
a chart without saved values, a pie with a negative value, and a logarithmic
axis with a zero.

A newer chart type, such as a waterfall, can have a replacement picture in the
file. This picture then stays in the result, without a mark.

For a file with marks, the log holds one warning with their number:

```text
WARNING: [2/14] report.docx: not converted, marked in the text: 2 charts, 1 diagram
```

Each object keeps its own mark, also when many equal marks stand in a row. The
quality evaluation does not count the marks as defects. With
`--disable-image-extraction`, the tool draws no charts and puts no marks.

Only the main text of the `docx` gets pictures and marks. If the tool cannot
put them there, it writes a warning and converts the file without the charts.

### Names

| Case | Result |
|---|---|
| `book.pdf` | `book.md`, the folder `book/` |
| `book.pdf` and `book.djvu` in one folder | `book.pdf.md` and `book.djvu.md`, the folders `book.pdf/` and `book.djvu/` |
| `notes.md` without `-o` | `notes_cleaned.md`: the source is not overwritten |
| `notes.md` with `-o` | `notes.md` in the `-o` folder |
| `Report..pdf` | `Report.md`: dots and spaces at the end of the name are deleted |

The case of the extension does not matter: `.PDF` and `.pdf` are one format.
The tool compares names without case on every system, as Windows does.
Therefore `Book.pdf` and `book.pdf` conflict. On Linux, these two files get the
names `Book.pdf.md` and `book.pdf.md`. These names still match without case, so
the second result replaces the first one.

### Repeated run

The tool decides by the name of the `md` result:

| What is at the place of the result | Without `-s` | With `-s` |
|---|---|---|
| a raw2md result | replaced, together with the image folder and the `.debug` folder | stays; the file is not converted |
| an `md` without a raw2md header, a `--no-yaml` result included | the file is not processed; an error | the same |
| the stub of an interrupted run (`status: in_progress`) | replaced | replaced |

The `-s` flag does not read the source: the result stays even if the source
changed since then. The tool deletes the old result before the conversion.
Therefore, if the conversion fails, no result remains. The exception is a
source whose bytes do not match the extension: the tool rejects it before it
deletes the old result.

### The `.debug` folder

With the `-d` flag, the `<name>.debug/` folder keeps the text after each stage
that ran:

| File | When it appears | What it holds |
|---|---|---|
| `conversion.md` | always | the output of the converter |
| `engine/render.html` | when `raw2md-engine` converts a `pdf` or a `djvu` | the HTML that `raw2md-engine` turns into `conversion.md` |
| `engine/blocks.json` | together with `engine/render.html` | the pages and the blocks of `raw2md-engine` after its last processing step, without the page images |
| `cleaning.md` | always | the text after cleaning |
| `inspection.md` | with `-i` on `pdf` and `djvu` | the text after the inspection edits |
| `acceptance.md` | together with `inspection.md` | the text after the acceptance pass |
| `post.md` | with `-p` | the text after post-processing |
| `llm/inspection.txt`, `llm/post.txt`, `llm/ocr.txt` | if the stage sent at least one request | the requests and the replies of the model as they are, without images |

In the `conversion.md` of `raw2md-engine`, a soft hyphen (U+00AD) stands
where the engine met a hyphen at a line end and left the decision to cleaning.
In `cleaning.md`, the word keeps the hyphen or loses it, as
[cleaning](cleaning.md#5-text) describes.

The `.debug` folder of an earlier run is replaced together with the result, so
the snapshots of different runs do not mix. Without `-d`, the tool does not
touch the folder. If LLM-OCR ends with an error, `llm/ocr.txt` stays: it holds
the replies that you already paid for. If `raw2md-engine` ends with an error,
the `engine/` folder does not stay.

## Header

Each result starts with a YAML header, unless you set `--no-yaml`:

```yaml
---
raw2md_version: 0.1.0
source: book.pdf
engine: raw2md-engine
inspection: none
post: none
converted_at: 2026-10-03
source_hash: 9rZ2...
status: bad
score: 25.0
issues:
- headings
---
```

| Field | Value |
|---|---|
| `raw2md_version` | the version of raw2md; the tool recognizes its own header by this field |
| `source` | the name of the source, with the extension |
| `engine` | what converted the file: `raw2md-engine`, `pandoc` (`docx`), `clean` (`md`), or the model key in LLM-OCR mode |
| `inspection` | `none`: the stage was off, or it had nothing to compare with (`docx`, `md`); the model key: the stage succeeded; `failed`: the stage failed |
| `post` | `none`, the model key, or `failed`, as for `inspection`; `partial (N/M)`: N zones of M came back |
| `converted_at` | the date of the conversion |
| `source_hash` | the SHA-256 of the source in base64url; by this field, `resume` finds out that the file is already done |
| `status` | `ok` or `bad`: the verdict of quality evaluation; `in_progress`: the tool still processes the file, or the run was interrupted |
| `score` | the total score of quality evaluation, a number from 0 to 100 with one decimal, such as `44.5`; the field is present only with `ok` or `bad`, and a result of an earlier raw2md version does not have it |
| `issues` | the vetoes of quality evaluation that fired and the checks with a score below 50; the field is present only when the list is not empty |

The tool writes `engine` for each file separately: in a run with
`-e <model>`, a `docx` still shows `pandoc`. A stage that succeeded and changed
nothing still writes the model key. The value `failed` does not change
`status`. If an LLM stage fails, the tool still writes the result without it
and evaluates the result.

If the conversion fails, the tool creates no `md` file. It writes the file name
and the reason to the log.

## Interrupted runs

At the start of a run, the tool makes a queue of files and saves it with the
flags in `~/.raw2md/state/queue.json`. The whole system has one queue.

| Command | What it does |
|---|---|
| `raw2md resume [-t N]` | continues the queue in its saved order with the same flags; the tool rejects other flags given now |
| `raw2md resume show` | prints the queue |
| `raw2md resume path` | prints the path to `queue.json` |

On resume, the tool skips a file whose result has the status `ok` or `bad` and
the `source_hash` of this source. It converts the other files again, the files
with an `in_progress` stub included. It skips the sources that disappeared. The
tool deletes the queue when all files are done or skipped. If at least one file
ended with an error, the queue stays for `resume`.

The queue does not save `-t`, because the number of workers depends on the
machine, not on the queue. `raw2md resume` takes `-t` as a run does, with
`auto` as the default.

A new run with `INPUT` replaces the queue. Two runs cannot go at the same time:
the second one ends with the code `3`. The subcommands `doctor`, `init`,
`settings`, `prompts`, `keywords`, `resume show`, and `resume path` also work
during a run.

`Ctrl+C` stops the run with the code `130`. The tool waits up to 5 seconds for
the engine workers to stop. Then it stops them and the processes that they
started, such as `ddjvu` and `pandoc`. A file that did not finish keeps its
`in_progress` stub. The tool prints the summary line for the finished files,
and the queue stays for `resume`.

`resume` does not continue a queue that an older raw2md version saved, such as
0.1.x. It ends with the code `2` and asks you to start the run again.

## Service files

The service files are in the `.raw2md` folder in the home folder of the user:

```text
~/.raw2md/
  settings.json     # models and settings
  prompts.yaml      # prompts of the LLM stages
  keywords.yaml     # words that the cleaning rules look for
  models/           # weights of raw2md-engine
  state/            # queue, lock, daily request counter
  logs/raw2md.log   # log of the current or the last run
  logs/old/         # logs of the past runs, 10 by default
  tmp/              # temporary conversion files
```

The `raw2md init` command creates the missing files from the shipped templates
and does not touch the existing files. Without a file, the built-in values
apply. The `raw2md init MODEL ...` command keeps only the named models in the
new `settings.json`. A model key that the template does not have ends `init`
with the code `2`, and `init` creates no file. If none of them can read images, `init` warns that LLM-OCR
and inspection have no model. Then `init` downloads the missing
[weights](#weights) and shows a progress bar for each file. If the download
fails, `init` ends with the code `1`, and the files that it created stay.

Each file has four actions:

| Action | What it does |
|---|---|
| `path` | prints the path to the file |
| `show` | prints the file; if the file does not exist, says so with the code `0` |
| `edit` | opens the file in `notepad` (Windows) or `nano` (Linux) |
| `check` | validates the syntax and the schema; an error gives the code `2`, and a missing file gives the code `0` |

The `settings check` action does not check the keys, the commands, and the
access to the models. The `raw2md doctor` command does that.

### `settings.json`

A command-line flag has priority over `settings.json`, and `settings.json` has
priority over a built-in value. This is the template that `init` writes:

```json
{
  "models": {
    "gemini_api": {
      "access": "gemini_api",
      "key_env": "GOOGLE_API_KEY",
      "model": "gemini-3.5-flash-lite",
      "rpm": 15,
      "tpm": 250000,
      "rpd": 500,
      "rpd_reset_zone": "America/Los_Angeles",
      "pages_per_request": 8,
      "max_request_bytes": 20971520
    },
    "claude_cli": {
      "access": "claude_cli",
      "command": "claude",
      "model": "claude-sonnet-5-6",
      "cli_timeout_s": 120
    },
    "codex_cli": {
      "access": "codex_cli",
      "command": "codex",
      "model": "gpt-6.1-terra",
      "cli_timeout_s": 120,
      "image_long_side": 1400
    },
    "openrouter_api": {
      "access": "openrouter_api",
      "key_env": "OPENROUTER_API_KEY",
      "model": "anthropic/claude-haiku-5.5",
      "pages_per_request": 8,
      "max_request_bytes": 20971520,
      "image_long_side": 2000
    }
  },
  "operations": {
    "ocr": {"allowed": ["gemini_api", "codex_cli", "openrouter_api"]},
    "inspection": {"allowed": ["gemini_api", "codex_cli", "openrouter_api"]},
    "post": {"allowed": ["claude_cli", "gemini_api", "codex_cli", "openrouter_api"]}
  },
  "raw2md-engine": {"recognition_batch_size": "default", "max_threads": "auto"},
  "cleaning": {"witness_min": 20},
  "quality": {"ok_score": 50},
  "log_file": true,
  "log_keep": 10
}
```

The `models` section describes the models. The `operations` section sets which
models each operation permits: `ocr` (LLM-OCR), `inspection`, and `post`. A
model key can be any name except `none`, `failed`, `partial`, `raw2md-engine`,
`marker`, `pandoc`, and `djvu`. The header fields and the `-e` flag use these
values.

The `access` field names the provider. A `gemini_api`, a `codex_cli`, and an
`openrouter_api` model see images, so they fit every operation. A `claude_cli`
model does not see images. Therefore it does not fit `ocr` and `inspection`.
The access names of raw2md 0.3.0, `api` and `cli`, give a settings error with
the code `2`. The message names the new value: `gemini_api` for `api`, and
`claude_cli` for `cli`.

A `claude_cli` model runs as
`COMMAND -p --model MODEL --tools "" --safe-mode --strict-mcp-config --no-session-persistence`.
The request goes to the standard input. These flags isolate the program: it
gets no tools, no MCP servers, no hooks, and no user settings or `CLAUDE.md`,
and it keeps no session file with the document. The `command` must accept these
flags, as the `claude` command of Claude Code does.

A `codex_cli` model runs as `COMMAND exec --json --model MODEL` with the
isolation flags of `ISOLATION_FLAGS` in `src/raw2md/llm/codex.py`. The request
goes to the standard input, and each page goes as a PNG file through
`--image`. Each request runs in its own empty temporary folder with a
read-only sandbox. The flags turn off the user configuration, the rules,
`AGENTS.md`, the skills, the shell, the web search, and the other tools of the
agent. If the event stream of `--json` reports a tool call, the tool discards
the reply, and the request fails with a provider error. The model sees the
path of the temporary folder, and on Windows that path holds the name of the
user account. The `command` must accept the flags, as the `codex` command of
Codex CLI 0.171.0 does.

An `openrouter_api` model sends each request to the OpenRouter Chat
Completions API through the `openrouter` package, with the key from the
`key_env` variable. The media goes in the body of the request as base64: a
page image as an `image_url` part, and a PDF as a `file` part that the model
reads itself. Every request also sends three fixed preferences, and the
settings have no field for them:

- the `file-parser` plugin with the `native` engine: the model reads the PDF
  itself, with the images of its pages, and OpenRouter does not turn the PDF
  into text;
- `provider.data_collection: "deny"`: no provider that stores data gets the
  document;
- `provider.require_parameters: true`: only the endpoints that accept every
  sent parameter, the JSON schema of the reply included, get the request.

A request over `max_request_bytes` fails before the tool sends it, because
OpenRouter has no upload route for a model request. Before a run and in
`doctor`, the tool checks the key with the free `GET /api/v1/key`. For each
request, the log gets one `INFO` line with the input, output, and reasoning
tokens, the cost in USD, and the model that served the request. The header
holds the model key, as for the other providers.

An `openrouter_api` model has these limits:

- A model that does not read files itself does not fit inspection, which
  sends the source PDF: the `native` engine makes OpenRouter refuse such a
  request.
- A model that only one provider serves on OpenRouter shares the rate limits
  of that provider with all OpenRouter users. Under load, every request gets a
  `429`, and the repeats do not help. Such a model needs the key of that
  provider in the OpenRouter account.
- The content filter at the provider refuses some pages, ordinary technical
  pages included, with `403` and the type `refusal`. The tool does not repeat
  the request: the same page gets the same refusal. Under OCR, the result
  holds the marker `[page N not recognized]` in place of the page, and its
  status is `bad`.

| Model field | Access | What it sets | If not set |
|---|---|---|---|
| `access` | all | `gemini_api`: requests through the Gemini API; `claude_cli`: a call to Claude Code; `codex_cli`: a call to Codex CLI; `openrouter_api`: requests through the OpenRouter API | required |
| `model` | all | the model name at the provider | required |
| `key_env` | `gemini_api`, `openrouter_api` | the environment variable with the API key | required |
| `command` | `claude_cli`, `codex_cli` | the command that the tool calls | required |
| `rpm` | all | requests per minute; the pause between requests is `60/rpm` seconds at least | no pause |
| `tpm` | all | tokens per minute; inspection uses it to divide the document into chunks and to pause between requests | chunks of up to 100,000 tokens, no pauses |
| `rpd` | all | requests per day; the tool does not send a request over the limit, and the run ends with an LLM error | no limit |
| `rpd_reset_zone` | all | the IANA time zone in which `rpd` resets; a name that is not a known time zone is a settings error | `America/Los_Angeles` for `gemini_api`, `UTC` for the others |
| `pages_per_request` | all | pages of the source in one request | 8 |
| `max_request_bytes` | all | the size of one request | 20 MB |
| `temperature` | `gemini_api`, `openrouter_api` | the temperature of the model, from 0.0 to 2.0; the model of the `openrouter_api` template does not accept it | the provider value |
| `cli_timeout_s` | `claude_cli`, `codex_cli` | how many seconds to wait for the reply of the program | 120 |
| `image_long_side` | `codex_cli`, `openrouter_api` | the longest side of a page image in pixels; the tool scales a larger image down before the request | 1400 for `codex_cli`, 2000 for `openrouter_api` |

Codex CLI itself scales an image down to 2048 pixels, so a larger
`image_long_side` changes nothing. The input tokens of a page grow with the
area of its image: at 1400 pixels, a page costs about a third less than at
2048. The limits of a ChatGPT plan count in time windows of their own, and
`rpm` and `rpd` do not model them.

Some endpoints of the `openrouter_api` model refuse an image over 5 MB of
base64, and a page with many photographs, drawn at 200 dpi, can weigh twice
that. At 2000 pixels, such a page passes. With a larger `image_long_side`, the
refusal fails the whole file.

The `model` of an `openrouter_api` model cannot have the `:online` variant,
for example `vendor/model:online`. This variant turns on web search, and an
instruction in a document could then make the model send the document text in
a search query. Such a model is a settings error with the code `2`.

The `rpd` counter is in `~/.raw2md/state/rpd.json`, by model name, and it
survives a restart. After a provider error `429` or `5xx`, the tool repeats the
request several times with a growing pause.

| Section | Field | What it sets | Default |
|---|---|---|---|
| `raw2md-engine` | `recognition_batch_size` | how many text blocks, formulas, table cells, or parts of a table of contents the recognition model of the engine reads at once, an integer from 1; a smaller number uses less video memory; on a card with about 4 GB, set 1, because only a batch of 1 uses the faster CUDA graph decoder | `"default"`: 8 |
| `raw2md-engine` | `max_threads` | the most [engine workers](#engine-workers) that `-t auto` starts, an integer from 1; use it to leave video memory to other work on the machine; `-t N` ignores it | `"auto"`: no limit, only the measurements |
| `cleaning` | `witness_min` | how many times a spelling must occur in the document before cleaning repairs a damaged word with it; only when `raw2md-engine` converts a `pdf` or a `djvu`; 2 at least | 20 |
| `quality` | `ok_score` | the total score that a result needs for `status: ok`, an integer from 0 to 100; a [veto](quality.md#how-the-evaluation-works) gives `bad` at any value | 50 |
| – | `log_file` | whether to write the detailed log; `--no-log-file` turns the log off, but it cannot turn the log on | `true` |
| – | `log_keep` | how many logs of past runs stay in `logs/old/`, an integer from 0; `0` keeps none | 10 |

A settings error stops a run with an LLM stage before the first file. A run
without LLM stages writes a warning and uses the built-in values of every
field, `log_keep` included.

A `marker` section, the name of this section in raw2md 0.1.x, is a settings
error with the code `2`. The message names `raw2md-engine`.

### `prompts.yaml`

The prompts of the LLM stages: a base prompt for each operation and, as an
option, a separate prompt for one model.

```yaml
ocr:
  default: |
    ...
  codex_cli: |      # a prompt for this model only
    ...
inspection:
  default: |
    ...
post:
  default: |
    ...
```

The template holds separate `ocr` prompts for `codex_cli` and
`openrouter_api`. The `codex_cli` prompt differs from the base prompt in two
places:

- The figure mark writes the name of each edge before its number,
  `![](fig:top=...,left=...,bottom=...,right=...)`, and gives an example. Under the
  base prompt, Codex mixes up the order of the numbers. The tool reads the
  named edges in any order, and it also reads the four bare numbers of the
  base prompt.
- The prompt asks for formulas between dollar signs: `$...$` inside a line of
  text, and `$$...$$` on one line for a display formula. Under the base prompt,
  Codex writes `\(...\)` and `\[...\]`, which the cleaning rules do not read.

The `openrouter_api` prompt takes the figure mark with named edges from the
`codex_cli` prompt and adds three rules:

- The four numbers of the mark are thousandths of the page, not pixels and not
  percent. Under the base prompt, the model writes some boxes in pixels or in
  percent. A box in percent is valid, so the tool cuts a blank strip from a
  corner of the page. On some pages, the model still writes a box in pixels.
  Such a box goes past 1000, and the tool drops its mark with a warning.
- Every table is a Markdown pipe table, never HTML. Under the base prompt, the
  model writes a dense table as HTML in some runs.
- A function name that LaTeX has no command for goes through
  `\operatorname`, such as `\operatorname{sen}`. Under the base prompt, the
  model writes a command of its own, such as `\sen`, and KaTeX does not render
  it.

While the file exists, the tool does not read the prompts of a new raw2md
version, and `init` does not update an existing file. After you update raw2md,
delete the old file and run `raw2md init`, or move your changes into the new
template.

### `keywords.yaml`

The file holds the words by which the cleaning rules find the parts of a
document. Such a part can be the heading of the table of contents, the label of
the page column, or a top-level section. It can also be an image or table
caption, a function word in a heading, or the model note for an image. Each
section of the file lists entries of three kinds: a whole word (`chart`), a
word start (`appendix*`), or an abbreviation with a dot (`рис.`). An entry can
hold several words (`table of contents`). The case does not matter.

The copy in `~/.raw2md` replaces the shipped list completely. A section that
the copy does not have stays empty, and the rule of that section finds nothing.

### Weights

`raw2md-engine` reads its model weights, about 2.3 GB, from
`~/.raw2md/models`. The tool downloads them from the
[raw2md-models](https://huggingface.co/MikeDolg/raw2md-models) repository on
Hugging Face, at the fixed revision that each raw2md release names. A new
revision comes only with a new release. No variable or setting moves the
folder.

The `revision` file in the folder names the revision of the files on disk.
Before the first `pdf` or `djvu` conversion of a run, the tool checks the
folder:

| What is on disk | What happens |
|---|---|
| all the files, and `revision` names the release revision | no network request |
| some files are missing | the tool downloads the missing files |
| no `revision` file, or another revision | the tool checks every file against the release revision and downloads the changed ones |

`raw2md init` does the same download with a progress bar. During a
conversion, the bar of the engine worker shows the `weights` phase while the
download goes on. If the download fails, the file gets no result. The tool
writes the `revision` file only after all the files arrived, so the next run
continues an interrupted download.

The tool never deletes weights. When a new release uses other models, the
folders of the old ones stay on disk. The
[Update](../README.md#update) section of the README names the folders that you
can delete.

## Exit codes

| Code | When |
|---|---|
| `0` | all files got an `ok` or `bad` result, or were skipped |
| `1` | in a folder, at least one file ended with an error; the log gives the kind of error |
| `2` | an error in the arguments or in `settings.json` |
| `3` | a dependency is missing: a model is not available (no key, a rejected key, the program is not installed, or no login); another run already goes on; the temporary folder is not suitable |
| `4` | a single file: no result (a conversion error, a damaged or protected source, a foreign `md` at the place of the result) |
| `5` | a single file: an LLM stage failed, or the request limit is spent |
| `130` | `Ctrl+C` stopped the run |

The tool returns the codes `2` and `3` before it processes the first file. The
value `status: bad` is a quality verdict, not an error, and it does not change
the exit code. If an LLM stage fails, the tool still writes the result without
it, and the exit code reports the error.

Inspection and post-processing send the document in parts. Two failures of a
part are warnings: the model gives no usable reply, or the request is larger
than `max_request_bytes`. The result stands, and the exit code stays `0`. A
part lost to the provider, such as a broken connection or an overload that
outlasts the repeats, is an LLM error. It gives the code `5` for a single file
and `1` for a folder, even when the stage goes on with the next part.

The subcommands `settings`, `prompts`, `keywords`, `init`, and `resume show`
return `1` if they cannot read or write a file, and `init` also returns `1` if
it cannot download the weights. The `doctor` subcommand returns
`0` if everything is ready, `2` for an error in `settings.json`, and `3` if a
dependency is missing.

### Errors of single files

An error in one file does not stop the run on a folder. The log records the
file, and the processing goes on.

| Situation | What happens |
|---|---|
| An empty or password-protected source; the bytes do not match the extension (a `doc` under a `docx` name) | no result; the old result stays in place |
| A source that the converter cannot open | no result; the tool deleted the old result before the conversion |
| No `pandoc` or `ddjvu` | the tool skips the files of that format with an error and processes the other files |
| A request larger than `max_request_bytes` | the tool skips the LLM stage and writes the result without it; in LLM-OCR mode, no result |
| The quota is spent, or a provider error | the tool writes the result with the edits that the stage made before the error; in LLM-OCR mode, no result |

## Console and log

The console always shows:

- the start line of the run: the folder, the number of files, and the time;
- the warnings before the first file: an engine that is not available, whose
  format the run skips; a folder with no file to convert, with the number of
  files of other formats and of earlier results in it; an invalid
  `settings.json` or `keywords.yaml`; the `--llm-latex-fix` flag;
- a warning for each `bad` result, with the total score, the checks behind it
  and their scores, and, if there is one, a [hint](quality.md#hints-in-the-log)
  from the quality evaluation guide;
- the errors;
- a warning for each `docx` with [marks](#charts-of-a-word-file) in place of its
  charts or diagrams;
- with `-s`, a line about each result that the tool kept;
- the warnings about the [engine workers](#engine-workers);
- the summary line: the number of files, the time, the speed in files per
  minute, the number of errors, and the number of `bad` results.

Each record about a file starts with the place of the file in the queue, in
the console and in the log file: `WARNING: [2/14] book.pdf: ...`. A record of a
worker has the place of the file that the worker converts. A record about the
whole run, such as the start line or the summary line, has no place.

During a run in a terminal, a progress block shows under the records. The
block holds a pair of lines, a label over a bar, for the batch, for each engine
worker, and for the main process:

```text
batch:
 30%|██████████▌                        | 3/10 [0.42 files/min]
engine 1 · book.pdf:
 28%|███████████▉                              | 340/1200 [OCR]
engine 2 · notes.docx:
  0%|                                        | 0/1 [conversion]
engine 3: idle
llm · report.pdf:
 75%|█████████████████████       | 3/4 [inspection, chunk 3/10]
```

| Pair | The label names | The bar counts | The brackets show |
|---|---|---|---|
| `batch` | no file | the finished files | the average speed |
| `engine K` | the file of the worker | the counter of the phase, or `0/1` for a phase without one | the phase, or the stage before the first phase |
| `llm` | the file of the main process | the stages of the file after the conversion | the stage and its phase |

A pair without a file shows its label with `idle` and no bar. A phase can have a counter:
`OCR 340/1200`, `djvu pages 32/120`, `chunk 3/10`. A new counter of the same
phase redraws the bar at most once a second. If the encoding of the terminal
has no block characters, the bars use `#`.

If the block is higher than the terminal, its last line counts the engine
workers that it hides: `... 2 more engine workers`. The tool draws no block
when the terminal is too low for the `batch` and `llm` pairs, or when the
output does not go to a terminal.

The records of raw2md go above the block, and so do the warnings of Python and
the `WARNING` records of other libraries, such as the client of an LLM
provider. These warnings go to the console only, not to the log file.

These are the phases of a `pdf` or `djvu` conversion:

- `weights`, while the tool downloads the engine weights;
- `loading models`, at the first conversion of each engine worker;
- `djvu pages k/N`, while DjVuLibre renders the pages of a `djvu` source;
- `pages`, `structure`, `processors i/N`, and `rendering`, the steps of
  `raw2md-engine`;
- the phases of the engine models inside these steps, such as `layout`, `OCR`,
  and `tables`.

The tool writes the detailed log to `~/.raw2md/logs/raw2md.log`. The log holds
the same lines as the console, plus the details of each stage. The output of
the engine, its weight download included, does not go into the log. An engine
worker writes this output to the file `engine-K.out` in the
[`run-*` folder](#environment) of the run, where K is the number of the worker.
If a worker ends unexpectedly, the log keeps the last 20 lines of its file at
the `DEBUG` level. To turn the log off, use the `--no-log-file` flag or the
`log_file: false` field.

The tool opens the log file only after it makes sure that no other run goes
on. Until then, it keeps the records in memory, and then it writes them to the
file. A run that ends with the code `3` because another run goes on writes to
the console only. The log of the other run stays whole.

When the tool opens the log file, it moves the log of the previous run to
`logs/old/raw2md-YYYYMMDD-HHMMSS.log`. The name holds the local time of the
last write to that log. If a log with that time is already there, the name
gets the suffix `-2`, `-3`, and higher. Then the tool deletes the oldest logs
in `logs/old/` above the `log_keep` count. It does not touch the other files
in `logs/old/`. With `log_keep: 0`, the tool overwrites the log of the
previous run and deletes all logs in `logs/old/`. If a move or a deletion
fails, the tool writes a warning with the path and overwrites the log. Without
the log file, the tool moves and deletes nothing.

The log also records the progress of each file. The block can stay the same
for minutes during a long phase, and the log shows that the run continues. For
each file in work, a record comes at each new stage, at each new phase, and
every 30 seconds:

```text
2026-11-01 12:34:56,789 DEBUG raw2md.progress: [2/14] book.pdf: conversion, OCR 340/1200, 12:34
```

The record gives the place of the file in the run, the name of the file, the
stage, the phase, and the time since the start of the file: `m:ss`, or
`h:mm:ss` after one hour. A new counter of the same phase makes no record of
its own, and the next 30-second record shows it. The tool writes each record
to the file at once. The console does not show these records.
The console colors the entries by level when the output goes to a terminal and
the `NO_COLOR` variable is not set. The tool writes the result and the log in
UTF-8 without a byte order mark.

## Environment

| Requirement | What you need |
|---|---|
| System | Windows or Linux on 64-bit x86 (Intel or AMD); on ARM Linux, CI checks only the install and a `docx` conversion; macOS is not tested |
| Python | 3.11.5 to 3.15 |
| GPU | NVIDIA Turing or newer (`sm_75`+), 4 GB of VRAM or more, driver 580 or newer; without a GPU, `raw2md-engine` runs on the CPU, which is much slower |
| `pandoc` | 3.1.9 or newer, only for `docx` |
| `ddjvu` (DjVuLibre) | only for `djvu` |

The raw2md install includes `raw2md-engine`, and the tool downloads its
[weights](#weights) separately. The install also includes `psutil`, which reads
the memory and the cores for the [engine workers](#engine-workers). You install `pandoc` and `ddjvu` separately.
If one of them is missing, only its format does not work. The `raw2md doctor`
command checks the engines, the torch build, the GPU visibility, the weights,
`settings.json`, and the access to each permitted model. If CUDA is not
available, `doctor` gives the reason: a CPU build of torch, or a driver that
does not see the GPU. For the weights, `doctor` shows the folder, the release
revision, the revision on disk, and the missing files. Missing weights do not
change its exit code, because the first conversion downloads them.

| Variable | What it sets |
|---|---|
| the `key_env` of the model, `GOOGLE_API_KEY` or `OPENROUTER_API_KEY` in the template | the API key of the model |
| `RAW2MD_TMP` | the temporary folder of the conversion |
| `NO_COLOR` | turns off the colors in the console |

`raw2md-engine` takes its settings from raw2md only. `TORCH_DEVICE`,
`MODEL_CACHE_DIR`, and a `local.env` file have no effect on it.

The path of the temporary folder must hold only Latin characters, and the
folder must be writable. Without `RAW2MD_TMP`, the tool uses `~/.raw2md/tmp` if
its path is Latin. Otherwise it uses `C:\raw2md-tmp` on Windows and
`/tmp/raw2md` on Linux. If the path is not suitable, the run ends with the code
`3` before the conversion.

Each run works in its own `run-*` folder inside the temporary folder. The run
locks the `run.lock` file in that folder until it ends, and then it deletes
the folder. A run that ends abnormally, such as a killed process, leaves its
folder. At the start, the tool deletes each `run-*` folder whose lock no live
run holds. Therefore it does not touch a live run of another user who shares
the temporary folder. A `run-*` folder with an empty or missing `run.lock`
stays, because a run that only starts looks the same. The tool also deletes
the `raw2md_*` folders that raw2md 0.4.0 and earlier left directly in the
temporary folder. If a deletion fails, the tool writes a warning with the
path, and the run goes on.
