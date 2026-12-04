"""Offline unit tests for `wxshare.unpack` security guards and content parsing."""

from __future__ import annotations

import os
import plistlib
import stat
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from wxshare.unpack import (
    UnpackSecurityError,
    extract_urls_from_text,
    strip_staging_prefix,
    unpack_shared_input,
)


def _fixed_now() -> datetime:
    return datetime(2026, 12, 4, 10, 15, 30, tzinfo=timezone.utc)


def test_normal_wechat_zip_utf8_gb18030_html_xml_and_media(tmp_path: Path) -> None:
    zip_path = tmp_path / "wxshare-a1b2c3d4__Lab_Group_Discussion.zip"
    inbox_root = tmp_path / "inbox"

    utf8_txt = (
        "Alice 2026-12-04 09:00\n"
        "Check out this review article: https://mp.weixin.qq.com/s/AbCdEfGh123456\n"
        "Bob 2026-12-04 09:05\n"
        "Companion repository: https://github.com/example/sc-atlas。\n"
    ).encode("utf-8-sig")

    gb_txt = (
        "Charlie 2026-12-04 09:10\n"
        "这是 GB18030 编码导出的历史记录片段，含质控说明。\n"
    ).encode("gb18030")

    xml_card = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<msg xmlns="http://www.w3.org/1999/xhtml">'
        "<appmsg><title>Spatial Omics Methods</title>"
        "<url>https://mp.weixin.qq.com/s?__biz=MzA3&amp;mid=2650&amp;idx=1&amp;sn=deadbeef#rd</url>"
        "</appmsg></msg>"
    ).encode("utf-8")

    html_card = (
        "<html><body>"
        '<a href="https://mp.weixin.qq.com/s?__biz=MzA3&amp;mid=2650&amp;idx=1&amp;sn=deadbeef">Duplicate Link</a>'
        '<a href="https://arxiv.org/abs/2501.00001">arXiv Preprint</a>'
        "</body></html>"
    ).encode("utf-8")

    fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfakeimagebytes"
    fake_pdf = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        info_txt = zipfile.ZipInfo("chat_history.txt")
        info_txt.flag_bits |= 0x800
        info_txt.external_attr = (stat.S_IFREG | 0o755) << 16
        zf.writestr(info_txt, utf8_txt)

        zf.writestr("legacy_gb18030.txt", gb_txt)
        zf.writestr("cards/card.xml", xml_card)
        zf.writestr("cards/links.html", html_card)
        zf.writestr("Image/figure1.png", fake_png)
        zf.writestr("File/protocol.pdf", fake_pdf)
        zf.writestr("__MACOSX/._figure1.png", b"junk")

    summary = unpack_shared_input(zip_path, inbox_root=inbox_root, now=_fixed_now())

    assert summary["title"] == "Lab_Group_Discussion"
    inbox_dir = Path(summary["inbox_dir"])
    assert inbox_dir.is_dir()
    assert inbox_dir.parent.name == "2026-12-04"
    assert inbox_dir.name.startswith("mac_share_101530_")

    # Check 0700 directory mode and 0600 file mode (executable bit stripped)
    assert stat.S_IMODE(inbox_dir.stat().st_mode) == 0o700
    extracted_txt = inbox_dir / "chat_history.txt"
    assert stat.S_IMODE(extracted_txt.stat().st_mode) == 0o600
    assert not (inbox_dir / "__MACOSX").exists()

    assert len(summary["transcript_files"]) == 4
    assert summary["transcript_line_count"] >= 6
    assert "GB18030 编码导出的历史记录片段" in summary["preview_text"]

    assert summary["wechat_article_urls"] == [
        "https://mp.weixin.qq.com/s/AbCdEfGh123456",
        "https://mp.weixin.qq.com/s?__biz=MzA3&mid=2650&idx=1&sn=deadbeef#rd",
    ]
    assert summary["other_urls"] == [
        "https://github.com/example/sc-atlas",
        "https://arxiv.org/abs/2501.00001",
    ]

    rel_atts = {a["rel_path"] for a in summary["attachments"]}
    assert rel_atts == {"File/protocol.pdf", "Image/figure1.png"}
    assert len(summary["attachment_paths"]) == 2


@pytest.mark.parametrize(
    "bad_entry",
    [
        "../escaped.txt",
        "nested/../../escaped.txt",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "C:\\temp\\evil.txt",
    ],
)
def test_zip_slip_path_traversal_rejected(tmp_path: Path, bad_entry: str) -> None:
    zip_path = tmp_path / "malicious_slip.zip"
    inbox_root = tmp_path / "inbox"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(bad_entry, b"evil")

    with pytest.raises(UnpackSecurityError):
        unpack_shared_input(zip_path, inbox_root=inbox_root, now=_fixed_now())

    day_dir = inbox_root / "2026-12-04"
    assert not day_dir.exists() or list(day_dir.iterdir()) == []


def test_zip_symlink_and_input_symlink_rejected(tmp_path: Path) -> None:
    zip_path = tmp_path / "symlink_attack.zip"
    inbox_root = tmp_path / "inbox"
    with zipfile.ZipFile(zip_path, "w") as zf:
        sym = zipfile.ZipInfo("secret_link.txt")
        sym.create_system = 3
        sym.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(sym, b"/Users/alice/.ssh/id_ed25519")

    with pytest.raises(UnpackSecurityError, match="Symlink"):
        unpack_shared_input(zip_path, inbox_root=inbox_root, now=_fixed_now())

    real_txt = tmp_path / "real.txt"
    real_txt.write_text("hello", encoding="utf-8")
    sym_input = tmp_path / "sym_input.txt"
    sym_input.symlink_to(real_txt)
    with pytest.raises(UnpackSecurityError, match="Symlink"):
        unpack_shared_input(sym_input, inbox_root=inbox_root, now=_fixed_now())


def test_zip_file_count_and_streaming_size_caps_rejected(tmp_path: Path) -> None:
    many_zip = tmp_path / "too_many.zip"
    inbox_root = tmp_path / "inbox"
    with zipfile.ZipFile(many_zip, "w") as zf:
        for i in range(6):
            zf.writestr(f"f_{i}.txt", b"ok")

    with pytest.raises(UnpackSecurityError, match="count exceeds cap"):
        unpack_shared_input(many_zip, inbox_root=inbox_root, max_files=5, now=_fixed_now())

    big_zip = tmp_path / "too_big.zip"
    with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.txt", b"A" * 4096)

    with pytest.raises(UnpackSecurityError, match="exceeds cap"):
        unpack_shared_input(big_zip, inbox_root=inbox_root, max_total_bytes=1024, now=_fixed_now())

    # Lying header test: central directory claims 16 bytes, stream inflates to 4096 bytes
    raw_bytes = bytearray(big_zip.read_bytes())
    patched = bytes(raw_bytes).replace((4096).to_bytes(4, "little"), (16).to_bytes(4, "little"))
    lying_zip = tmp_path / "lying_bomb.zip"
    lying_zip.write_bytes(patched)
    with pytest.raises(UnpackSecurityError):
        unpack_shared_input(lying_zip, inbox_root=inbox_root, max_total_bytes=1024, now=_fixed_now())

    day_dir = inbox_root / "2026-12-04"
    assert not day_dir.exists() or list(day_dir.iterdir()) == []


def test_non_zip_url_webloc_text_and_docx_single_file(tmp_path: Path) -> None:
    inbox_root = tmp_path / "inbox"

    url_file = tmp_path / "wxshare-1234abcd__shared_link.url"
    url_file.write_text(
        "[InternetShortcut]\n"
        "URL=http://mp.weixin.qq.com/s/Article99\n"
        "Title=Weekly Spatial Omics Digest\n",
        encoding="utf-8",
    )
    s_url = unpack_shared_input(url_file, inbox_root=inbox_root, cleanup_source=True, now=_fixed_now())
    assert not url_file.exists()
    assert s_url["title"] == "Weekly Spatial Omics Digest"
    assert s_url["wechat_article_urls"] == ["http://mp.weixin.qq.com/s/Article99"]

    webloc_file = tmp_path / "article.webloc"
    webloc_file.write_bytes(
        plistlib.dumps({"URL": "https://mp.weixin.qq.com/s/WeblocTest88"}, fmt=plistlib.FMT_BINARY)
    )
    s_webloc = unpack_shared_input(webloc_file, inbox_root=inbox_root, now=_fixed_now())
    assert s_webloc["wechat_article_urls"] == ["https://mp.weixin.qq.com/s/WeblocTest88"]

    txt_file = tmp_path / "wxshare-beef1234__shared_text.txt"
    txt_file.write_text(
        "Team sync tomorrow at 3pm\nReference: https://example.org/protocol",
        encoding="utf-8",
    )
    s_txt = unpack_shared_input(txt_file, inbox_root=inbox_root, now=_fixed_now())
    assert s_txt["title"] == "Team sync tomorrow at 3pm"
    assert s_txt["other_urls"] == ["https://example.org/protocol"]
    assert s_txt["transcript_line_count"] == 2

    # .docx is a ZIP container internally — must stay intact as a single attachment
    docx_file = tmp_path / "wxshare-cafe0001__proposal.docx"
    with zipfile.ZipFile(docx_file, "w") as zf:
        zf.writestr("[Content_Types].xml", b"<Types></Types>")
        zf.writestr("word/document.xml", b"<w:document>hello</w:document>")
    s_docx = unpack_shared_input(docx_file, inbox_root=inbox_root, now=_fixed_now())
    assert s_docx["title"] == "proposal"
    assert s_docx["transcript_files"] == []
    assert len(s_docx["attachments"]) == 1
    assert s_docx["attachments"][0]["rel_path"] == "proposal.docx"
    assert os.path.isfile(s_docx["attachment_paths"][0])


def test_extract_urls_dedup_and_staging_prefix_strip() -> None:
    raw = (
        "Link 1: https://mp.weixin.qq.com/s/SameId#rd，"
        "Link 2: https://mp.weixin.qq.com/s/SameId "
        "Link 3: http://mp.weixin.qq.com/s?__biz=AAA&amp;mid=1&amp;idx=1。"
        "Docs: https://docs.python.org/3/library/zipfile.html)."
    )
    wx_urls, other_urls = extract_urls_from_text(raw)
    assert wx_urls == [
        "https://mp.weixin.qq.com/s/SameId#rd",
        "http://mp.weixin.qq.com/s?__biz=AAA&mid=1&idx=1",
    ]
    assert other_urls == ["https://docs.python.org/3/library/zipfile.html"]
    assert strip_staging_prefix("wxshare-deadbeef01__report.pdf") == "report.pdf"
