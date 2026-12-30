# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The package checks in front of python-docx and python-pptx (vaf/core/office_package.py):
what a Word or PowerPoint file unpacks to, its tags and attributes and its number of parts are
bounded before the library sees it, ordinary large documents open, and every surface that
opens one shows the refusal."""
import asyncio
import base64
import io
import os
import random
import struct
import sys
import tempfile
import threading
import unicodedata
import warnings
import zipfile
import zlib

import pytest

from workbook_packages import replace, rewrite, saved

docx = pytest.importorskip("docx")
pptx = pytest.importorskip("pptx")

from vaf.core import office_package, path_jail  # noqa: E402
from vaf.core.office_package import (OfficeFileUnreadable, checked_office_bytes,  # noqa: E402
                                     open_powerpoint, open_word)

OPENERS = {"docx": open_word, "pptx": open_powerpoint}
LABELS = {"docx": "Word", "pptx": "PowerPoint", "xlsx": "Excel"}
MAIN = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml"}
RELS = {"docx": "word/_rels/document.xml.rels", "pptx": "ppt/_rels/presentation.xml.rels"}
TYPES = "[Content_Types].xml"
OVER = 257 * 1024 * 1024
TOO_BIG = "too large to open here (over 256 MB unpacked)"


openpyxl = pytest.importorskip("openpyxl")
# Made before any test replaces a library.
_PACKAGES = {"docx": saved(docx.Document()), "pptx": saved(pptx.Presentation()),
             "xlsx": saved(openpyxl.Workbook())}


def _package(kind: str) -> bytes:
    return _PACKAGES[kind]


def _typed(extension: str, content_type: str):
    entry = f'<Default Extension="{extension}" ContentType="{content_type}"/>'.encode()
    return {TYPES: lambda xml: xml.replace(b"</Types>", entry + b"</Types>")}


def _linked(kind: str, target: str, reltype: str = "urn:x") -> dict:
    entry = f'<Relationship Id="rId900" Type="{reltype}" Target="{target}"/>'.encode()
    return {RELS[kind]: replace(b"</Relationships>", entry + b"</Relationships>")}


def _with_zeros(data: bytes, name: str, size: int) -> bytes:
    """``data`` with a part of ``size`` zeros, written in pieces."""
    out = io.BytesIO(data)
    with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        with zf.open(name, "w") as part:
            for _ in range(size >> 20):
                part.write(bytes(1 << 20))
    return out.getvalue()


def _declared(data: bytes, name: str, size: int, crc: int) -> bytes:
    """``data`` whose member ``name`` declares ``size`` and ``crc`` in both of its headers."""
    out = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info, start = zf.getinfo(name), zf.start_dir
    struct.pack_into("<L", out, info.header_offset + 14, crc)
    struct.pack_into("<L", out, info.header_offset + 22, size)
    entry = start
    while out[entry + 46:entry + 46 + len(name)] != name.encode():
        entry = out.index(b"PK\x01\x02", entry + 4)
    struct.pack_into("<L", out, entry + 16, crc)
    struct.pack_into("<L", out, entry + 24, size)
    return bytes(out)


@pytest.fixture(scope="module")
def large():
    """A .docx and a .pptx over the unpacked cap, by whether the document names the part."""
    made = {}
    for kind in OPENERS:
        for named in (True, False):
            folder = "word" if kind == "docx" else "ppt"
            edits = _typed("zero", "application/octet-stream")
            if named:
                edits.update(_linked(kind, "part.zero"))
            made[kind, named] = _with_zeros(rewrite(_package(kind), edits),
                                            f"{folder}/part.zero", OVER)
    return made


@pytest.fixture
def library(monkeypatch):
    """Counts the packages that reach python-docx, python-pptx or openpyxl."""
    reached = []
    monkeypatch.setenv("VAF_WORKBOOK_WORKERS", "0")
    monkeypatch.setattr(docx, "Document", lambda package: reached.append("docx"))
    monkeypatch.setattr(pptx, "Presentation", lambda package: reached.append("pptx"))
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: reached.append("xlsx"))
    return reached


def _open(kind: str, data: bytes, **limits):
    if kind == "xlsx":
        from vaf.core.office_package import open_workbook
        return open_workbook(io.BytesIO(data), **limits)
    return OPENERS[kind](io.BytesIO(data), **limits)


def _refusal(kind: str, data: bytes, **limits) -> tuple:
    with pytest.raises(OfficeFileUnreadable) as refused:
        _open(kind, data, **limits)
    return str(refused.value), refused.value.reason


# ---- size ------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["docx", "pptx"])
@pytest.mark.parametrize("named", [True, False])
def test_what_a_file_unpacks_to_is_capped(large, library, kind, named):
    """Over 256 MB in all is refused before the library, also in a part nothing names.
    MUTATION: drop `_check_unpacked` in `checked_office_bytes` - red."""
    assert len(large[kind, named]) < 4 << 20
    assert _refusal(kind, large[kind, named]) == (TOO_BIG, "too_large")
    assert library == []


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_the_unpacked_cap_is_the_callers_to_lower(library, kind):
    data = _with_zeros(_package(kind), "extra.bin", 2 << 20)
    assert _refusal(kind, data, max_unpacked_bytes=1 << 20) == (
        "too large to open here (over 1 MB unpacked)", "too_large")
    assert library == []
    _open(kind, data)
    assert library == [kind]


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED])
def test_a_part_holds_what_it_declares(library, kind, method):
    """A part with more in it than its header says is refused before the library, with a
    matching checksum too. MUTATION: read each part with the size it declares - red."""
    out = io.BytesIO(_package(kind))
    with zipfile.ZipFile(out, "a", method) as zf:
        zf.writestr("extra.bin", b"." * 300_000)
    data = _declared(out.getvalue(), "extra.bin", 1_000, zlib.crc32(b"." * 1_000))
    assert _refusal(kind, data) == (f"not a valid {LABELS[kind]} file", "invalid")
    assert library == []
    _open(kind, out.getvalue())
    assert library == [kind]


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_a_part_packed_another_way_is_refused(library, monkeypatch, kind):
    """Office stores or deflates, and nothing is read before every part was looked at: a
    Python without a bound in its bzip2 and lzma readers unpacks a member whole. MUTATIONS:
    drop the check of the compression method - red; make it part by part - red; make it after
    the content types were read - red."""
    packed = {}
    for method in (zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2):
        for changed in (TYPES, "extra.bin"):
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(_package(kind))) as zf, zipfile.ZipFile(
                    out, "w", zipfile.ZIP_DEFLATED) as made:
                for name in zf.namelist():
                    made.writestr(name, zf.read(name), method if name == changed else None)
                if changed == "extra.bin":
                    made.writestr(changed, b"x" * 1_000, method)
            packed[method, changed] = out.getvalue()
    read = []
    monkeypatch.setattr(office_package, "_member_pieces",
                        lambda zf, info, label: read.append(info.filename) or iter(()))
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda *a, **k: pytest.fail("read"))
    for method in (zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2):
        for name in (TYPES, "extra.bin"):
            assert _refusal(kind, packed[method, name]) == (
                f"not a valid {LABELS[kind]} file", "invalid")
    assert library == [] and read == []


# ---- markup ----------------------------------------------------------------------------------

def _with_xml(kind: str, xml: bytes) -> bytes:
    return rewrite(_package(kind), add={"extra.xml": xml})


def _over_markup(limit: int) -> tuple:
    return (f"too large to open here (over {limit:,} elements, attributes and texts)", "too_large")


@pytest.mark.parametrize("kind", ["docx", "pptx"])
@pytest.mark.parametrize("lead", [b"", b"\xef\xbb\xbf", b" " * 70_000],
                         ids=["plain", "marked", "after_white_space"])
def test_tags_and_attributes_are_capped(library, kind, lead):
    """What lxml builds is bounded before it runs: each tag one, each attribute two, in any
    XML part, after a byte order mark or a long run of white space, each text between two
    tags one. MUTATIONS: count no "<" - red; count "=" once - red; count no text - red; judge
    only the first piece of a part - red."""
    limit = 150_000
    _open(kind, _package(kind), max_markup=limit)
    assert library.pop() == kind
    tags = lead + b"<a>" + b"<b/>" * limit + b"</a>"
    attributes = lead + b"<a " + b" ".join(b'x%d="1"' % k for k in range(limit // 2 + 1)) + b"/>"
    texts = lead + b"<a>" + b"<b/>x" * (limit // 2) + b"</a>"
    for xml in (tags, attributes, texts):
        assert _refusal(kind, _with_xml(kind, xml), max_markup=limit) == _over_markup(limit)
    assert library == []
    # The same bytes in a part that is no XML build nothing.
    _open(kind, rewrite(_package(kind), add={"extra.bin": b"." + tags}), max_markup=limit)
    assert library == [kind]


def test_what_is_counted_does_not_depend_on_the_pieces():
    """zipfile hands a part over in pieces of its choosing. MUTATION: judge a "<" or ">" that
    ends a piece without the byte after it - red."""
    xml = (b'<?xml version="1.0" encoding="UTF-8"?><a b="1"><c>one</c><c/>two<!-- x -->\n'
           b"<d>" + b"<e></e>f" * 200 + b"</d></a>")
    whole = office_package._Markup("Word")
    texts = 3 + 200                               # one, two, the line end; f
    assert whole.feed(xml) == xml.count(b"<") + 2 * xml.count(b"=") + texts
    assert whole.elements == 6 + 200              # the declaration, a, c, c, the comment, d; e
    for size in (1, 2, 3, 7):
        split = office_package._Markup("Word")
        assert sum(split.feed(xml[at:at + size]) for at in range(0, len(xml), size)) \
            == xml.count(b"<") + 2 * xml.count(b"=") + texts
        assert split.elements == whole.elements


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("prefix", ["\u012f", "\u2f61", "\u2f2f", "a"])
def test_a_utf16_relationship_is_counted_whatever_its_prefix(library, codec, prefix):
    """The byte after "<" can be half of a letter there. MUTATION: take it for the "/" of an end
    tag in UTF-16 as well - red, for each byte order."""
    from lxml import etree
    many = f'<{prefix}:Relationship Id="x" Type="t" Target="u"/>' * 300
    xml = (f'\ufeff<?xml version="1.0" encoding="UTF-16"?><{prefix}:Relationships xmlns:{prefix}='
           '"http://schemas.openxmlformats.org/package/2006/relationships">'
           + many + f"</{prefix}:Relationships>").encode(codec)
    assert len(etree.fromstring(xml)) == 300
    for size in (len(xml), 1, 2, 7):
        counted = office_package._Markup("Word")
        for at in range(0, len(xml), size):
            counted.feed(xml[at:at + size])
        assert counted.elements >= 301, size
    data = rewrite(_package("docx"), add={"word/_rels/x.xml.rels": xml})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(office_package, "_MAX_LINKS", 250)
        assert _refusal("docx", data)[1] == "too_large"
    assert library == []


def test_text_that_grows_in_the_tree_is_counted(library):
    """lxml holds a Thai letter of one byte in three. MUTATION: count no growth - red."""
    limit = 150_000
    for encoding, opens in (("TIS-620", False), ("UTF-8", True)):
        xml = (f'<?xml version="1.0" encoding="{encoding}"?><a>'.encode()
               + (b"\xa1" if encoding == "TIS-620" else b"a") * (75 * limit) + b"</a>")
        if opens:
            _open("docx", _with_xml("docx", xml), max_markup=limit)
        else:
            assert _refusal("docx", _with_xml("docx", xml), max_markup=limit) == _over_markup(
                limit)
    assert library == ["docx"]


def test_the_default_markup_cap(library):
    """4,000,000 in all, summed over the parts. MUTATION: judge each part alone - red."""
    half = b"<a>" + b"<b/>" * 2_000_000 + b"</a>"
    data = rewrite(_package("docx"), add={"one.xml": half, "two.xml": half})
    assert _refusal("docx", data) == _over_markup(4_000_000)
    assert library == []


@pytest.mark.parametrize("kind", ["docx", "pptx"])
@pytest.mark.parametrize("xml", [
    b"<!DOCTYPE a [<!ATTLIST b c CDATA 'd'>]><a><b/></a>",
    b"\n" * (64 * 1024 - 5) + b"<!DOCTYPE a><a/>",
    b"<!--" + b"." * (64 * 1024 - 11) + b"--><!DOCTYPE a><a/>",
    "\ufeff<!DOCTYPE a><a/>".encode("utf-16-le"),
    "<!DOCTYPE a><a/>".encode("utf-16-be"),
], ids=["plain", "after_white_space", "over_two_pieces", "utf16_mark", "utf16_plain"])
def test_a_document_type_is_refused(library, kind, xml):
    """A document type can make a part build more than its tags say. MUTATIONS: drop
    the rule - red; search each piece alone - red (over_two_pieces); leave the NULs in - red
    (utf16)."""
    assert _refusal(kind, _with_xml(kind, xml)) == (f"not a valid {LABELS[kind]} file", "invalid")
    assert library == []


@pytest.mark.parametrize("xml", [
    b'<?xml version="1.0" encoding="UTF-7"?><a/>',
    b"<?xml version='1.0' encoding = 'utf-7'?><a/>",
    b'<?xml version="1.0" encoding="ISO-2022-JP"?><a/>',
    b'<?xml version="1.0"' + b" " * 2_000 + b'encoding="UTF-7"?><a/>',
    b'<?xml version="1.0"' + b" " * 70_000 + b'encoding="UTF-7"?><a/>',
    '\ufeff<?xml version="1.0" encoding="UTF-7"?><a/>'.encode("utf-16-le"),
    '<?xml version="1.0"?><a/>'.encode("cp037"),
], ids=["utf7", "spaced", "stateful", "far", "very_far", "in_utf16", "ebcdic"])
def test_an_encoding_that_hides_tags_is_refused(library, xml):
    """Only encodings in which "<" is always that byte. MUTATIONS: drop the check of the name -
    red; accept a declaration that does not end in the bytes looked at - red (far); drop the
    EBCDIC check - red."""
    assert _refusal("docx", _with_xml("docx", xml)) == ("not a valid Word file", "invalid")
    assert library == []


@pytest.mark.parametrize("encoding", ["UTF-8", "utf-8", "UTF-16", "US-ASCII", "ISO-8859-1",
                                      "ISO-8859-15", "windows-1252", "Windows-1250", "GB2312",
                                      "gbk", "GB18030", "Big5", "Shift_JIS", "EUC-JP", "EUC-KR",
                                      "KOI8-R", "TIS-620"])
def test_ordinary_encodings_open(encoding):
    codec = "ascii" if encoding == "US-ASCII" else encoding
    xml = f'<?xml version="1.0" encoding="{encoding}" standalone="yes"?><a b="c"/>'.encode(codec)
    assert open_word(io.BytesIO(_with_xml("docx", xml))) is not None


@pytest.mark.parametrize("encoding", ["GB2312", "GBK", "GB18030", "Big5", "Shift_JIS", "EUC-JP",
                                      "EUC-KR", "KOI8-R", "TIS-620"])
def test_no_character_pair_hides_a_tag(encoding):
    """In every encoding allowed beyond the common ones: whatever two bytes libxml2 reads after
    one another, it never makes a "<", "=" or ">" that is not written as that byte. The
    comment is where all three may stand, so a hidden one shows instead of failing the parse.
    UTF-7, which hides them, is what the method must catch."""
    from lxml import etree

    def hidden(coding: str, pairs) -> bool:
        head = f'<?xml version="1.0" encoding="{coding}"?><a><!-- '.encode()
        try:
            text = etree.fromstring(head + b" ".join(pairs) + b" --></a>")[0].text
        except etree.XMLSyntaxError:
            if len(pairs) == 1:
                return False
            middle = len(pairs) // 2
            return hidden(coding, pairs[:middle]) or hidden(coding, pairs[middle:])
        written = b" ".join(pairs)
        return any(text.count(c) > written.count(c.encode()) for c in "<=>")

    assert hidden("UTF-7", [b"+ADw-"])
    # Rows of the table without its ends: those are errors in most, one by one.
    leads = range(0x81, 0xff, 3)
    assert not hidden(encoding, [bytes([lead, trail]) for lead in leads
                                 for trail in range(0x30, 0xff) if trail != 0x7f])
    assert office_package._COUNTABLE_ENCODING.fullmatch(encoding.encode())


# ---- parts -----------------------------------------------------------------------------------

def _many(kind: str, count: int) -> bytes:
    """A package of exactly ``count`` parts."""
    data = _package(kind)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        have = len(zf.namelist())
    return rewrite(data, add={f"e{k}": b"" for k in range(count - have)})


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_the_number_of_parts_is_capped(library, kind):
    """MUTATION: drop the comparison in `_open_zip` - red."""
    assert _refusal(kind, _many(kind, 10_001)) == ("too large to open here (over 10,000 parts)",
                                                   "too_large")
    assert library == []
    _open(kind, _many(kind, 10_000))
    assert library == [kind]


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_a_long_directory_is_refused_before_it_is_built(library, monkeypatch, kind):
    """zipfile builds an object of every entry before it answers. MUTATION: count after
    `ZipFile` - red."""
    built = []
    data = _package(kind) + b"PK\x01\x02" * 100_001

    def spy(*args, **kwargs):
        built.append(args)
        raise zipfile.BadZipFile("spied")

    monkeypatch.setattr(office_package.zipfile, "ZipFile", spy)
    assert _refusal(kind, data) == ("too large to open here (over 10,000 parts)", "too_large")
    assert built == [] and library == []


def test_the_links_between_the_parts_are_capped(library):
    """python-docx searches the parts it has seen for every relationship, so many of both take
    minutes. MUTATION: drop the check of `_MAX_LINK_STEPS` - red."""
    link = b'<Relationship Id="r%d" Type="t" Target="styles.xml"/>'
    many = b"".join(link % k for k in range(25_000))
    data = rewrite(_many("docx", 9_000), {
        RELS["docx"]: replace(b"</Relationships>", many + b"</Relationships>")})
    assert _refusal("docx", data) == (
        "too large to open here (too many links between its parts)", "too_large")
    assert library == []
    # As many links in a document of ordinary parts, and as many parts with a link to each.
    _open("docx", rewrite(_package("docx"), {
        RELS["docx"]: replace(b"</Relationships>", many + b"</Relationships>")}))
    each = b"".join(link % k for k in range(9_000))
    _open("docx", rewrite(_many("docx", 9_000), {
        RELS["docx"]: replace(b"</Relationships>", each + b"</Relationships>")}))
    assert library == ["docx", "docx"]


def _relationships(kind: str, entries: bytes) -> bytes:
    return rewrite(_package(kind), {
        RELS[kind]: replace(b"</Relationships>", entries + b"</Relationships>")})


@pytest.mark.parametrize("kind", ["docx", "pptx"])
@pytest.mark.parametrize("target", ['Target="none%d.png"',
                                    'Target="https://example.org/%d" TargetMode="External"'])
def test_the_links_themselves_are_capped(library, kind, target):
    """Whether or not their targets exist. MUTATION: drop the check of `_MAX_LINKS` - red."""
    link = b'<Relationship Id="x%d" Type="t" ' + target.encode() + b"/>"
    assert _refusal(kind, _relationships(kind, b"".join(
        link % (k, k) for k in range(100_001)))) == (
            "too large to open here (too many links between its parts)", "too_large")
    assert library == []


def test_a_document_of_many_hyperlinks_opens():
    """A reference work: 60,000 hyperlinks, closed the short way and the long one. MUTATION:
    count an end tag as a link - red."""
    link = (b'<Relationship Id="x%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            b'relationships/hyperlink" Target="https://example.org/reference/page-%d.html" '
            b'TargetMode="External"')
    for end in (b"/>", b"></Relationship>"):
        document = open_word(io.BytesIO(_relationships(
            "docx", b"".join(link % (k, k) + end for k in range(60_000)))))
        assert len(document.part.rels) > 60_000


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_the_text_of_the_links_is_capped(library, kind):
    """A few links with very long targets. MUTATION: drop the check of `_MAX_LINK_BYTES` -
    red."""
    link = b'<Relationship Id="x%d" Type="t" Target="' + b"a" * 9_000_000 + b'"/>'
    assert _refusal(kind, _relationships(kind, b"".join(link % k for k in range(4)))) == (
        "too large to open here (too many links between its parts)", "too_large")
    assert library == []


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_the_name_of_a_part_is_capped(library, kind):
    """MUTATION: drop the check of `_MAX_MEMBER_NAME` - red."""
    refused = (f"not a valid {LABELS[kind]} file", "invalid")
    assert _refusal(kind, rewrite(_package(kind), add={"a" * 252 + ".bin": b""})) == refused
    assert library == []
    _open(kind, rewrite(_package(kind), add={"a" * 251 + ".bin": b""}))
    assert library == [kind]


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_a_name_given_twice_is_refused(library, kind):
    """MUTATION: drop the check - red."""
    out = io.BytesIO(_package(kind))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(out, "a") as zf:
            zf.writestr("twice.bin", b"")
            zf.writestr("twice.bin", b"x")
    assert _refusal(kind, out.getvalue()) == (f"not a valid {LABELS[kind]} file", "invalid")
    assert library == []


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_long_directory_fields_are_refused_before_they_are_read(library, monkeypatch, kind):
    """MUTATION: drop the check of `_MAX_EXTRA_BYTES`, or run it after `ZipFile` - red."""
    out = io.BytesIO(_package(kind))
    with zipfile.ZipFile(out, "a") as zf:
        for k in range(17):
            entry = zipfile.ZipInfo(f"e{k}")
            entry.extra = b"\xff\xff\x00\x00" * 16_000
            zf.writestr(entry, b"")
    monkeypatch.setattr(office_package.zipfile, "ZipFile", lambda *a: pytest.fail("built"))
    assert _refusal(kind, out.getvalue()) == (f"not a valid {LABELS[kind]} file", "invalid")
    assert library == []


@pytest.mark.parametrize("kind", ["docx", "pptx", "xlsx"])
def test_what_only_looks_like_a_directory_entry_is_not_counted(library, kind):
    """In the archive comment or in a stored part. MUTATION: refuse by the first sum - red."""
    look = (b"PK\x01\x02" + bytes(26) + b"\xff\xff") * 17
    out = io.BytesIO(_package(kind))
    with zipfile.ZipFile(out, "a") as zf:
        zf.writestr("stored.bin", look)
        zf.comment = look
    _open(kind, out.getvalue())
    assert library == [kind]
    # Behind such a comment the real fields still count.
    with zipfile.ZipFile(out, "a") as zf:
        for k in range(17):
            entry = zipfile.ZipInfo(f"e{k}")
            entry.extra = b"\xff\xff\x00\x00" * 16_000
            zf.writestr(entry, b"")
    assert _refusal(kind, out.getvalue()) == (f"not a valid {LABELS[kind]} file", "invalid")


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_a_long_list_of_content_types_is_refused(library, kind):
    """MUTATION: drop the check of `_MAX_CONTENT_TYPES` - red."""
    entry = b"<Override PartName='/x' ContentType='" + b"a" * 1_000_000 + b"'/>"
    assert _refusal(kind, rewrite(_package(kind), {
        TYPES: replace(b"</Types>", entry * 9 + b"</Types>")})) == (
            f"not a valid {LABELS[kind]} file", "invalid")
    assert library == []


# ---- the file itself -------------------------------------------------------------------------

def _ole2(*streams: str) -> bytes:
    return (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504)
            + b"".join(name.encode("utf-16-le") + bytes(64) for name in streams))


@pytest.mark.parametrize("label, kind, old, suffix, reason", [
    ("Word", "Word file", "a Word 97-2003 file (.doc)", ".docx", "invalid"),
    ("PowerPoint", "PowerPoint file", "a PowerPoint 97-2003 file (.ppt)", ".pptx", "invalid"),
    ("Excel", "workbook", "an Excel 97-2003 file (.xls)", ".xlsx", "xls")])
def test_a_password_and_an_old_format_are_named(library, label, kind, old, suffix, reason):
    """And what helps. MUTATION: drop the call in `checked_office_bytes` - red."""
    stream = {"Word": "WordDocument", "PowerPoint": "PowerPoint Document",
              "Excel": "Workbook"}[label]
    for data, words in (
            (_ole2("EncryptionInfo", "EncryptedPackage"),
             (f"a password-protected {kind}, which cannot be opened here; save a copy without a "
              "password", "encrypted")),
            (_ole2(stream), (f"{old}, which cannot be opened here; save it as {suffix}",
                             reason))):
        with pytest.raises(OfficeFileUnreadable) as refused:
            checked_office_bytes(io.BytesIO(data), label)
        assert (str(refused.value), refused.value.reason) == words
    assert library == []


def test_a_container_of_another_kind_is_not_called_an_old_document(library):
    """A mail or an installer renamed to .docx. MUTATION: call every container one - red."""
    for label in ("Word", "PowerPoint", "OpenDocument"):
        with pytest.raises(OfficeFileUnreadable, match=f"^not a valid {label} file$"):
            checked_office_bytes(io.BytesIO(_ole2("__substg1.0")), label)


@pytest.mark.skipif(not path_jail._DIR_FD, reason="no folder handles here")
def test_a_folder_spelled_another_way_opens(tmp_path, monkeypatch):
    """A file system that ignores letter case or the Unicode form opens a folder under a name
    the kernel does not give; only that difference is taken over. MUTATIONS: compare with the
    path as it was asked for - red; take over whatever the kernel names - red."""
    folder = tmp_path / unicodedata.normalize("NFC", "Bu\u0308ro")
    folder.mkdir()
    path = folder / "a.docx"
    path.write_bytes(_package("docx"))
    real = os.path.realpath(folder)
    for named in (real.upper(), unicodedata.normalize("NFD", real)):
        monkeypatch.setattr(path_jail, "_fd_path", lambda fd, fallback, named=named: named)
        assert open_word(path) is not None
    monkeypatch.setattr(path_jail, "_fd_path", lambda fd, fallback: real + "-other")
    with pytest.raises(OfficeFileUnreadable, match="not a regular file"):
        open_word(path)


@pytest.mark.skipif(not path_jail._DIR_FD, reason="no folder handles here")
def test_a_neighbour_that_differs_in_letter_case_is_another_folder(tmp_path, monkeypatch):
    """A link put in the place of the folder after its path was resolved leads to a folder whose
    name differs only in letter case. MUTATION: compare the spelling alone - red."""
    neighbour = tmp_path / "docs"
    neighbour.mkdir()
    (neighbour / "a.docx").write_bytes(_package("docx"))
    folder = tmp_path / "Docs"
    if folder.exists():
        pytest.skip("this file system ignores letter case")
    folder.symlink_to(neighbour, target_is_directory=True)
    resolve = os.path.realpath
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "realpath", lambda path, **kw: (
            resolve(tmp_path) + "/Docs" if os.fspath(path).rstrip("/").endswith("Docs")
            else resolve(path, **kw)))
        named = office_package._folder_on_disk(str(folder))
    assert named == resolve(tmp_path) + "/Docs"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no pipes in the file system here")
@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_a_pipe_is_refused_at_once(tmp_path, kind):
    """MUTATION: open the path with `open()` again in `_package_bytes` - red (it waits for a
    writer that never comes)."""
    pipe = tmp_path / f"x.{kind}"
    os.mkfifo(pipe)
    answer = []

    def read():
        try:
            OPENERS[kind](pipe)
        except Exception as e:
            answer.append(e)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(10)
    if reader.is_alive():
        os.close(os.open(pipe, os.O_WRONLY))   # lets the reader go
        reader.join(10)
        pytest.fail("the open waited on a pipe")
    (error,) = answer
    assert isinstance(error, OfficeFileUnreadable) and error.reason == "invalid"
    assert "not a regular file" in str(error) and str(tmp_path) not in str(error)


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_a_link_to_a_document_opens(tmp_path, kind):
    """MUTATION: do not resolve the path in `_package_bytes` - red."""
    real = tmp_path / f"real.{kind}"
    real.write_bytes(_package(kind))
    link = tmp_path / f"link.{kind}"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("links cannot be created here")
    assert OPENERS[kind](link) is not None


# ---- what still opens ------------------------------------------------------------------------

def test_a_long_formatted_document_opens():
    """10,000 paragraphs of nine formatted runs. MUTATION: a markup cap of 1,000,000 - red."""
    document = docx.Document()
    paragraph = document.add_paragraph()
    for k in range(9):
        run = paragraph.add_run(f"formatted text {k} ")
        run.bold, run.italic, run.font.size = True, k % 2 == 0, docx.shared.Pt(9 + k)
        run.font.name = "Arial"
    data = saved(document)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        body = zf.read(MAIN["docx"])
    start, end = body.index(b"<w:p>"), body.index(b"</w:p>") + len(b"</w:p>")
    data = rewrite(data, {MAIN["docx"]: lambda xml: (
        xml[:start] + xml[start:end] * 10_000 + xml[end:])})
    assert len(open_word(io.BytesIO(data)).paragraphs) == 10_000


def test_a_long_deck_opens():
    deck = pptx.Presentation()
    for k in range(200):
        slide = deck.slides.add_slide(deck.slide_layouts[5])
        slide.shapes.title.text = f"Slide {k}"
        table = slide.shapes.add_table(4, 4, 0, 0, 4_000_000, 1_000_000).table
        table.cell(0, 0).text = f"cell {k}"
        slide.notes_slide.notes_text_frame.text = "a note"
    assert len(open_powerpoint(io.BytesIO(saved(deck))).slides) == 200


def _bitmap(side: int) -> bytes:
    pixels = b"\xff" * (side * side * 3)
    return (b"BM" + struct.pack("<LHHL", 54 + len(pixels), 0, 0, 54)
            + struct.pack("<LllHHLLllLL", 40, side, side, 1, 24, 0, len(pixels), 2835, 2835, 0, 0)
            + pixels)


def test_a_white_bitmap_opens():
    """It packs far better than 200:1. MUTATION: hold Word to the workbook's ratio - red."""
    document = docx.Document()
    document.add_picture(io.BytesIO(_bitmap(1_200)))
    data = rewrite(saved(document))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        picture = next(i for i in zf.infolist() if i.filename.endswith(".bmp"))
    assert picture.file_size > 200 * picture.compress_size and picture.file_size > 1 << 20
    assert len(open_word(io.BytesIO(data)).inline_shapes) == 1


def test_a_utf16_custom_part_opens():
    xml = '<?xml version="1.0" encoding="UTF-16"?><b:Sources xmlns:b="urn:b"/>'.encode("utf-16")
    data = rewrite(_package("docx"), _linked("docx", "../customXml/item9.xml"),
                   add={"customXml/item9.xml": xml})
    assert open_word(io.BytesIO(data)) is not None


def _damaged(data: bytes, name: str) -> bytes:
    out = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo(name)
    start = info.header_offset + 30 + len(name)
    for k in range(start, start + info.compress_size):
        out[k] ^= 0xFF
    return bytes(out)


def test_a_damaged_part_matters_only_where_it_is_used():
    """python-docx never reads a part nothing names, so its damage changes nothing; the main
    part's does. MUTATION: refuse a member that cannot be read - red."""
    data = rewrite(_package("docx"), add={"left/over.xml": b"<a>" + b"text " * 500 + b"</a>"})
    assert open_word(io.BytesIO(_damaged(data, "left/over.xml"))) is not None
    assert _refusal("docx", _damaged(data, MAIN["docx"])) == ("not a valid Word file", "invalid")


_SVG = (b'<?xml version="1.0" encoding="utf-8"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
        b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
        b'<svg xmlns="http://www.w3.org/2000/svg"/>')
_PAGE = b"<!DOCTYPE html><html><body><p>embedded</p></body></html>"
_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
_CHUNK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/aFChunk"


@pytest.mark.parametrize("kind", ["docx", "pptx"])
@pytest.mark.parametrize("name, content_type, reltype, part", [
    ("media/image9.svg", "image/svg+xml", _IMAGE, _SVG),
    ("chunk1.htm", "text/html", _CHUNK, _PAGE),
], ids=["svg", "web_page"])
def test_a_part_the_library_keeps_as_bytes_may_have_a_document_type(kind, name, content_type,
                                                                     reltype, part):
    """An SVG picture or an embedded web page is no XML part of the document. MUTATION: hold
    every part to the XML rules - red."""
    folder = MAIN[kind].split("/")[0]
    extension = name.rsplit(".", 1)[1]
    data = rewrite(_package(kind), {**_typed(extension, content_type),
                                    **_linked(kind, name, reltype)},
                   add={f"{folder}/{name}": part})
    assert OPENERS[kind](io.BytesIO(data)) is not None


@pytest.mark.parametrize("types, name", [
    # no type at all, a type the library parses, by extension or for this one part
    (b"", "word/x.svg"),
    (b'<Default Extension="svg" ContentType="application/xml"/>', "word/x.svg"),
    (b'<Default Extension="svg" ContentType="image/svg+xml"/>'
     b'<Default Extension="SVG" ContentType="application/xml"/>', "word/x.svg"),
    (b'<Default Extension="svg" ContentType="image/svg+xml"/>'
     b'<Override PartName="/WORD/x.svg" ContentType="application/vnd.openxmlformats-'
     b'officedocument.wordprocessingml.styles+xml"/>', "word/x.svg"),
    # parsed by its name, whatever type it is given
    (b'<Default Extension="rels" ContentType="text/html"/>'
     b'<Override PartName="/word/_rels/x.xml.rels" ContentType="text/html"/>',
     "word/_rels/x.xml.rels"),
    # a type list whose names could be read in two ways
    (b'<Default Extension="svg" ContentType="image/svg+xml"/><!--\xc3\xa4-->', "word/x.svg"),
], ids=["none", "xml", "two_defaults", "override", "relationships", "not_ascii"])
def test_a_part_the_library_may_parse_is_held_to_the_rules(library, types, name):
    """MUTATIONS: go by the extension alone, by the first entry, or by the type of a
    relationships part - red."""
    def edit(xml):
        # Without the template's own entry for the relationships, when the case brings one.
        if b'Extension="rels"' in types:
            xml = xml.replace(b'<Default Extension="rels" ContentType="application/vnd.'
                              b'openxmlformats-package.relationships+xml"/>', b"")
        return xml.replace(b"</Types>", types + b"</Types>")

    data = rewrite(_package("docx"), {TYPES: edit}, add={name: _SVG})
    assert _refusal("docx", data) == ("not a valid Word file", "invalid")
    assert library == []


def test_a_damaged_type_list_frees_no_part(library):
    """Its checksum is wrong. MUTATION: do not compare it - red."""
    data = rewrite(_package("docx"), {TYPES: lambda xml: xml.replace(
        b"</Types>", b'<Default Extension="svg" ContentType="image/svg+xml"/></Types>')},
        add={"word/x.svg": _SVG})
    _open("docx", data)
    assert library == ["docx"]
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo(TYPES)
    assert _refusal("docx", _declared(data, TYPES, info.file_size, info.CRC ^ 1)) == (
        "not a valid Word file", "invalid")
    assert library == ["docx"]


def test_neither_library_parses_what_is_taken_for_bytes():
    from docx.opc.part import PartFactory as WordParts
    from pptx.opc.package import PartFactory as DeckParts
    for registry in (WordParts.part_type_for, DeckParts.part_type_for):
        assert registry and not office_package._KEPT_AS_BYTES & set(registry)


def test_what_the_library_raises_is_the_openers_word(monkeypatch):
    """Damaged XML raises lxml's own error, which is neither of the libraries'. Out of memory
    and a missing module stay what they are. MUTATION: name the error classes again - red."""
    data = rewrite(_package("docx"), {MAIN["docx"]: lambda xml: xml[:-20]})
    assert _refusal("docx", data) == ("not a valid Word file", "invalid")
    for error in (MemoryError, ImportError):
        def fail(package, error=error):
            raise error("x")
        monkeypatch.setattr(docx, "Document", fail)
        with pytest.raises(error):
            open_word(io.BytesIO(_package("docx")))


# ---- the surfaces ----------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_every_surface_shows_the_refusal(tmp_path, monkeypatch, large, kind):
    """The file reader, the librarian, both upload lanes and the editor's routes answer in the
    opener's words and name no folder. MUTATION: open without the checks - red."""
    from fastapi.testclient import TestClient

    from server_app import shared_app
    from vaf.core.platform import Platform
    from vaf.harness import web_server
    from vaf.tools import filesystem
    from vaf.tools.librarian import LibrarianTool

    folder = tmp_path / "home-ab12cd34" / "Documents"
    folder.mkdir(parents=True)
    target = folder / f"big.{kind}"
    target.write_bytes(large[kind, True])

    def shown(text):
        assert TOO_BIG in text and str(folder) not in text, text[:300]
        assert tempfile.gettempdir() not in text, text[:300]

    with monkeypatch.context() as patch:
        patch.setattr(filesystem, "is_safe_path", lambda path, read_only=True: (True, str(target)))
        shown(filesystem.ReadFileTool()._read(path=str(target)))
    shown(LibrarianTool()._read_file(target, True))

    monkeypatch.setattr(web_server, "_office_to_pdf_via_gotenberg", lambda *a, **k: None)
    monkeypatch.setattr(web_server, "_docx_to_pdf_via_libreoffice", lambda *a, **k: None)
    upload = [{"name": target.name, "data": base64.b64encode(target.read_bytes()).decode(),
               "mimeType": "application/octet-stream"}]
    (entry,) = asyncio.run(web_server.process_files_to_sidebar_list(upload, user_scope_id=None))
    shown(entry["content"])
    shown(entry["htmlContent"])
    shown(asyncio.run(web_server.process_uploaded_files(upload, user_scope_id=None)))

    monkeypatch.setattr(Platform, "served_file_roots", staticmethod(lambda: [folder.resolve()]))
    monkeypatch.setattr("vaf.api.user_routes.caller_is_admin", lambda request: True)
    client = TestClient(shared_app(), raise_server_exceptions=False, client=("127.0.0.1", 50000))
    routes = ["/api/file/as-html"] + (["/api/file/docx-model"] if kind == "docx" else [])
    for route in routes:
        answer = client.get(route, params={"path": str(target)})
        assert answer.status_code == 500, (route, answer.status_code)
        shown(answer.json()["detail"])


def test_the_loss_report_reads_what_was_checked(tmp_path, monkeypatch, large):
    """The report opens a .docx once more for its comments and tracked changes: the bytes that
    were checked, so a file put in its place meanwhile is not read. Run in this process, where
    the opens can be seen. MUTATION: hand `ZipFile` the path again - red."""
    from vaf.core import office_convert, workbook_pool
    from vaf.harness.web_server import _office_loss_report

    target = tmp_path / "report.docx"
    changed = rewrite(_package("docx"), {MAIN["docx"]: replace(
        b"<w:body>", b'<w:body><w:p><w:ins w:id="1" w:author="Alice"><w:r><w:t>new</w:t></w:r>'
                     b"</w:ins></w:p>")}, add={"word/comments.xml": b"<c/>"})
    target.write_bytes(changed)
    assert {"comments", "tracked_changes"} <= set(_office_loss_report(target))

    real, opened = office_convert._open_word, []
    package = zipfile.ZipFile

    def swapped(source):
        doc = real(source)
        target.write_bytes(large["docx", False])
        return doc

    monkeypatch.setattr(workbook_pool, "isolated", lambda: False)
    monkeypatch.setattr(office_convert, "_open_word", swapped)
    monkeypatch.setattr(zipfile, "ZipFile",
                        lambda file, *a, **k: opened.append(type(file)) or package(file, *a, **k))
    assert {"comments", "tracked_changes"} <= set(_office_loss_report(target))
    assert opened and set(opened) == {io.BytesIO}
    monkeypatch.setattr(office_convert, "_open_word", real)
    assert _office_loss_report(target) == ["unreadable"]


# ---- fuzz ------------------------------------------------------------------------------------

_FUZZ_UNPACKED = 200_000
_FUZZ_MARKUP = 2_000
_FUZZ_LINKS = 400


def _fuzz_xml(rng) -> bytes:
    kinds = ["<b/>", '<b c="1"/>', "<b c='1' d='2' e='3'/>", "<b c='1' d='2'>t</b>", "text = ",
             "<b/>t", "<b></b>\u4e2d\u0e01", "<!-- x -->", "<![CDATA[<z y='1'>]]>",
             "<\u2f2f/>"]
    if rng.random() < 0.5:
        kinds = [rng.choice(kinds)]               # one kind only: every rule at its edge
    body = "<a>" + "".join(rng.choice(kinds)
                           for _ in range(rng.choice([3, 50, 350, 450, 900, 1_900]))) + "</a>"
    doctype = rng.choice([""] * 6 + ["<!DOCTYPE a [<!ATTLIST b e CDATA 'f' g CDATA 'h'>]>",
                                     "<!DOCTYPE a>"])
    declared, codec = rng.choice([
        (None, "utf-8"), ("UTF-8", "utf-8"), ("UTF-16", "utf-16"), ("UTF-16", "utf-16-be"),
        ("ISO-8859-1", "latin-1"), ("windows-1252", "cp1252"), ("UTF-7", "utf-7"),
        ("UTF-32", "utf-32"), ("Shift_JIS", "shift_jis"), ("GB18030", "gb18030"),
        ("TIS-620", "tis-620"), ("ISO-2022-JP", "iso-2022-jp"), (None, "utf-16"),
        ("UTF-7", "utf-8")])
    gap = " " * rng.choice([1, 1, 1, 1_100, 66_000])
    head = f'<?xml version="1.0"{gap}encoding="{declared}"?>' if declared else ""
    if declared == "UTF-7" and codec == "utf-7":
        coded = (doctype + body).replace("<", "+ADw-").replace("=", "+AD0-")
        return (head + coded).encode("ascii", "replace")
    lead = rng.choice(["", "", "\n", " " * 65_535, " " * 65_530])
    return (("" if head else lead) + head + doctype + body).encode(codec, "replace")


def _fuzz_draw(rng) -> bytes:
    out = io.BytesIO()
    names = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")           # a name given twice
        with zipfile.ZipFile(out, "w") as zf:
            types = rng.choice([b"image/svg+xml", b"application/xml", b"text/html"])
            zf.writestr(TYPES, b'<Types><Default Extension="svg" ContentType="' + types
                        + b'"/></Types>')
            for k in range(rng.randint(1, 4)):
                name = rng.choice([names[0][0] if names and rng.random() < 0.2 else
                                   f"q{k}.xml", f"p{k}.xml", f"p{k}.bin", f"p{k}.svg",
                                   f"_rels/p{k}.rels"])
                part = _fuzz_xml(rng) if rng.random() < 0.8 else bytes(
                    rng.choice([10, 70_000, 150_000, 250_000]))
                method = rng.choice([zipfile.ZIP_DEFLATED] * 6 + [zipfile.ZIP_STORED] * 3
                                    + [zipfile.ZIP_BZIP2])
                zf.writestr(name, part, method)
                names.append((name, part))
    data = out.getvalue()
    if rng.random() < 0.3:
        name, part = rng.choice(names)
        size = rng.choice([0, len(part) // 2, max(0, len(part) - 1), len(part) + 1, 1_000])
        data = _declared(data, name, size, zlib.crc32(part[:size]))
    if rng.random() < 0.1:
        spot = rng.randrange(len(data))
        data = data[:spot] + bytes([rng.randrange(256)]) + data[spot + 1:]
    if rng.random() < 0.05:
        data = data[:rng.randrange(len(data))]
    return data


def _fuzz_check(data: bytes) -> str:
    """What an accepted package really holds, measured without the checks' code: each member
    inflated by zlib from the raw bytes, and parsed by lxml as the libraries do."""
    from lxml import etree
    try:
        checked_office_bytes(io.BytesIO(data), "Word", max_unpacked_bytes=_FUZZ_UNPACKED,
                             max_markup=_FUZZ_MARKUP)
    except OfficeFileUnreadable as e:
        return e.reason
    unpacked = markup = links = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        kept = {i.filename for i in zf.infolist() if i.filename.endswith(".svg")}
        try:
            if b"application/xml" in zf.read(TYPES):
                kept = set()
        except Exception:
            kept = set()
        for info in zf.infolist():
            try:
                names = struct.unpack_from("<HH", data, info.header_offset + 26)
                start = info.header_offset + 30 + sum(names)
                raw = data[start:start + info.compress_size]
                if info.compress_type == zipfile.ZIP_DEFLATED:
                    raw = zlib.decompressobj(-15).decompress(raw, _FUZZ_UNPACKED * 2)
                zf.read(info)                      # damaged for the library as well
            except Exception:
                continue
            unpacked += len(raw)
            if info.filename in kept:
                continue
            try:
                tree = etree.fromstring(raw, etree.XMLParser(resolve_entities=False))
            except (etree.XMLSyntaxError, ValueError):
                continue
            markup += sum(1 + bool(e.tail) for e in tree.iter())
            markup += sum(2 * len(e.attrib) + bool(e.text) for e in tree.iter("*"))
            if info.filename.endswith(".rels"):
                links += sum(1 for _ in tree.iter("*"))
        names = zf.namelist()
    assert unpacked <= _FUZZ_UNPACKED, unpacked
    assert markup <= _FUZZ_MARKUP, markup
    assert links <= office_package._MAX_LINKS, links
    assert len(set(names)) == len(names)
    return "accepted"


def fuzz(seed: int, draws: int) -> dict:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(office_package, "_MAX_LINKS", _FUZZ_LINKS)
        return _fuzz(seed, draws)


def _fuzz(seed: int, draws: int) -> dict:
    rng = random.Random(seed)
    seen: dict = {}
    for draw in range(draws):
        data = _fuzz_draw(rng)
        try:
            outcome = _fuzz_check(data)
        except Exception as e:
            raise AssertionError(f"seed {seed}, draw {draw}: {e!r}") from e
        seen[outcome] = seen.get(outcome, 0) + 1
    return seen


def test_fuzz_an_accepted_package_is_within_its_limits():
    """Seeded packages with wrong sizes, encodings, document types, names given twice and
    damage: an accepted one is within both limits, measured independently, and nothing but
    `OfficeFileUnreadable` is ever raised."""
    seen = fuzz(457, 2_000)
    assert min(seen.get(k, 0) for k in ("accepted", "invalid", "too_large")) > 150, seen


if __name__ == "__main__":
    print(fuzz(int(sys.argv[1]), int(sys.argv[2])))
