"""Tests for media asset post-processing: dedup, furniture, pandoc, EMF, links."""

from __future__ import annotations

import io
import logging
import random
import sys
import warnings
from collections.abc import Sequence
from pathlib import Path

import pytest
from pdf_fixtures import COVER_RECT, LOGO_RECT, Rect, image_pages, write_pdf
from PIL import Image

from raw2md.engines import ConversionError, media_path
from raw2md.media import (
    _dhash,
    convert_emf_media,
    dedupe_repeated_images,
    drop_furniture_images,
    drop_nested_images,
    name_docx_pictures,
    rewrite_media_links,
)
from raw2md.output import OutputTarget, resolve_output_target


def _target(tmp_path: Path, name: str) -> OutputTarget:
    return resolve_output_target(tmp_path / name, output_dir=None)


def test_rewrite_media_links_flat_engine_name(tmp_path: Path) -> None:
    target = _target(tmp_path, "a.pdf")
    body = "![fig](_page_0_Picture_0.jpeg)\n"

    out = rewrite_media_links(body, target, ("_page_0_Picture_0.jpeg",))

    assert out == "![fig](a/_page_0_Picture_0.jpeg)\n"


def test_rewrite_media_links_pandoc_extract_path(tmp_path: Path) -> None:
    target = _target(tmp_path, "doc.docx")
    body = "![x](/abs/doc/media/image1.png)\n"

    out = rewrite_media_links(body, target, ("media/image1.png",))

    assert out == "![x](doc/media/image1.png)\n"


def test_rewrite_media_links_leaves_remote_urls(tmp_path: Path) -> None:
    target = _target(tmp_path, "a.pdf")
    body = "![x](https://example.com/fig.jpeg)\n"

    out = rewrite_media_links(body, target, ("fig.jpeg",))

    assert out == body


def test_rewrite_media_links_percent_encodes_space_in_folder_name(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path, "My Book.pdf")
    body = "![fig](_page_0_Picture_0.jpeg)\n"

    out = rewrite_media_links(body, target, ("_page_0_Picture_0.jpeg",))

    assert out == "![fig](My%20Book/_page_0_Picture_0.jpeg)\n"


def test_rewrite_media_links_html_img_absolute_src(tmp_path: Path) -> None:
    # pandoc writes a sized docx image as `<img>` with an absolute src.
    target = _target(tmp_path, "doc.docx")
    body = (
        '<img src="D:\\out\\doc\\media\\image1.jpeg" style="width:1in;height:1in" />\n'
    )

    out = rewrite_media_links(body, target, ("media/image1.jpeg",))

    assert out == ('<img src="doc/media/image1.jpeg" style="width:1in;height:1in" />\n')


def test_rewrite_media_links_html_img_leaves_remote_urls(tmp_path: Path) -> None:
    target = _target(tmp_path, "doc.docx")
    body = '<img src="https://example.com/fig.jpeg" style="width:1in" />\n'

    out = rewrite_media_links(body, target, ("fig.jpeg",))

    assert out == body


def _png_bytes() -> bytes:
    """PNG bytes for a fixture named `.emf`/`.wmf`.

    `Image.open` sniffs content, not the name, so the Pillow round trip runs
    without a real WMF/EMF stream, which only Windows can render.
    """
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _write_pdf_with_images(
    path: Path,
    pages: Sequence[bytes | None],
    *,
    rects: Sequence[Rect] | None = None,
    rotates: Sequence[int] | None = None,
) -> None:
    """Write a PDF with one page per entry, inserting the given PNG if any.

    Identical bytes on separate pages share one image object, as a reused
    picture does. `rects` and `rotates` place each page's image on its own.
    """
    write_pdf(path, image_pages(pages, rects=rects, rotates=rotates))


def test_dedupe_repeated_images_collapses_a_logo_reused_across_pages(
    tmp_path: Path,
) -> None:
    logo = _png_bytes()
    source = tmp_path / "doc.pdf"
    _write_pdf_with_images(source, [logo, logo, logo])
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = (
        "_page_0_Picture_0.jpeg",
        "_page_1_Picture_0.jpeg",
        "_page_2_Picture_0.jpeg",
    )
    for asset in media:
        (media_dir / asset).write_bytes(logo)
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = dedupe_repeated_images(source, media_dir, media, body)

    assert new_media == ("_page_0_Picture_0.jpeg",)
    assert new_body == "![](_page_0_Picture_0.jpeg)\n" * 3
    assert (media_dir / "_page_0_Picture_0.jpeg").exists()
    assert not (media_dir / "_page_1_Picture_0.jpeg").exists()
    assert not (media_dir / "_page_2_Picture_0.jpeg").exists()


def test_dedupe_repeated_images_leaves_same_image_different_placement(
    tmp_path: Path,
) -> None:
    # The cover shares the logo's image object but renders differently.
    logo = _png_bytes()
    source = tmp_path / "doc.pdf"
    _write_pdf_with_images(source, [logo, logo], rects=[LOGO_RECT, COVER_RECT])
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.jpeg", "_page_1_Picture_0.jpeg")
    for asset in media:
        (media_dir / asset).write_bytes(logo)
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = dedupe_repeated_images(source, media_dir, media, body)

    assert new_media == media
    assert new_body == body
    assert (media_dir / "_page_0_Picture_0.jpeg").exists()
    assert (media_dir / "_page_1_Picture_0.jpeg").exists()


def test_dedupe_repeated_images_leaves_same_bbox_different_rotation(
    tmp_path: Path,
) -> None:
    # The bbox cannot tell an upside-down placement from an upright one.
    logo = _png_bytes()
    source = tmp_path / "doc.pdf"
    _write_pdf_with_images(source, [logo, logo], rotates=[0, 180])
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.jpeg", "_page_1_Picture_0.jpeg")
    for asset in media:
        (media_dir / asset).write_bytes(logo)
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = dedupe_repeated_images(source, media_dir, media, body)

    assert new_media == media
    assert new_body == body
    assert (media_dir / "_page_0_Picture_0.jpeg").exists()
    assert (media_dir / "_page_1_Picture_0.jpeg").exists()


def test_dedupe_repeated_images_leaves_a_page_the_engine_split_into_two_crops(
    tmp_path: Path,
) -> None:
    # The engine cut page 1 into two crops, and which one is the placement is
    # unknown.
    logo = _png_bytes()
    source = tmp_path / "doc.pdf"
    _write_pdf_with_images(source, [logo, logo])
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = (
        "_page_0_Picture_0.jpeg",
        "_page_1_Picture_0.jpeg",
        "_page_1_Picture_1.jpeg",
    )
    for asset in media:
        (media_dir / asset).write_bytes(logo)
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = dedupe_repeated_images(source, media_dir, media, body)

    assert new_media == media
    assert new_body == body
    for asset in media:
        assert (media_dir / asset).exists()


def _other_png_bytes() -> bytes:
    """A second real PNG, distinct in content from `_png_bytes`."""
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 100, 0)).save(buf, format="PNG")
    return buf.getvalue()


def test_dedupe_repeated_images_leaves_distinct_images(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _write_pdf_with_images(source, [_png_bytes(), _other_png_bytes()])
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.jpeg", "_page_1_Picture_0.jpeg")
    for asset in media:
        (media_dir / asset).write_bytes(_png_bytes())
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = dedupe_repeated_images(source, media_dir, media, body)

    assert new_media == media
    assert new_body == body
    assert (media_dir / "_page_0_Picture_0.jpeg").exists()
    assert (media_dir / "_page_1_Picture_0.jpeg").exists()


def test_dedupe_repeated_images_no_media_is_noop(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    _write_pdf_with_images(source, [_png_bytes()])
    body = "no images here\n"

    new_body, new_media = dedupe_repeated_images(source, tmp_path / "doc", (), body)

    assert (new_body, new_media) == (body, ())


def test_dedupe_repeated_images_skips_on_unreadable_source(tmp_path: Path) -> None:
    source = tmp_path / "doc.pdf"
    source.write_bytes(b"%PDF-1.4 stub")
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    asset = "_page_0_Picture_0.jpeg"
    (media_dir / asset).write_bytes(_png_bytes())
    body = f"![]({asset})\n"

    new_body, new_media = dedupe_repeated_images(source, media_dir, (asset,), body)

    assert (new_body, new_media) == (body, (asset,))
    assert (media_dir / asset).exists()


def _noise_png_bytes(seed: int, *, flip: tuple[int, int] | None = None) -> bytes:
    """A 32x32 grayscale PNG of seeded noise.

    `flip` inverts one pixel, like crop-box jitter: the bytes change, the dHash
    does not.
    """
    rng = random.Random(seed)  # noqa: S311 -- seeded for deterministic test fixtures, not security
    img = Image.new("L", (32, 32))
    pixels = img.load()
    for x in range(32):
        for y in range(32):
            pixels[x, y] = rng.randint(0, 255)
    if flip is not None:
        x, y = flip
        pixels[x, y] = (pixels[x, y] + 128) % 256
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_dhash_reads_pixels_without_a_deprecation_warning(tmp_path: Path) -> None:
    path = tmp_path / "noise.png"
    path.write_bytes(_noise_png_bytes(0))

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        fingerprint = _dhash(path)

    assert fingerprint is not None


def test_drop_furniture_images_drops_a_picture_repeated_across_pages(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_{i}_Picture_0.jpeg" for i in range(5))
    for i, asset in enumerate(media):
        flip = (i * 3 % 32, i * 5 % 32)
        (media_dir / asset).write_bytes(_noise_png_bytes(0, flip=flip))
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == ()
    assert new_body == ""
    for asset in media:
        assert not (media_dir / asset).exists()


def test_drop_furniture_images_leaves_a_single_picture(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    asset = "_page_0_Picture_0.jpeg"
    (media_dir / asset).write_bytes(_noise_png_bytes(0))
    body = f"![]({asset})\n"

    new_body, new_media = drop_furniture_images(media_dir, (asset,), body)

    assert (new_body, new_media) == (body, (asset,))
    assert (media_dir / asset).exists()


def test_drop_furniture_images_leaves_distinct_content_figures(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_{i}_Picture_0.jpeg" for i in range(10))
    for i, asset in enumerate(media):
        (media_dir / asset).write_bytes(_noise_png_bytes(i + 1))
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == media
    assert new_body == body
    for asset in media:
        assert (media_dir / asset).exists()


def test_drop_furniture_images_below_page_threshold_is_kept(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_{i}_Picture_0.jpeg" for i in range(4))
    for i, asset in enumerate(media):
        flip = (i * 3 % 32, i * 5 % 32)
        (media_dir / asset).write_bytes(_noise_png_bytes(0, flip=flip))
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == media
    assert new_body == body


def test_drop_furniture_images_ignores_assets_without_a_page_number(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"image{i}.png" for i in range(6))
    for asset in media:
        (media_dir / asset).write_bytes(_noise_png_bytes(0))
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert (new_body, new_media) == (body, media)


def test_drop_furniture_images_keeps_a_meaningful_alt_caption(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_{i}_Picture_0.jpeg" for i in range(5))
    for i, asset in enumerate(media):
        flip = (i * 3 % 32, i * 5 % 32)
        (media_dir / asset).write_bytes(_noise_png_bytes(0, flip=flip))
    body = f"![Company logo]({media[0]})\n" + "".join(
        f"![]({asset})\n" for asset in media[1:]
    )

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == ()
    assert new_body == "Company logo\n"


def test_drop_furniture_images_skips_an_unreadable_asset(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_{i}_Picture_0.jpeg" for i in range(6))
    for i, asset in enumerate(media[:5]):
        flip = (i * 3 % 32, i * 5 % 32)
        (media_dir / asset).write_bytes(_noise_png_bytes(0, flip=flip))
    (media_dir / media[5]).write_bytes(b"not an image")
    body = "".join(f"![]({asset})\n" for asset in media)

    with caplog.at_level(logging.INFO):
        new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == (media[5],)
    assert new_body == f"![]({media[5]})\n"
    assert (media_dir / media[5]).exists()
    for asset in media[:5]:
        assert not (media_dir / asset).exists()
    assert "furniture hash skipped" in caplog.text


def test_drop_furniture_images_drops_an_html_img_reference(tmp_path: Path) -> None:
    # Not reachable in practice, but an `<img>` must not dangle after removal.
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_{i}_Picture_0.jpeg" for i in range(5))
    for i, asset in enumerate(media):
        flip = (i * 3 % 32, i * 5 % 32)
        (media_dir / asset).write_bytes(_noise_png_bytes(0, flip=flip))
    body = f'<img src="{media[0]}" width="100">\n' + "".join(
        f"![]({asset})\n" for asset in media[1:]
    )

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == ()
    assert media[0] not in new_body
    assert "<img" not in new_body


def _pandoc_media(tmp_path: Path, *names: str) -> tuple[Path, tuple[str, ...]]:
    """Files as pandoc leaves them under `media/`; each holds its own old name."""
    media_dir = tmp_path / "doc"
    for name in names:
        path = media_dir / "media" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    return media_dir, tuple(f"media/{name}" for name in names)


def _contents(media_dir: Path) -> dict[str, str]:
    return {
        path.relative_to(media_dir).as_posix(): path.read_text(encoding="utf-8")
        for path in media_dir.rglob("*")
        if path.is_file()
    }


def test_docx_pictures_take_numbers_in_the_order_of_the_text(tmp_path: Path) -> None:
    media_dir, media = _pandoc_media(
        tmp_path, "chart1.svg", "image1.png", "image10.jpeg", "image2.png"
    )
    body = (
        "![a](/out/doc/media/image2.png) and\n"
        '<img src="D:\\out\\doc\\media\\chart1.svg" style="width:1in" />\n\n'
        "![b](/out/doc/media/image10.jpeg)\n\n"
        '<img src="/out/doc/media/image1.png" />\n'
    )

    new_body, new_media = name_docx_pictures(
        media_dir, media, body, ("media/chart1.svg",)
    )

    assert rewrite_media_links(new_body, _target(tmp_path, "doc.docx"), new_media) == (
        "![a](doc/Picture_1.png) and\n"
        '<img src="doc/Chart_2.svg" style="width:1in" />\n\n'
        "![b](doc/Picture_3.jpeg)\n\n"
        '<img src="doc/Picture_4.png" />\n'
    )
    assert new_media == (
        "Chart_2.svg",
        "Picture_4.png",
        "Picture_3.jpeg",
        "Picture_1.png",
    )
    assert _contents(media_dir) == {
        "Picture_1.png": "image2.png",
        "Chart_2.svg": "chart1.svg",
        "Picture_3.jpeg": "image10.jpeg",
        "Picture_4.png": "image1.png",
    }
    assert not (media_dir / "media").exists()


def test_a_docx_picture_used_twice_is_one_file_with_one_number(tmp_path: Path) -> None:
    media_dir, media = _pandoc_media(tmp_path, "image1.png", "image2.png")
    body = "![](media/image2.png)\n![](media/image2.png)\n![](media/image1.png)\n"

    new_body, _ = name_docx_pictures(media_dir, media, body, ())

    assert new_body == "![](Picture_1.png)\n![](Picture_1.png)\n![](Picture_2.png)\n"
    assert _contents(media_dir) == {
        "Picture_1.png": "image2.png",
        "Picture_2.png": "image1.png",
    }


def test_docx_pictures_without_a_link_are_numbered_last(tmp_path: Path) -> None:
    media_dir, media = _pandoc_media(tmp_path, "c.png", "b.png", "a.png")

    new_body, _ = name_docx_pictures(media_dir, media, "![](media/c.png)\n", ())

    assert new_body == "![](Picture_1.png)\n"
    assert _contents(media_dir) == {
        "Picture_1.png": "c.png",
        "Picture_2.png": "a.png",
        "Picture_3.png": "b.png",
    }


def test_docx_pictures_with_names_like_the_new_ones_are_not_mixed_up(
    tmp_path: Path,
) -> None:
    # `chart1.svg` is a file of the docx here, not a chart that raw2md drew.
    media_dir, media = _pandoc_media(
        tmp_path, "Picture_2.png", "chart1.svg", "picture_1.png"
    )
    body = "![](media/Picture_2.png)\n![](media/picture_1.png)\n![](media/chart1.svg)\n"

    new_body, _ = name_docx_pictures(media_dir, media, body, ())

    assert new_body == "![](Picture_1.png)\n![](Picture_2.png)\n![](Picture_3.svg)\n"
    assert _contents(media_dir) == {
        "Picture_1.png": "Picture_2.png",
        "Picture_2.png": "picture_1.png",
        "Picture_3.svg": "chart1.svg",
    }


def test_a_docx_picture_in_a_subfolder_is_moved_up(tmp_path: Path) -> None:
    media_dir, media = _pandoc_media(tmp_path, "a.png", "sub/media/a.png")
    body = "![](/out/media/sub/media/a.png)\n![](/out/media/a.png)\n"

    new_body, _ = name_docx_pictures(media_dir, media, body, ())

    assert new_body == "![](/out/Picture_1.png)\n![](/out/Picture_2.png)\n"
    assert _contents(media_dir) == {
        "Picture_1.png": "sub/media/a.png",
        "Picture_2.png": "a.png",
    }
    assert not (media_dir / "media").exists()


def test_a_docx_picture_whose_new_name_is_taken_keeps_its_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    media_dir, media = _pandoc_media(tmp_path, "Picture_2.png", "image1.png")
    (media_dir / "Picture_1.png").write_text("taken", encoding="utf-8")
    body = "![](/out/doc/media/Picture_2.png)\n![](/out/doc/media/image1.png)\n"

    with caplog.at_level(logging.WARNING):
        new_body, new_media = name_docx_pictures(media_dir, media, body, ())

    assert new_media == ("media/Picture_2.png", "Picture_2.png")
    for order in (new_media, new_media[::-1]):
        linked = rewrite_media_links(new_body, _target(tmp_path, "doc.docx"), order)
        assert linked == "![](doc/media/Picture_2.png)\n![](doc/Picture_2.png)\n"
    assert _contents(media_dir) == {
        "Picture_1.png": "taken",
        "media/Picture_2.png": "Picture_2.png",
        "Picture_2.png": "image1.png",
    }
    assert "Picture_1.png already exists" in caplog.text


def test_a_remote_picture_of_a_docx_keeps_its_address_and_takes_no_number(
    tmp_path: Path,
) -> None:
    media_dir, media = _pandoc_media(tmp_path, "image1.png")
    remote = (
        '![](https://example.com/media/image1.png)\n<img src="https://a.b/c.png">\n'
    )

    new_body, _ = name_docx_pictures(
        media_dir, media, remote + "![](media/image1.png)\n", ()
    )

    assert new_body == remote + "![](Picture_1.png)\n"


def test_a_link_by_the_bare_name_of_a_docx_picture_is_renamed(tmp_path: Path) -> None:
    media_dir, media = _pandoc_media(tmp_path, "image1.png")

    new_body, _ = name_docx_pictures(
        media_dir, media, "`![](image1.png)` `![](some/long/path/image1.png)`\n", ()
    )

    assert new_body == "`![](Picture_1.png)` `![](some/long/path/Picture_1.png)`\n"


def test_an_emf_picture_keeps_its_number_as_a_png(tmp_path: Path) -> None:
    media_dir, media = _pandoc_media(tmp_path, "image1.emf", "image1.png")
    (media_dir / media[0]).write_bytes(_png_bytes())
    body = "![](media/image1.png)\n![](media/image1.emf)\n"

    body, media = name_docx_pictures(media_dir, media, body, ())
    body, media = convert_emf_media(media_dir, media, body)

    assert body == "![](Picture_1.png)\n![](Picture_2.png)\n"
    assert media == ("Picture_2.png", "Picture_1.png")
    assert {path.name for path in media_dir.iterdir()} == set(media)
    assert (media_dir / "Picture_1.png").read_text(encoding="utf-8") == "image1.png"


def test_engine_pictures_keep_their_names(tmp_path: Path) -> None:
    # The engine puts assets directly in media_dir, with no `media/` level.
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    (media_dir / "_page_0_Chart_0.jpeg").write_bytes(b"x")
    media = ("_page_0_Chart_0.jpeg",)
    body = "![](_page_0_Chart_0.jpeg)\n"

    assert name_docx_pictures(media_dir, media, body, ()) == (body, media)
    assert (media_dir / media[0]).exists()


def test_docx_picture_names_without_a_media_folder(tmp_path: Path) -> None:
    # --disable-image-extraction: no media folder exists.
    assert name_docx_pictures(tmp_path / "doc", (), "Text.\n", ()) == ("Text.\n", ())


def test_convert_emf_media_renders_and_renames(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    asset_path = media_dir / "media" / "image1.emf"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(_png_bytes())
    body = "![x](media/image1.emf)\n"

    new_body, new_media = convert_emf_media(media_dir, ("media/image1.emf",), body)

    assert new_media == ("media/image1.png",)
    assert new_body == "![x](media/image1.png)\n"
    assert not asset_path.exists()
    assert (media_dir / "media" / "image1.png").exists()


def test_convert_emf_media_html_img_src(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    asset_path = media_dir / "media" / "image1.wmf"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(_png_bytes())
    body = '<img src="media/image1.wmf" style="width:1in" />\n'

    new_body, new_media = convert_emf_media(media_dir, ("media/image1.wmf",), body)

    assert new_media == ("media/image1.png",)
    assert new_body == '<img src="media/image1.png" style="width:1in" />\n'


def test_convert_emf_media_unrenderable_leaves_file_and_link(tmp_path: Path) -> None:
    # No WMF/EMF renderer and a malformed file both raise OSError; the asset
    # stays.
    media_dir = tmp_path / "doc"
    asset_path = media_dir / "media" / "image1.emf"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(b"not a real image")
    body = "![x](media/image1.emf)\n"

    new_body, new_media = convert_emf_media(media_dir, ("media/image1.emf",), body)

    assert new_media == ("media/image1.emf",)
    assert new_body == body
    assert asset_path.exists()


def test_convert_emf_media_leaves_remote_urls(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    asset_path = media_dir / "media" / "image1.emf"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(_png_bytes())
    body = "![x](https://example.com/fig.emf)\n"

    new_body, new_media = convert_emf_media(media_dir, ("media/image1.emf",), body)

    # The remote link is a different target and stays untouched.
    assert new_body == body
    assert new_media == ("media/image1.png",)


def test_convert_emf_media_leaves_data_uri(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    asset_path = media_dir / "media" / "image1.wmf"
    asset_path.parent.mkdir(parents=True)
    asset_path.write_bytes(_png_bytes())
    body = '<img src="data:image/emf;base64,AAA=" />\n'

    new_body, new_media = convert_emf_media(media_dir, ("media/image1.wmf",), body)

    assert new_body == body
    assert new_media == ("media/image1.png",)


def test_convert_emf_media_no_emf_assets_is_noop(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    body = "![x](media/image1.png)\n"

    new_body, new_media = convert_emf_media(media_dir, ("media/image1.png",), body)

    assert new_body == body
    assert new_media == ("media/image1.png",)


def test_convert_emf_media_no_media_is_noop(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    body = "no images here\n"

    new_body, new_media = convert_emf_media(media_dir, (), body)

    assert (new_body, new_media) == (body, ())


@pytest.mark.parametrize(
    "name",
    [
        "",
        ".",
        "../escape.png",
        "media/../../escape.png",
        "media/../image1.png",
        "/abs/escape.png",
        "C:escape.png",
        "C:/abs/escape.png",
        "//server/share/escape.png",
        "media\\image1.png",
    ],
)
def test_media_path_refuses_a_name_outside_the_folder(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(ConversionError, match="unsafe media asset name"):
        media_path(tmp_path / "doc", name)


@pytest.mark.parametrize("name", ["_page_0_Picture_0.jpeg", "media/image1.png"])
def test_media_path_joins_a_name_inside_the_folder(tmp_path: Path, name: str) -> None:
    media_dir = tmp_path / "doc"

    assert media_path(media_dir, name) == media_dir / name


def test_media_path_refuses_a_name_that_escapes_through_a_link(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = media_dir / "media"
    # A junction needs no privilege on Windows; a symlink does.
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ConversionError, match="unsafe media asset name"):
        media_path(media_dir, "media/escape.png")


def _scene_png(path: Path, box: tuple[int, int, int, int] | None = None) -> None:
    """A 120x90 noise page, or its crop `box` (left, top, right, bottom)."""
    rng = random.Random(7)  # noqa: S311 -- seeded for deterministic test fixtures, not security
    page = Image.new("L", (120, 90))
    page.putdata([rng.randint(0, 255) for _ in range(120 * 90)])
    (page if box is None else page.crop(box)).save(path)


def test_drop_nested_images_drops_a_crop_inside_another_of_its_page(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    outer, inner = "_page_2_Picture_0.png", "_page_2_Picture_1.png"
    _scene_png(media_dir / outer)
    _scene_png(media_dir / inner, (20, 10, 80, 60))
    body = f"![]({outer})\n\n![]({inner})\n"

    new_body, new_media = drop_nested_images(media_dir, (outer, inner), body)

    assert new_media == (outer,)
    assert new_body == f"![]({outer})\n\n"
    assert (media_dir / outer).exists()
    assert not (media_dir / inner).exists()


def test_drop_nested_images_keeps_the_first_of_two_equal_crops(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_0_Picture_1.png")
    for asset in media:
        _scene_png(media_dir / asset)
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_nested_images(media_dir, media, body)

    assert new_media == media[:1]
    assert new_body == f"![]({media[0]})\n"


def test_drop_nested_images_leaves_crops_of_different_pages(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_1_Picture_0.png")
    _scene_png(media_dir / media[0])
    _scene_png(media_dir / media[1], (20, 10, 80, 60))
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_nested_images_leaves_distinct_crops_of_one_page(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_0_Picture_1.png")
    _scene_png(media_dir / media[0])
    other = Image.new("L", (60, 50))
    other.putdata([(x * 7) % 256 for x in range(60 * 50)])
    other.save(media_dir / media[1])
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_nested_images_keeps_a_flat_crop(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_0_Picture_1.png")
    Image.new("L", (100, 80), 255).save(media_dir / media[0])
    Image.new("L", (40, 40), 255).save(media_dir / media[1])
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_nested_images_skips_an_unreadable_asset(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_0_Picture_1.png")
    _scene_png(media_dir / media[0])
    (media_dir / media[1]).write_bytes(b"not an image")
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_nested_images_ignores_assets_without_a_page_number(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("image0.png", "image1.png")
    _scene_png(media_dir / media[0])
    _scene_png(media_dir / media[1], (20, 10, 80, 60))
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_nested_images_drops_a_crop_sticking_out_a_little(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    outer, inner = "_page_0_Picture_0.png", "_page_0_Picture_1.png"
    _scene_png(media_dir / outer, (0, 0, 80, 60))
    _scene_png(media_dir / inner, (45, 10, 85, 50))
    body = f"![]({outer})\n![]({inner})\n"

    new_body, new_media = drop_nested_images(media_dir, (outer, inner), body)

    assert new_media == (outer,)
    assert new_body == f"![]({outer})\n"


def test_drop_nested_images_keeps_a_crop_sticking_out_on_both_axes(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_0_Picture_1.png")
    _scene_png(media_dir / media[0], (0, 0, 80, 60))
    # Its core matches, but only 68% of its area lies inside the other crop.
    _scene_png(media_dir / media[1], (47, 27, 87, 67))
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_nested_images_never_rests_on_a_dropped_crop(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = tuple(f"_page_0_Picture_{n}.png" for n in range(3))
    # The middle crop is 82% inside the first. The last is 83% inside the
    # middle one, but it matches nothing in the first.
    _scene_png(media_dir / media[0], (0, 0, 60, 90))
    _scene_png(media_dir / media[1], (19, 0, 69, 90))
    _scene_png(media_dir / media[2], (39, 0, 75, 90))
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_nested_images(media_dir, media, body)

    assert new_media == (media[0], media[2])
    assert new_body == f"![]({media[0]})\n![]({media[2]})\n"


def test_drop_nested_images_keeps_a_crop_half_outside_another(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Picture_0.png", "_page_0_Picture_1.png")
    _scene_png(media_dir / media[0], (0, 0, 80, 60))
    _scene_png(media_dir / media[1], (30, 10, 110, 50))
    body = "".join(f"![]({asset})\n" for asset in media)

    assert drop_nested_images(media_dir, media, body) == (body, media)


def test_drop_furniture_images_drops_a_logo_beside_a_chart(tmp_path: Path) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    logos = tuple(f"_page_{i}_Picture_1.jpeg" for i in range(5))
    charts = tuple(f"_page_{i}_Chart_0.jpeg" for i in range(5))
    for asset in logos:
        (media_dir / asset).write_bytes(_noise_png_bytes(0))
    for seed, asset in enumerate(charts, start=1):
        (media_dir / asset).write_bytes(_noise_png_bytes(seed))
    media = tuple(sorted(logos + charts))
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_furniture_images(media_dir, media, body)

    assert new_media == charts
    assert new_body == "".join(f"![]({asset})\n" for asset in charts)


def test_drop_nested_images_keeps_the_chart_of_two_equal_crops(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "doc"
    media_dir.mkdir()
    media = ("_page_0_Chart_1.png", "_page_0_Picture_0.png")
    for asset in media:
        _scene_png(media_dir / asset)
    body = "".join(f"![]({asset})\n" for asset in media)

    new_body, new_media = drop_nested_images(media_dir, media, body)

    assert new_media == media[:1]
    assert new_body == f"![]({media[0]})\n"
