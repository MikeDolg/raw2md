# Third-party notices

The GPL-3.0-or-later license in `LICENSE` covers the raw2md source code. This
file lists the third-party material that raw2md bundles or keeps in its test
assets, and the licenses of the software and the models that an installation
of raw2md runs.

## Bundled material

### The conversion engine

The package `raw2md_engine`, which raw2md names `raw2md-engine`, is a
modified copy of three packages by Datalab:

| Package | Version | License | Repository |
|---|---|---|---|
| `marker-pdf` | 1.10.2 | GPL-3.0-or-later | <https://github.com/datalab-to/marker> |
| `surya-ocr` | 0.17.1 | GPL-3.0-or-later | <https://github.com/datalab-to/surya> |
| `pdftext` | 0.6.3 | Apache-2.0 | <https://github.com/datalab-to/pdftext> |

The copy keeps only the code that converts a PDF to Markdown. `NOTICE` names
the tag and the commit of each original package, describes the changes, and
gives the date of the last change. The license text of each package is in its
folder: `src/raw2md_engine/marker/LICENSE`, `src/raw2md_engine/surya/LICENSE`,
and `src/raw2md_engine/pdftext/LICENSE`. The wheel carries `NOTICE` and the
three license texts. Datalab does not endorse or support raw2md.

### KaTeX

The raw2md package contains `raw2md/katex.min.js`, KaTeX 0.18.4, unmodified.
raw2md uses it to check that formulas are valid.

```text
The MIT License (MIT)

Copyright (c) 2013-2020 Khan Academy and other contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Apache ECharts

The raw2md package contains `raw2md/echarts.common.min.js`, Apache ECharts
6.1.0, unmodified. raw2md uses it to draw charts as SVG pictures. ECharts is
under the Apache License 2.0. The text of the license is in
`src/raw2md_engine/pdftext/LICENSE`, which the wheel carries as well. The
`NOTICE` file of ECharts reads:

```text
Apache ECharts
Copyright 2017-2026 The Apache Software Foundation

This product includes software developed at
The Apache Software Foundation (https://www.apache.org/).
```

The file also contains code of the three projects below.

zrender 6.1.0, the drawing library of ECharts:

```text
BSD 3-Clause License

Copyright (c) 2017, Baidu Inc.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

d3, in parts of the ECharts code:

```text
Copyright 2010-2016 Mike Bostock
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the author nor the names of contributors may be used to
  endorse or promote products derived from this software without specific prior
  written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

tslib 2.3.0, under the Zero-Clause BSD license:

```text
Copyright (c) Microsoft Corporation.

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY
AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM
LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR
OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR
PERFORMANCE OF THIS SOFTWARE.
```

## Test assets

The repository keeps one third-party file outside the package:
`tests/corpus/assets/fonts/Caveat-Regular.ttf`, the Caveat font, unmodified.
The round-trip tests use it to render a handwritten page. The font is
Copyright 2014 The Caveat Project Authors
(<https://github.com/googlefonts/caveat>) and is licensed under the SIL Open
Font License 1.1. The license text is in
`tests/corpus/assets/fonts/OFL.txt`, next to the font.

## Dependencies that raw2md does not bundle

The package manager installs the dependencies. raw2md does not distribute
them, and its license does not change their licenses. The installed
program runs under all of them together. No dependency uses a strong
copyleft license. Apart from the CUDA libraries, the dependencies use
permissive licenses, such as MIT, BSD, Apache-2.0, HPND, and PSF-2.0, or the
weak copyleft licenses MPL-2.0 and LGPL-3.0.

`pypdfium2` reads the PDF files for raw2md and for `raw2md-engine`. It is
available under Apache-2.0 or BSD-3-Clause. Its wheel contains the PDFium
library and the permissive licenses of the PDFium components.

`transformers` installs `kernels` (Apache-2.0), which installs `tomlkit`
(MIT). `kernels` can download compiled compute kernels from the Hugging Face
Hub. raw2md includes no kernel, and it loads every model with the kernels off.

The CUDA libraries are under the licenses of NVIDIA. On Linux and Windows,
the package manager installs them as dependencies of `torch`: the `nvidia-*`
and `cuda-*` packages. raw2md does not distribute them.

## Model weights

The model weights of `raw2md-engine` are not part of the raw2md package.
raw2md downloads them into `~/.raw2md/models` from the Hugging Face repository
<https://huggingface.co/MikeDolg/raw2md-models>. The repository holds
unchanged copies of the checkpoints from several sources, and each source has
its own license. The GPL-3.0-or-later license of raw2md does not apply to
the weights. The repository also keeps the `surya` checkpoints of Datalab for
raw2md 0.5.x and earlier, under a license of their own. This version does not
download them.

### Layout, text detection, and text recognition models

`raw2md-engine` finds the page layout, finds the text lines, and reads the
text with four models under the Apache-2.0 license:

| Model | Author | Task | Folder | Hub repository |
|---|---|---|---|---|
| PP-DocLayoutV4 | PaddlePaddle | page layout | `layout/pp-doclayoutv4-2026_12_03` | <https://huggingface.co/PaddlePaddle/PP-DocLayoutV4_safetensors> |
| `docling-layout-heron` | the Docling project | list items of a page layout | `layout/docling-heron-2026_02_09` | <https://huggingface.co/docling-project/docling-layout-heron> |
| PP-OCRv6 medium | PaddlePaddle | text line detection | `text_detection/pp-ocrv6-medium-2026_06_12` | <https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_det_safetensors> |
| Xiaomi-OCR-0 | Xiaomi | text recognition | `text_recognition/xiaomi-ocr-0-2026_10_29` | <https://huggingface.co/xiaomi-research/Xiaomi-OCR-0> |

Each folder is a copy of its Hub repository at a fixed revision. raw2md added
`manifest.json`, the list of the files, and `LICENSE`, the text of the Apache
License 2.0. The Hub repositories of PP-OCRv6 medium and Xiaomi-OCR-0 hold no
license file. The model card of PP-OCRv6 medium states the Apache License 2.0
in its metadata, and the model card of Xiaomi-OCR-0 states it in its metadata
and in its license section. The model card of Xiaomi-OCR-0 names
`Qwen/Qwen3.5-0.8B-Base` as the base model. PaddlePaddle, the Docling project,
and Xiaomi do not endorse or support raw2md.

### Table structure model

`raw2md-engine` finds the rows, the columns, and the merged cells of a table
with Table Transformer 1.1 under the MIT License:

| Model | Author | Task | Folder | Hub repository |
|---|---|---|---|---|
| Table Transformer 1.1 | Microsoft | table structure | `table_recognition/table-transformer-1.1-all-2023_11_18` | <https://huggingface.co/microsoft/table-transformer-structure-recognition-v1.1-all> |

The folder is a copy of its Hub repository at a fixed revision. raw2md added
`manifest.json`, the list of the files, and `LICENSE`, the license file of the
GitHub repository <https://github.com/microsoft/table-transformer>. The Hub
repository holds no license file: its model card states the MIT License in its
metadata. Microsoft does not endorse or support raw2md.
