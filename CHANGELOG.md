# Changelog

Each section holds the notes of one release, newest first. The GitHub release
of the version carries the same text.

## v0.5.0 - 2026-12-05

### Bug fixes

- Count the cores of the process, and start the second worker sooner ([#68](https://github.com/MikeDolg/raw2md/pull/68))

### Features

- Convert files in worker processes while the LLM stages run ([#66](https://github.com/MikeDolg/raw2md/pull/66))

### Maintenance

- Pin a new revision of the model weights with a root `config.json`, so that the Hub counts the downloads

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.4.1...v0.5.0>

## v0.4.1 - 2026-12-02

### Bug fixes

- Load the table recognition model with transformers 5.25, which broke every PDF, DjVu, and scan conversion on a fresh install

### Maintenance

- Allow `lxml` 6.2.1 again, now that it ships Python 3.15 wheels
- Clear stale temp folders, keep past run logs, and set rope_parameters ([#64](https://github.com/MikeDolg/raw2md/pull/64))

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.4.0...v0.4.1>

## v0.4.0 - 2026-11-29

### Security

- Refuse the OpenRouter `:online` model variant, which turns on web search: an instruction in a document could make the model send the document text in a search query

### Bug fixes

- Fix four rules that change correct text, and keep the per-sample scores of MPDocBench ([#43](https://github.com/MikeDolg/raw2md/pull/43))
- Join cut paragraphs, level headings and lists by their numbers, and keep fullwidth punctuation ([#46](https://github.com/MikeDolg/raw2md/pull/46))
- Keep the text of formula blocks and of lines beside pictures, and drop repeated logos ([#47](https://github.com/MikeDolg/raw2md/pull/47))
- Join tables that a page break cuts, and repair table cell lines and rows ([#48](https://github.com/MikeDolg/raw2md/pull/48))
- Join more paragraphs and tables that the engine leaves cut ([#50](https://github.com/MikeDolg/raw2md/pull/50))
- Join cut paragraphs in caseless scripts, drop stray spaces, and relax the table join ([#52](https://github.com/MikeDolg/raw2md/pull/52))
- Repair attested tokens only on the text that the engine recognized ([#59](https://github.com/MikeDolg/raw2md/pull/59))
- Re-read the bad lines of a text layer on scan pages ([#61](https://github.com/MikeDolg/raw2md/pull/61))
- Exclude `lxml` 6.2.1, which has no Python 3.15 wheels, so that the install works on Python 3.15

### Features

- Add a Codex CLI provider, and crop figures in LLM-OCR ([#55](https://github.com/MikeDolg/raw2md/pull/55))
- Add an OpenRouter provider for all LLM operations ([#58](https://github.com/MikeDolg/raw2md/pull/58))

### Documentation

- Drop the Python range from the `uv tool install` commands
- Publish the 0.4.0 benchmark scores, the examples, and the video memory use of the engine

### Maintenance

- Share the text tests and move text rules to the cleaning ([#54](https://github.com/MikeDolg/raw2md/pull/54))
- Move to torch 2.15 with CUDA 13.2 and support Python 3.15; the engine output changes ([#62](https://github.com/MikeDolg/raw2md/pull/62))
- Run the install smoke test on the lowest and the highest supported Python

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.3.0...v0.4.0>

## v0.3.0 - 2026-11-06

### Bug fixes

- Fix the deterministic defects of the engine copy ([#26](https://github.com/MikeDolg/raw2md/pull/26))
- Stop two quality checks from failing correct output ([#30](https://github.com/MikeDolg/raw2md/pull/30))

### Features

- Grade each quality check and write a score to the header ([#31](https://github.com/MikeDolg/raw2md/pull/31))
- Save the engine's HTML and block tree in the .debug folder ([#32](https://github.com/MikeDolg/raw2md/pull/32))
- Show engine phase progress and log it for agents ([#35](https://github.com/MikeDolg/raw2md/pull/35))
- Move to torch 2.14 and current releases; the engine output changes ([#36](https://github.com/MikeDolg/raw2md/pull/36))
- Score Figure F1 and Overall in the MPDocBench benchmark ([#38](https://github.com/MikeDolg/raw2md/pull/38))

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.2.2...v0.3.0>

## v0.2.2 - 2026-10-23

### Bug fixes

- Pin the Python range in the `uv tool install` commands, so that a default Python newer than 3.14 no longer picks an old release

### Maintenance

- Move the MPDocBench scorer to Python 3.14 and current pins ([#24](https://github.com/MikeDolg/raw2md/pull/24))

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.2.1...v0.2.2>

## v0.2.1 - 2026-10-22

### Security

- Require fixed certifi and keep dev lock files out of the sdist ([#20](https://github.com/MikeDolg/raw2md/pull/20))
- Require Pillow 13.0.0 ([#22](https://github.com/MikeDolg/raw2md/pull/22))

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.2.0...v0.2.1>

## v0.2.0 - 2026-10-20

### Bug fixes

- Check media asset names against the media folder ([#17](https://github.com/MikeDolg/raw2md/pull/17))

### Features

- feat: bundle the conversion engine as raw2md-engine ([#10](https://github.com/MikeDolg/raw2md/pull/10))
- Replace PyMuPDF with pypdfium2 for PDF analysis ([#14](https://github.com/MikeDolg/raw2md/pull/14))

### Maintenance

- Move to transformers 5 ([#15](https://github.com/MikeDolg/raw2md/pull/15))
- Keep the real subprocess.run in tests and run Windows CI on every Python ([#18](https://github.com/MikeDolg/raw2md/pull/18))

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.1.1...v0.2.0>

## v0.1.1 - 2026-10-13

### Bug fixes

- fix(llm): isolate claude_cli and add the security policy ([#4](https://github.com/MikeDolg/raw2md/pull/4))
- fix(cleaning): fold edge punctuation of heading titles ([#7](https://github.com/MikeDolg/raw2md/pull/7))
- fix(cleaning): drop contents headings on continuation pages ([#8](https://github.com/MikeDolg/raw2md/pull/8))

### Maintenance

- Default claude_cli model: Sonnet 5.5 ([#2](https://github.com/MikeDolg/raw2md/pull/2))

Full changelog: <https://github.com/MikeDolg/raw2md/compare/v0.1.0...v0.1.1>

## v0.1.0 - 2026-10-06

raw2md 0.1.0 is the first public release.

raw2md is a command-line tool that converts PDF, DjVu, and DOCX documents into clean Markdown for RAG and other LLM pipelines. It runs the conversion with `marker`, `pandoc`, or Gemini, then repairs the defects that these engines leave in headings, tables, formulas, lists, and text. The cleaning uses deterministic rules and no LLM. Two optional LLM stages repair what the rules leave.

Install with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv tool install raw2md --torch-backend cu130
```

Requirements: Python 3.11 to 3.13, Linux or Windows, and an NVIDIA GPU of the Turing generation or newer for `marker`. DOCX needs `pandoc` 3.1.9 or later, and DjVu needs DjVuLibre.

Documentation: <https://github.com/MikeDolg/raw2md/blob/main/docs/README.md>
