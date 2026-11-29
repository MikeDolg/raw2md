# Examples

Sources:

- `book.md`: Arthur T. Woods, Albert W. Stahl. *Elementary Mechanism: A Textbook for Students of Mechanical Engineering*. D. Van Nostrand, New York, 1885. [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Elementary_mechanism-_a_textbook_for_students_of_mechanical_engineering_(IA_cu31924031203742).pdf)
- `thesis.md`: Tina Schwamb. *Performance Monitoring and Numerical Modelling of a Deep Circular Excavation*. PhD thesis, University of Cambridge, 2014. [University of Cambridge repository](https://www.repository.cam.ac.uk/items/04ec45a9-4b8b-4ece-b848-7806d4636412)
- `report.md`: Jill Hanson, Lewis Clark. *An Evaluation of the Derbyshire and Nottinghamshire Collaborative Outreach Programme*. Final report, 2019. [University of Derby repository](https://derby-repository.worktribe.com/output/804857/an-evaluation-of-the-derbyshire-and-nottinghamshire-collaborative-outreach-programme)

Each file is the complete result for the whole source document. The sources are not in this repository.

## Results

| Result | Source | Pages | Engine | Source license | Result license |
|---|---|---|---|---|---|
| `book.md` | scanned PDF | 344 | `raw2md-engine` | Public Domain Mark | AI Pubs OpenRAIL-M (modified), Datalab |
| `thesis.md` | born-digital PDF | 230 | `raw2md-engine` | CC0 1.0 | AI Pubs OpenRAIL-M (modified), Datalab |
| `report.md` | DOCX | – | `pandoc` | CC0 1.0 | CC0 1.0 |

The source license is the license that the repository record of the source states.

## Source checksums

The SHA-256 checksum of each source file:

| Result | Source SHA-256 |
|---|---|
| `book.md` | `3a6bd046567056eac8328815f5429e8a78960c2c525e26dcd5e77c6703dd7c5d` |
| `thesis.md` | `0129ee608282a5690992f28052b8853e6d5a1a7af954214cc61303565888af3b` |
| `report.md` | `d1f8115f2f6495eda3d891f69ab40e92c16ea7c2f1c3baa5f8f62683c3991668` |

The `source_hash` field in the header of each result holds the same checksum in URL-safe Base64.

## Conversion

raw2md 0.4.0 made all three results with this command:

```bash
raw2md SOURCE -i openrouter_haiku-5-5_api -p openrouter_haiku-5-5_api --disable-image-extraction
```

`openrouter_haiku-5-5_api` is a model key of [`settings.json`](../docs/reference.md#settingsjson). Before you run the command, add the key to `models` and to the `allowed` lists of `inspection` and `post`. Keep the other entries of the file:

```json
{
  "models": {
    "openrouter_haiku-5-5_api": {
      "access": "openrouter_api",
      "key_env": "OPENROUTER_API_KEY",
      "model": "anthropic/claude-haiku-5.5",
      "pages_per_request": 8,
      "max_request_bytes": 20971520,
      "image_long_side": 2000
    }
  },
  "operations": {
    "inspection": {"allowed": ["gemini_api", "codex_cli", "openrouter_api", "openrouter_haiku-5-5_api"]},
    "post": {"allowed": ["claude_cli", "gemini_api", "codex_cli", "openrouter_api", "openrouter_haiku-5-5_api"]}
  }
}
```

| Result | Time | Peak VRAM | Machine |
|---|---|---|---|
| `book.md` | 28 min 11 s | 8536 MiB | Ubuntu 22.04, NVIDIA RTX A6000, CUDA 13.2 |
| `thesis.md` | 7 min 54 s | 8603 MiB | Ubuntu 22.04, NVIDIA RTX A6000, CUDA 13.2 |
| `report.md` | 19 s | – | Windows 10, NVIDIA T1200 Laptop GPU |

Key:

- `openrouter_haiku-5-5_api` is the `anthropic/claude-haiku-5.5` model on OpenRouter. It runs the LLM inspection (`-i`) and the LLM post-processing (`-p`). It reads the OpenRouter key from the `OPENROUTER_API_KEY` environment variable.
- A DOCX source has no scan, so `report.md` has no inspection step.
- `--disable-image-extraction` removes the images. The captions stay in the text.
- The time covers the full conversion, including the LLM steps.
- Peak VRAM is the largest video memory use that `nvidia-smi` showed during the conversion of the file. The RTX A6000 has 48 GB. The number includes the cache of the `torch` memory allocator, so it is not the minimum that the engine needs.
- `pandoc` does not use the GPU, so `report.md` has no VRAM value.

## License of the results

`raw2md-engine` made `book.md` and `thesis.md` with the unchanged `surya` weights by Datalab. The weights are licensed under a modified AI Pubs OpenRAIL-M license, and the license applies to their output too. The license text is in [`MODEL_LICENSE`](MODEL_LICENSE). The weights are available at <https://github.com/datalab-to/surya/tree/v0.17.1>. raw2md cleaned the output of the models and changed the text.

The `pandoc` converter made `report.md` from the DOCX source. The result is dedicated to the public domain under CC0 1.0, as the source is.
