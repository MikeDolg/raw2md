<h1 align="center">
  <img src="https://raw.githubusercontent.com/MikeDolg/raw2md/main/docs/assets/raw2md-logo.svg" alt="raw2md" width="420">
</h1>

<p align="center">
  <a href="https://github.com/MikeDolg/raw2md/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/MikeDolg/raw2md/ci.yml?branch=main&label=CI" alt="CI"></a>
  <a href="https://codecov.io/gh/MikeDolg/raw2md"><img src="https://img.shields.io/codecov/c/github/MikeDolg/raw2md" alt="Coverage"></a>
  <a href="https://pypi.org/project/raw2md/"><img src="https://img.shields.io/pypi/v/raw2md" alt="PyPI"></a>
  <a href="https://pypi.org/project/raw2md/"><img src="https://img.shields.io/pypi/pyversions/raw2md" alt="Python"></a>
  <img src="https://img.shields.io/badge/platform-Linux%20%C2%B7%20Windows-blue" alt="Linux · Windows">
  <a href="https://github.com/MikeDolg/raw2md/blob/main/LICENSE"><img src="https://img.shields.io/github/license/MikeDolg/raw2md" alt="License"></a>
</p>

```bash
uv tool install raw2md --torch-backend cu132
```

**raw2md** is an open-source Python command-line tool that converts PDF, DjVu, and DOCX documents into clean Markdown for retrieval-augmented generation (RAG) and other large language model (LLM) pipelines. It recognizes PDF and DjVu with its own engine `raw2md-engine`, which is based on `marker` 1.10.2 by Datalab. It converts DOCX with `pandoc`. Deterministic rules then repair the defects in headings, tables, formulas, lists, and text. Markdown from another converter goes through the same cleaning. The rules use no LLM, so the same input always gives the same cleaned text.

`raw2md-engine` runs on a low-end GPU: 4 GB of video memory is enough, for example on an NVIDIA T1200 laptop card. On the MPDocBench-Parse benchmark, raw2md without the LLM stages gets an Overall score of 73.32.

Two optional LLM stages repair what the rules leave: inspection corrects recognition errors against the source pages, and post-processing repairs damaged markup.

## Why raw2md?

raw2md is built for large, mixed collections of long documents:

- The tool focuses on the structure of the document: the heading levels, the tables, the lists, and the formulas. A RAG pipeline can then split the text by sections.
- One command converts a whole folder. The tool picks the engine for each format: `raw2md-engine` for PDF, `pandoc` for DOCX, and DjVuLibre with `raw2md-engine` for DjVu.
- A rule does not guess: it leaves an ambiguous defect in place and reports it.
- Each result starts with a header that holds a quality score from 0 to 100 and a verdict. The verdict is `ok` at a score of 50 or more by default, and `bad` below 50 or after a severe defect. The verdict shows which files need a review.
- Without the LLM stages, the documents do not leave your machine.
- An interrupted run continues with `raw2md resume` and skips the finished files.

## What's the impact?

These are the scores of raw2md 0.4.0 without the LLM stages on the full [MPDocBench-Parse](https://arxiv.org/abs/2605.22100) set. The columns and the number format are the same as in the leaderboard of the benchmark:

| Model | Overall | Text Edit | Truncated Text Edit | Formula CDM | Table TEDS | Truncated Table TEDS | Figure F1 | Read Order | Heading TEDS |
|---|---|---|---|---|---|---|---|---|---|
| raw2md 0.4.0 | 73.32 | 0.107 | 0.181 | 82.78 | 71.20 | 67.82 | 66.45 | 0.204 | 47.61 |

The three edit distances (Text Edit, Truncated Text Edit, and Read Order) are better when they are lower. The other columns are on a 0–100 scale and are better when they are higher. Overall is the mean of the eight task scores, with each edit distance `x` counted as `(1 − x) · 100`. The edit distances of 0.4.0 use the `edit_whole` aggregate of the scorer, and the leaderboard uses other aggregates. These three scores and the Overall are therefore not directly comparable with the leaderboard. The [benchmark results](https://github.com/MikeDolg/raw2md/blob/main/benchmarks/README.md) give every metric, the scores on the English part, and the way to run the benchmark.

The benchmark, however, tells only part of the story: raw2md is designed primarily for long, complex documents. The [examples](https://github.com/MikeDolg/raw2md/tree/main/examples) show how it copes with entire books:

| Result      | Source type      | Pages | Engine   | Source   |
|-------------|------------------|-------|----------|----------|
| [`book.md`](https://github.com/MikeDolg/raw2md/blob/main/examples/book.md) | scanned PDF | 344 | `raw2md-engine` | [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Elementary_mechanism-_a_textbook_for_students_of_mechanical_engineering_(IA_cu31924031203742).pdf) |
| [`thesis.md`](https://github.com/MikeDolg/raw2md/blob/main/examples/thesis.md) | born-digital PDF | 230 | `raw2md-engine` | [University of Cambridge](https://www.repository.cam.ac.uk/items/04ec45a9-4b8b-4ece-b848-7806d4636412) |
| [`report.md`](https://github.com/MikeDolg/raw2md/blob/main/examples/report.md) | DOCX | – | `pandoc` | [University of Derby](https://derby-repository.worktribe.com/output/804857/an-evaluation-of-the-derbyshire-and-nottinghamshire-collaborative-outreach-programme) |

## How does it work?

The first step, the conversion itself, runs on one of these engines:

- `raw2md-engine` for PDF: an improved copy of `marker` 1.10.2, `surya-ocr` 0.17.1, and `pdftext` 0.6.3 by Datalab, bundled with raw2md; it finds the page layout with PP-DocLayoutV4 by PaddlePaddle, takes list items from `docling-layout-heron` by the Docling project, finds the text lines with PP-OCRv6 medium by PaddlePaddle, finds the rows and columns of a table with Table Transformer 1.1 by Microsoft, and reads text, formulas, and table cells with Xiaomi-OCR-0 by Xiaomi
- `pandoc` for DOCX
- Gemini, Codex, or a model on OpenRouter for OCR of PDF and DjVu files, with the figures cut out of the page (the `-e` flag)
- DjVuLibre to turn a DjVu file into a PDF before recognition

A PDF page with a sound text layer keeps the text of that layer. The engine recognizes a page without a text layer, a page where a font of the layer gives wrong characters, a page whose layer lost its symbols, and a scan whose text layer has too many errors. On a page that keeps its layer, the engine still reads the display formulas and the parts that the layer leaves out or gets wrong: text drawn or pasted as an image, symbols with wrong characters, and the formulas of a scan. The [reference](https://github.com/MikeDolg/raw2md/blob/main/docs/reference.md#text-layer-of-a-pdf) describes the checks.

The cleaning of a file then goes through three stages, and two of them are optional:

| Stage        | Formats   | Turned on by  | What the stage does                     | Guide    |
|--------------|-----------|---------------|-----------------------------------------|----------|
| `cleaning`   | all       | always        | removes typical artifacts with deterministic rules | [cleaning.md](https://github.com/MikeDolg/raw2md/blob/main/docs/cleaning.md) |
| `inspection` | PDF, DjVu | the `-i` flag | checks the text against the source      | [inspection.md](https://github.com/MikeDolg/raw2md/blob/main/docs/inspection.md) |
| `post`       | all       | the `-p` flag | repairs the structure without the source | [post.md](https://github.com/MikeDolg/raw2md/blob/main/docs/post.md) |

The engines leave typical defects in Markdown. In a RAG pipeline, these defects can split chunks in the wrong places and hide words from search. The `cleaning` stage repairs more than 70 types of defects ([full list](https://github.com/MikeDolg/raw2md/blob/main/docs/cleaning.md)), but only where the defect is unambiguous. For example:

- running heads and page numbers → removed
- wrong heading levels → corrected from the PDF bookmarks, the table of contents, or the numbering
- tables cut by a page break → merged
- words broken across lines → joined
- paragraphs broken into short lines → joined
- formulas cut into parts → joined
- recognition loops → cut to one copy
- navigation links of `raw2md-engine` and `marker` → replaced with their text

After cleaning, and again after each LLM stage, a deterministic [quality evaluation](https://github.com/MikeDolg/raw2md/blob/main/docs/quality.md) grades the text with a score from 0 to 100. The score, the verdict `ok` or `bad`, and the checks that lowered the score most go into the header of the result.

Inspection and OCR run on Gemini, Codex, or OpenRouter. Post-processing runs on Gemini, Codex, OpenRouter, or Claude Code.

## What languages are supported?

Most of the testing used English and Russian sources, with a few German, French, and Italian ones on top.

## Installation

raw2md needs Python 3.11.5 to 3.15. For `raw2md-engine`, you need an NVIDIA GPU of the Turing generation or newer (GTX 16xx, RTX 20xx, and later cards) with 4 GB of VRAM or more and driver 580 or newer. Without such a card, or with `--cuda off`, the engine runs on the CPU. This mode works, but it is much slower.

Install the tool with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv tool install raw2md --torch-backend cu132
```

Or with `pip`:

```bash
pip install raw2md --extra-index-url https://download.pytorch.org/whl/cu132
```

Or straight from GitHub:

```bash
uv tool install git+https://github.com/MikeDolg/raw2md.git
```

On Windows, do not skip `--torch-backend cu132` or `--extra-index-url`: without them, you get a `torch` build with no CUDA support, and `raw2md-engine` can then run on the CPU only.

To work with DOCX files, you need to install `pandoc` 3.1.9 or later separately:

```powershell
# Windows
winget install --source winget --exact --id JohnMacFarlane.Pandoc
```

```bash
# Ubuntu 25.10 and later
sudo apt install pandoc

# Ubuntu 22.04 and 24.04: the apt package is older than 3.1.9, so get pandoc from the releases page
curl -fsSLO https://github.com/jgm/pandoc/releases/download/3.10.1/pandoc-3.10.1-1-amd64.deb
sudo dpkg -i pandoc-3.10.1-1-amd64.deb
```

To work with DjVu files, you also need to install DjVuLibre separately. On Windows, use the [installer](https://sourceforge.net/projects/djvu/files/DjVuLibre_Windows/).

```powershell
# Windows: the installer does not add its folder to PATH, so this command does it
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";${env:ProgramFiles(x86)}\DjVuLibre", "User")
```

```bash
# Ubuntu
sudo apt install djvulibre-bin
```

When everything is in place, download the weights of the engine and check the installation. If CUDA is not available, `raw2md doctor` tells you why:

```bash
raw2md init
raw2md doctor
```

## Folders

All service files live in the `.raw2md` folder in your home directory:

```text
~/.raw2md/
  settings.json     # models and settings; created by raw2md init
  prompts.yaml      # prompts of the LLM stages; created by raw2md init
  keywords.yaml     # words that the cleaning rules look for; created by raw2md init
  models/           # weights of raw2md-engine; downloaded by raw2md init
  state/            # queue, lock, daily request counter
  logs/raw2md.log   # log of the current or the last run
  logs/old/         # logs of the past runs, 10 by default
  tmp/              # temporary conversion files
```

The weights take about 2.3 GB. `raw2md init` downloads them from the [raw2md-models](https://huggingface.co/MikeDolg/raw2md-models) repository on Hugging Face. Without `init`, the first PDF or DjVu conversion downloads the missing files. When all the weights are in place, the tool makes no network request for them.

## Quick start

Give raw2md a file, a folder, or nothing at all:

```bash
raw2md book.pdf   # a single file
raw2md scans      # every pdf, djvu, docx, and md file in the folder, without subfolders
raw2md            # the current folder
```

Each result lands next to its source:

```text
book.pdf   # source
book.md    # result
book/      # images, if the document has any

notes.md            # Markdown source
notes_cleaned.md    # result; the source stays untouched
```

Every result starts with a header. The `status` field holds the verdict of the quality evaluation, `score` holds its total score, and `issues` lists the checks that lowered the score most:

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

## Options

These are the flags you will reach for most often:

| Flag | What it does |
|---|---|
| `-o DIR` | puts the results into `DIR` instead of next to the source |
| `-e <model>` | recognizes PDF and DjVu with a model instead of `raw2md-engine` |
| `-i <model>` | turns on inspection, which checks the text against the source |
| `-p <model>` | turns on post-processing |
| `-s` | keeps a finished result and does not convert the file again |
| `-d` | saves the text after each stage into the `<name>.debug` folder |
| `-t N` | converts with `N` engine workers at most; the default `auto` adds workers while the VRAM, the RAM, and the cores allow |
| `-h` | prints the list of all flags |
| `--disable-image-extraction` | skips the images but keeps their captions |

The model in `-e`, `-i`, and `-p` is a key from `settings.json`, such as `gemini_api`. The [reference](https://github.com/MikeDolg/raw2md/blob/main/docs/reference.md) covers every flag, along with the `resume`, `init`, `settings`, `prompts`, and `keywords` commands.

## Settings

Without a settings file, raw2md falls back on its built-in settings, which know four models:

| Key | Model | Stages | What you need |
|---|---|---|---|
| `gemini_api` | Gemini through the API | `-e`, `-i`, `-p` | an API key in the `GOOGLE_API_KEY` variable |
| `codex_cli` | Codex CLI through `codex exec` | `-e`, `-i`, `-p` | `codex` installed, signed in, and on `PATH` |
| `openrouter_api` | Claude Haiku through the OpenRouter API | `-e`, `-i`, `-p` | an API key in the `OPENROUTER_API_KEY` variable and credits on the OpenRouter account |
| `claude_cli` | Claude Code through `claude -p` | `-p` | `claude` installed, signed in, and on `PATH` |

To turn on the LLM stages, name the model in the flag:

```bash
raw2md book.pdf -i gemini_api -p gemini_api
raw2md book.pdf -i codex_cli -p codex_cli
raw2md scan.pdf -e openrouter_api -i openrouter_api -p openrouter_api
raw2md homework.pdf -e codex_cli   # OCR of a handwritten scan
```

`gemini_api`, `codex_cli`, and `openrouter_api` serve all three stages, and you can pick any of them:

- The built-in `gemini_api` model and its limits, 15 requests per minute and 500 per day, target the free tier of Google AI Studio, so a free API key is enough to start. Google sets the actual quotas for each project and can change them. With a paid key, you can pick a larger model and raise the limits.
- `codex_cli` works with a ChatGPT plan and needs no API key. On a scan, its inspection repairs more recognition errors than the built-in Gemini model, such as `Tlie` for `The`. The plan limits Codex in time windows of its own, and a page costs several thousand input tokens, so a long book spends a large part of a window.
- `openrouter_api` is paid by the token. OCR with inspection and post-processing costs about USD 0.002 a page, and inspection with post-processing of a `raw2md-engine` result costs about USD 0.0007 a page. Its OCR reads print, formulas, tables, and handwriting, Cyrillic included, as accurately as Codex and about 1.7 times faster. In a long document with parts and sections, it gives the parts a higher heading level than the sections. Its inspection repairs fewer recognition errors than the inspection of Codex. The content filter at the provider refuses about one page in a hundred, ordinary technical pages included. The tool reports each refused page as lost, and the result gets `status: bad`.

OCR with `-e` suits handwriting and hard scans, which `raw2md-engine` reads poorly.

To change a model or its limits, create the settings file and open it:

```bash
raw2md init
raw2md settings edit
```

These are the fields you are most likely to change:

| Field | What it sets |
|---|---|
| `models.<key>.model` | the model name at the provider |
| `models.<key>.rpm`, `rpd` | the request limits per minute and per day |
| `models.<key>.pages_per_request` | how many source pages go into one request |
| `models.<key>.image_long_side` | for `codex_cli` and `openrouter_api`, the longest side of a page image in pixels; a smaller number spends fewer tokens |
| `raw2md-engine.recognition_batch_size` | how many text blocks, formulas, or table cells the engine recognition reads at once; a smaller number uses less video memory; the default is 8, and a card with about 4 GB reads faster at 1 |

The [reference](https://github.com/MikeDolg/raw2md/blob/main/docs/reference.md#service-files) describes every field, as well as `prompts.yaml` and `keywords.yaml`.

## Update

```bash
uv tool upgrade raw2md
```

If you have not edited `prompts.yaml` and `keywords.yaml`, delete them from `~/.raw2md` after the upgrade and run `raw2md init` to get the new versions: the old files replace the built-in ones, and `init` does not overwrite them.

After an upgrade from 0.5.x, `raw2md-engine` uses new models only: PP-DocLayoutV4 and `docling-layout-heron` for the page layout, PP-OCRv6 medium for the text lines, Xiaomi-OCR-0 for the text and for the check of a PDF text layer, and Table Transformer 1.1 for the structure of a table. `raw2md init` or the first PDF or DjVu conversion downloads them, about 2.3 GB. The old weights stay in `~/.raw2md/models`. raw2md no longer uses them, so you can delete these folders and the license file:

- `layout/surya-2025_09_23`
- `ocr_error_detection`
- `table_recognition/surya-2025_02_18`
- `text_detection/surya-2025_05_07`
- `text_recognition/surya-2025_09_23`
- `DATALAB_MODEL_LICENSE`

After an upgrade from 0.3.x, the `access` field of `settings.json` names the provider: write `gemini_api` instead of `api`, and `claude_cli` instead of `cli`. An old value stops the run with a message that names the new one. To add the `codex_cli` and `openrouter_api` models and the new OCR prompts, move your changes into fresh `settings.json` and `prompts.yaml` files from `raw2md init`.

After an upgrade from 0.1.x:

- The engine is now `raw2md-engine`. Write `-e raw2md-engine` instead of `-e marker`, and rename the `marker` section of `settings.json` to `raw2md-engine`.
- `raw2md resume` cannot continue a run that 0.1.x started. Start the run again.
- Run `raw2md init` to download the weights into `~/.raw2md/models`. The weights of 0.1.x stay in `%LOCALAPPDATA%\datalab\datalab\Cache\models` on Windows and in `~/.cache/datalab/models` on Linux. raw2md no longer uses that folder, so you can delete it.

## Uninstall

```bash
uv tool uninstall raw2md
```

The uninstall leaves `~/.raw2md`, the engine weights included, where it is.

## License notes

- The raw2md code is released under the [GPL-3.0-or-later](https://github.com/MikeDolg/raw2md/blob/main/LICENSE) license. The license covers the code only: the raw2md name and logo fall outside it, and you can use them to identify other products only with the author's permission. Releases 0.1.0 and 0.1.1 stay under the MIT license.
- `raw2md-engine` is a modified copy of [`marker`](https://github.com/datalab-to/marker) and [`surya`](https://github.com/datalab-to/surya) (GPL-3.0-or-later) and of [`pdftext`](https://github.com/datalab-to/pdftext) (Apache-2.0). Thanks to Datalab, who wrote them. [NOTICE](https://github.com/MikeDolg/raw2md/blob/main/NOTICE) names the original releases and describes the changes. Datalab does not endorse raw2md.
- [THIRD_PARTY_NOTICES.md](https://github.com/MikeDolg/raw2md/blob/main/THIRD_PARTY_NOTICES.md) lists the licenses of all third-party components.
- The layout weights of `raw2md-engine` are the unchanged [PP-DocLayoutV4](https://huggingface.co/PaddlePaddle/PP-DocLayoutV4_safetensors) of PaddlePaddle and [`docling-layout-heron`](https://huggingface.co/docling-project/docling-layout-heron) of the Docling project. The text detection weights are the unchanged [PP-OCRv6 medium](https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_det_safetensors) of PaddlePaddle. The text recognition weights are the unchanged [Xiaomi-OCR-0](https://huggingface.co/xiaomi-research/Xiaomi-OCR-0) of Xiaomi. All four are under the Apache-2.0 license, and their folders carry its text as `LICENSE`. PaddlePaddle, the Docling project, and Xiaomi do not endorse raw2md.
- The table structure weights of `raw2md-engine` are the unchanged [Table Transformer 1.1](https://huggingface.co/microsoft/table-transformer-structure-recognition-v1.1-all) of Microsoft, under the MIT license. Their folder carries its text as `LICENSE`. Microsoft does not endorse raw2md.
- raw2md 0.5.x and earlier used the `surya` weights of Datalab, and the current version does not. The [license of these weights](https://github.com/datalab-to/surya/blob/v0.17.1/MODEL_LICENSE), a modified AI Pubs OpenRAIL-M, also extends to each PDF or DjVu result of the old versions. If you publish such a result, credit Datalab and include the license text.
- The LLM stages send the content of the document to the provider: inspection sends the source pages and the recognized text, `-e` sends the page images, and post-processing sends fragments of the text. How the provider stores and uses this data depends on your terms with that provider, so check them with the provider directly.
