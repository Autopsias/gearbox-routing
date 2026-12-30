#!/usr/bin/env python3
"""Unit tests for skills/spec-builder/scripts/scrub_views.py (VW-02 / U35)."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT = SCRIPT_DIR / "scrub_views.py"
REFS_DIR = SCRIPT_DIR.parent / "references"


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _write_ooxml(path: Path, members: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return path


def _clean_docx(path: Path) -> Path:
    return _write_ooxml(
        path,
        {
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Clean Executive Brief</dc:title>"
                "</cp:coreProperties>"
            ),
            "word/document.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Approved summary without secrets.</w:t></w:r></w:p></w:body>"
                "</w:document>"
            ),
            "_rels/.rels": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
                ' Target="word/document.xml"/>'
                "</Relationships>"
            ),
        },
    )


def _clean_pptx(path: Path) -> Path:
    return _write_ooxml(
        path,
        {
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Clean Decision Deck</dc:title>"
                "</cp:coreProperties>"
            ),
            "ppt/slides/slide1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
                ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>OKR-1 target is 92%.</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
                "</p:sld>"
            ),
        },
    )


def test_clean_controls_exit_zero(tmp_path: Path) -> None:
    html = tmp_path / "brief.html"
    html.write_text("<!DOCTYPE html><html><body><h1>Clean View</h1><p>Relative docs/spec/prd.md</p></body></html>", encoding="utf-8")
    md = tmp_path / "brief.md"
    md.write_text("# Clean Brief\n\nTarget: 92% first-stop hit rate.\n", encoding="utf-8")
    docx = _clean_docx(tmp_path / "brief.docx")
    pptx = _clean_pptx(tmp_path / "deck.pptx")

    res = _run_cli(str(html), str(md), str(docx), str(pptx), "--deny", "ProjectCodenameX")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "0 findings" in res.stdout


@pytest.mark.parametrize(
    ("filename", "content", "expected_rule", "secret_token"),
    [
        ("view.html", "<html><body><!-- TOP_SECRET_DRAFT_NOTE --></body></html>", "html-comment", "TOP_SECRET_DRAFT_NOTE"),
        ("view_bang.html", "<html><body><!-- INTERNAL_BANG_NOTE --!></body></html>", "html-comment", "INTERNAL_BANG_NOTE"),
        ("view_eof.html", "<html><body><p>ok</p><!-- INTERNAL_EOF_NOTE", "html-comment", "INTERNAL_EOF_NOTE"),
        ("view.md", "# Title\n<!-- INTERNAL_REVIEW_TODO -->\nBody\n", "html-comment", "INTERNAL_REVIEW_TODO"),
        ("mac.html", "<p>Opened from /Users/alice_secret/repo/SPEC.md</p>", "local-path", "alice_secret"),
        ("linux.md", "Log: /home/bob_secret/work/spec.md\n", "local-path", "bob_secret"),
        ("win.md", r"File: C:\Users\carol_secret\Documents\spec.md", "local-path", "carol_secret"),
        ("uri.html", '<a href="file:///Users/dave_secret/out.html">link</a>', "local-path", "dave_secret"),
        ("macos_priv.html", "<p>Tmp: /private/var/folders/ml/xyz/T/secret_draft.html</p>", "local-path", "secret_draft"),
        ("macos_var.md", "Cache: /var/folders/ml/xyz/T/var_secret.md\n", "local-path", "var_secret"),
        ("linux_tmp.md", "Build: /tmp/secret_build_dir/out.html\n", "local-path", "secret_build_dir"),
        ("linux_opt.html", "<p>Bin: /opt/internal_tool/run</p>", "local-path", "internal_tool"),
        ("linux_etc.md", "Config: /etc/secret_hosts\n", "local-path", "secret_hosts"),
        ("linux_mnt.md", "Share: /mnt/secret_drive/spec.md\n", "local-path", "secret_drive"),
        ("macos_vol.html", "<p>Disk: /Volumes/SecretBackup/deck.html</p>", "local-path", "SecretBackup"),
        ("linux_root.md", "Key: /root/secret_notes.txt\n", "local-path", "secret_notes"),
        ("linux_srv.md", "App: /srv/secret_app/config.yaml\n", "local-path", "secret_app"),
        ("linux_media.html", "<p>USB: /media/secret_usb/doc.md</p>", "local-path", "secret_usb"),
        ("win_drive.md", r"Repo: D:\Projects\SecretAlpha\spec.md", "local-path", "SecretAlpha"),
        ("win_unc.md", r"Share: \\fileserver01\SecretShare\brief.docx", "local-path", "SecretShare"),
    ],
)
def test_text_view_planted_faults_fail_without_leaking_payload(
    tmp_path: Path, filename: str, content: str, expected_rule: str, secret_token: str
) -> None:
    f = tmp_path / filename
    f.write_text(content, encoding="utf-8")
    res = _run_cli(str(f))
    assert res.returncode == 1
    assert f"[{expected_rule}]" in res.stdout
    assert secret_token not in res.stdout
    assert secret_token not in res.stderr


@pytest.mark.parametrize(
    ("ext", "member", "xml_body", "expected_rule", "secret_token"),
    [
        (
            ".docx",
            "docProps/core.xml",
            '<?xml version="1.0"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>AliceSecretAuthor</dc:creator></cp:coreProperties>',
            "ooxml-metadata",
            "AliceSecretAuthor",
        ),
        (
            ".pptx",
            "docProps/core.xml",
            '<?xml version="1.0"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"><cp:lastModifiedBy>BobSecretEditor</cp:lastModifiedBy></cp:coreProperties>',
            "ooxml-metadata",
            "BobSecretEditor",
        ),
        (
            ".docx",
            "docProps/custom.xml",
            '<?xml version="1.0"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="Author"><vt:lpwstr>CarolCustomOwner</vt:lpwstr></property></Properties>',
            "ooxml-metadata",
            "CarolCustomOwner",
        ),
        (
            ".docx",
            "word/comments.xml",
            '<?xml version="1.0"?><w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:comment w:id="1" w:author="DaveReviewer" w:initials="DR"><w:p><w:r><w:t>Fix this</w:t></w:r></w:p></w:comment></w:comments>',
            "ooxml-metadata",
            "DaveReviewer",
        ),
        (
            ".pptx",
            "ppt/commentAuthors.xml",
            '<?xml version="1.0"?><p:cmAuthorLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cmAuthor id="0" name="EveSlideAuthor" initials="ES"/></p:cmAuthorLst>',
            "ooxml-metadata",
            "EveSlideAuthor",
        ),
        (
            ".docx",
            "word/_rels/settings.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate" Target="file:///Users/frank_secret/corp.dotx" TargetMode="External"/></Relationships>',
            "ooxml-local-path",
            "frank_secret",
        ),
        (
            ".pptx",
            "customXml/item1.xml",
            '<?xml version="1.0"?><meta><sourcePath>/home/grace_secret/private/deck.md</sourcePath></meta>',
            "ooxml-local-path",
            "grace_secret",
        ),
    ],
)
def test_ooxml_planted_faults_detected_without_leaking_values(
    tmp_path: Path, ext: str, member: str, xml_body: str, expected_rule: str, secret_token: str
) -> None:
    archive = _write_ooxml(tmp_path / f"sample{ext}", {member: xml_body})
    res = _run_cli(str(archive))
    assert res.returncode == 1
    assert f"[{expected_rule}]" in res.stdout
    assert member in res.stdout
    assert secret_token not in res.stdout
    assert secret_token not in res.stderr


def test_deny_and_deny_file_across_html_and_ooxml_never_leak_term(tmp_path: Path) -> None:
    deny_file = tmp_path / "deny.txt"
    deny_file.write_text("# confidential codenames\n\nProjectFalcon99\n", encoding="utf-8")

    html = tmp_path / "view.html"
    html.write_text("<p>Launch plan for ProjectFalcon99</p>", encoding="utf-8")

    pptx = _write_ooxml(
        tmp_path / "deck.pptx",
        {
            "ppt/slides/slide1.xml": '<?xml version="1.0"?><p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld>SecretVendorOmega</p:cSld></p:sld>',
        },
    )

    res = _run_cli(str(html), str(pptx), "--deny-file", str(deny_file), "--deny", "SecretVendorOmega")
    assert res.returncode == 1
    assert "[deny-term]" in res.stdout
    assert "[ooxml-deny-term]" in res.stdout
    assert "ProjectFalcon99" not in res.stdout
    assert "SecretVendorOmega" not in res.stdout


def test_cli_flags_match_views_compiler_and_contract() -> None:
    script_src = SCRIPT.read_text(encoding="utf-8")
    views_doc = (REFS_DIR / "views-compiler.md").read_text(encoding="utf-8")
    contract_doc = (REFS_DIR / "contract.md").read_text(encoding="utf-8")
    for flag in ("--deny", "--deny-file"):
        assert f'"{flag}"' in script_src
        assert flag in views_doc
        assert flag in contract_doc


def test_missing_path_and_missing_deny_file_exit_nonzero(tmp_path: Path) -> None:
    res1 = _run_cli(str(tmp_path / "nonexistent.html"))
    assert res1.returncode != 0
    assert "path not found" in res1.stderr

    clean = tmp_path / "clean.md"
    clean.write_text("# Clean\n", encoding="utf-8")
    res2 = _run_cli(str(clean), "--deny-file", str(tmp_path / "missing-deny.txt"))
    assert res2.returncode != 0
    assert "deny file not found" in res2.stderr


def test_obfuscated_and_split_deny_terms_detected_across_html_docx_pptx(tmp_path: Path) -> None:
    html_split = tmp_path / "split.html"
    html_split.write_text("<p><b>Ex</b>ampleProject launch</p>", encoding="utf-8")

    html_ent = tmp_path / "entities.html"
    html_ent.write_text("<p>&#x45;xampleProject &amp; Acme&amp;Co</p>", encoding="utf-8")

    docx_split = _write_ooxml(
        tmp_path / "split.docx",
        {
            "word/document.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Ex</w:t></w:r><w:r><w:t>ampleProject</w:t></w:r></w:p></w:body>"
                "</w:document>"
            ),
        },
    )
    pptx_split = _write_ooxml(
        tmp_path / "split.pptx",
        {
            "ppt/slides/slide1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
                ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Ex</a:t></a:r><a:r><a:t>ampleProject</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>"
                "</p:sld>"
            ),
        },
    )

    for target in (html_split, html_ent, docx_split, pptx_split):
        res = _run_cli(str(target), "--deny", "ExampleProject")
        assert res.returncode == 1, f"missed split/encoded deny term in {target.name}: {res.stdout}"
        assert "ExampleProject" not in res.stdout
        assert "ExampleProject" not in res.stderr


def test_custom_property_name_never_leaked_in_diagnostics(tmp_path: Path) -> None:
    docx = _write_ooxml(
        tmp_path / "custom.docx",
        {
            "docProps/custom.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"'
                ' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
                '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="Owner ExampleProject">'
                "<vt:lpwstr>Jane</vt:lpwstr></property></Properties>"
            ),
        },
    )
    res = _run_cli(str(docx), "--deny", "ExampleProject")
    assert res.returncode == 1
    assert "[ooxml-metadata]" in res.stdout
    assert "ExampleProject" not in res.stdout
    assert "ExampleProject" not in res.stderr
    assert "Owner ExampleProject" not in res.stdout


def test_tracked_changes_author_detected_and_clean_pptx_name_allowed(tmp_path: Path) -> None:
    docx = _write_ooxml(
        tmp_path / "tracked.docx",
        {
            "word/document.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:ins w:id="1" w:author="TrackedAuthorAlice">'
                "<w:r><w:t>Added clause</w:t></w:r></w:ins></w:p></w:body></w:document>"
            ),
        },
    )
    res = _run_cli(str(docx))
    assert res.returncode == 1
    assert "[ooxml-metadata]" in res.stdout
    assert "word/document.xml" in res.stdout
    assert "TrackedAuthorAlice" not in res.stdout
    assert "TrackedAuthorAlice" not in res.stderr

    clean_pptx = _write_ooxml(
        tmp_path / "clean-shape.pptx",
        {
            "ppt/slides/slide1.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                '<p:cSld><p:spTree><p:sp><p:nvSpPr><p:cNvPr id="2" name="Title 1"/></p:nvSpPr></p:sp></p:spTree></p:cSld>'
                "</p:sld>"
            ),
        },
    )
    res_clean = _run_cli(str(clean_pptx))
    assert res_clean.returncode == 0, res_clean.stdout + res_clean.stderr


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be", "utf-8-sig"])
def test_utf16_and_bom_ooxml_parts_checked_without_leaking(tmp_path: Path, encoding: str) -> None:
    xml_str = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:creator>Utf16SecretCreator</dc:creator>"
        "</cp:coreProperties>"
    )
    if encoding == "utf-8-sig":
        xml_str = xml_str.replace("UTF-16", "UTF-8")
    raw = xml_str.encode(encoding)
    if encoding == "utf-16-be":
        raw = b"\xfe\xff" + raw
    docx = _write_ooxml(tmp_path / f"bom-{encoding}.docx", {"docProps/core.xml": raw})
    res = _run_cli(str(docx))
    assert res.returncode == 1, res.stdout + res.stderr
    assert "[ooxml-metadata]" in res.stdout
    assert "docProps/core.xml" in res.stdout
    assert "Utf16SecretCreator" not in res.stdout
    assert "Utf16SecretCreator" not in res.stderr


@pytest.mark.parametrize(
    "md_text",
    [
        "Launch **Ex**ampleProject soon.\n",
        "Launch *Ex*ampleProject soon.\n",
        "Launch __Ex__ampleProject soon.\n",
        "Launch _Ex_ampleProject soon.\n",
        "Launch `Ex`ampleProject soon.\n",
    ],
)
def test_markdown_inline_formatted_deny_terms_caught(tmp_path: Path, md_text: str) -> None:
    md = tmp_path / "formatted.md"
    md.write_text(md_text, encoding="utf-8")
    res = _run_cli(str(md), "--deny", "ExampleProject")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "[deny-term]" in res.stdout
    assert "ExampleProject" not in res.stdout
    assert "ExampleProject" not in res.stderr


def test_unparseable_ooxml_part_fails_closed_and_scans_raw_text(tmp_path: Path) -> None:
    malformed = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:creator>BrokenXmlAuthor</dc:creator>"
    )
    docx = _write_ooxml(tmp_path / "broken-core.docx", {"docProps/core.xml": malformed})
    res = _run_cli(str(docx))
    assert res.returncode == 1, res.stdout + res.stderr
    assert "[ooxml-unparseable-xml]" in res.stdout
    assert "BrokenXmlAuthor" not in res.stdout
    assert "BrokenXmlAuthor" not in res.stderr

    malformed_with_deny = malformed + "<dc:description>ExampleProject /mnt/secret/file</dc:description>"
    docx2 = _write_ooxml(tmp_path / "broken-deny.docx", {"docProps/core.xml": malformed_with_deny})
    res2 = _run_cli(str(docx2), "--deny", "ExampleProject")
    assert res2.returncode == 1, res2.stdout + res2.stderr
    assert "[ooxml-unparseable-xml]" in res2.stdout
    assert "[ooxml-deny-term]" in res2.stdout
    assert "[ooxml-local-path]" in res2.stdout
    assert "ExampleProject" not in res2.stdout
    assert "ExampleProject" not in res2.stderr


@pytest.mark.parametrize(
    ("member", "content"),
    [
        (
            "word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><!-- ExampleProject note --><w:body/></w:document>',
        ),
        (
            "customXml/item1.xml",
            '<?xml version="1.0"?><root><ExampleProject>clean text</ExampleProject></root>',
        ),
        (
            "customXml/ExampleProject.xml",
            '<?xml version="1.0"?><root><item>clean text</item></root>',
        ),
        (
            "word/media/ExampleProject.png",
            b"\x89PNG\r\n\x1a\n",
        ),
    ],
)
def test_ooxml_comments_tag_names_and_member_names_checked_and_redacted(
    tmp_path: Path, member: str, content: str | bytes
) -> None:
    docx = _write_ooxml(tmp_path / "hidden-deny.docx", {member: content})
    res = _run_cli(str(docx), "--deny", "ExampleProject")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "[ooxml-deny-term]" in res.stdout
    assert "ExampleProject" not in res.stdout
    assert "ExampleProject" not in res.stderr


def test_diagnostics_redact_denied_term_in_member_and_element_names(tmp_path: Path) -> None:
    docx = _write_ooxml(
        tmp_path / "redact-meta.docx",
        {
            "customXml/ExampleProject.xml": (
                '<?xml version="1.0"?><ExampleProject>Trigger text ExampleProject</ExampleProject>'
            ),
        },
    )
    res = _run_cli(str(docx), "--deny", "ExampleProject")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "[ooxml-deny-term]" in res.stdout
    assert "[REDACTED]" in res.stdout
    assert "ExampleProject" not in res.stdout
    assert "ExampleProject" not in res.stderr
