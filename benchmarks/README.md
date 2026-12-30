# Benchmarks

## MPDocBench-Parse

- Paper: [MPDocBench-Parse: Benchmarking Practical Multi-page Document Parsing](https://arxiv.org/abs/2605.22100)
- Code and scorer: [Tongyi-Zhiwen/Qwen-Doc](https://github.com/Tongyi-Zhiwen/Qwen-Doc), folder `MPDocBench`
- Data: [zhoubb/MPDocBench](https://www.modelscope.cn/datasets/zhoubb/MPDocBench), [SlideVQA](https://huggingface.co/datasets/NTT-hil-insight/SlideVQA)

| Element, metric | Whole set | English |
|---|---|---|
| `text_block`, Edit_dist ↓ | 0.107 | 0.099 |
| `merged_text_block`, Edit_dist ↓ | 0.181 | 0.164 |
| `table`, TEDS ↑ | 0.712 | 0.701 |
| `merged_table`, TEDS ↑ | 0.678 | 0.604 |
| `text_relation`, Relation_F1 ↑ | 0.336 | 0.329 |
| `reading_order`, Edit_dist ↓ | 0.204 | 0.204 |
| `head`, HeadTEDS ↑ | 0.476 | 0.492 |
| `display_formula`, CDM ↑ | 0.828 | 0.873 |
| `figure`, FigureF1 ↑ | 0.664 | 0.655 |
| `table_relation`, Relation_F1 ↑ | n/a | n/a |
| Overall ↑ | 73.32 | 73.22 |

**Overall** is the summary score of the benchmark leaderboard: the mean of the
eight rows other than `text_relation` and `table_relation`, on a 0–100 scale.
An Edit_dist value `x` counts as `(1 − x) · 100`, and the value of any other
metric as `x · 100`.

The scorer writes several aggregates of each edit distance. The leaderboard
[takes](https://github.com/Tongyi-Zhiwen/Qwen-Doc/issues/19#issuecomment-5178773043)
`ALL_page_avg` for `text_block` and `reading_order`, and `edit_sample_avg` for
`merged_text_block`. The benchmark scripts take the same aggregates.

The 0.4.0 scores in the table use `edit_whole` for all three edit distances.
These three scores and the Overall are therefore not directly comparable with
the leaderboard.

Both columns come from one run of raw2md 0.4.0 without the LLM stages:
`raw2md <pdf> -d -s -e raw2md-engine`. `raw2md-engine` is based on `marker`
1.10.2. The English column scores the English documents of that run.

In that run, `nvidia-smi` showed this peak video memory for a document on an
NVIDIA RTX A5000 with 24 GB: 6693 MiB on average, 9209 MiB at most. The number
includes the cache of the `torch` memory allocator, so it is not the minimum
that the engine needs.

The result files are in [mpdocbench/results/](mpdocbench/results/).

`table_relation` is not computable for raw2md: the metric reads merged tables
from HTML, and raw2md writes tables in Markdown.

The English set is a part of the whole set and is not for comparison with
other results.

How to run: [mpdocbench/README.md](mpdocbench/README.md).

License: the code of the benchmark is Apache-2.0. The data is CC BY-NC-SA 4.0,
for academic and research use only. SlideVQA is under an NTT license for
evaluation only. This repository does not redistribute the data.
