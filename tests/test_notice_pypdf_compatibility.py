from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from billcollector.notice import revision_digest

EXPECTED = {
    "simple-a.pdf": "ca536cfa94715b36c82f432fc0995f33770662933d93af85605d1560f1f6ec1f",
    "simple-b.pdf": "ca536cfa94715b36c82f432fc0995f33770662933d93af85605d1560f1f6ec1f",
    "corrected.pdf": "9b28ecfd76064e3aa942022701a5ca90b6391b4d62d17ef5ee36fe3aafa05e12",
    "attachment-a.pdf": "1ef7113fefefc254e9b781eef3af4b120078e80cf25308f9360147b3d699104a",
    "attachment-b.pdf": "f590247dd0ddc84e6493bf19660a4e49aa54f21760673911ccd15a8f5e83c6b2",
    "alias-a.pdf": "9e2d5744d14c9b2853ff7e3594306ef177a28a3c9cdfdc213d16bb5a7c268291",
    "alias-b.pdf": "9e2d5744d14c9b2853ff7e3594306ef177a28a3c9cdfdc213d16bb5a7c268291",
    "dest-target.pdf": "1a23e2e725499e2d60f6f7576f87d5eaa69c1c75ab686a716175c3a886c8d3ce",
    "outline.pdf": "6c1e9a194e06bcbcc161afbc0d62c07964317d6b0af1b5a40604b13a5ee477ae",
}


def _base(path, content=b"0 0 10 10 re S", generation="one"):
    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/CreationDate": generation, "/ModDate": generation})
    writer.write(path)


def _attachment(path, payload):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_attachment("document.bin", payload)
    writer.write(path)


def _destination(path, alias, page_number):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_blank_page(width=100, height=100)
    writer.add_named_destination(alias, page_number)
    writer.write(path)


def _outline(path):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_outline_item(title="Section", page_number=0)
    writer.add_metadata({"/Title": "Synthetic outline"})
    writer.write(path)


def _corpus(directory):
    directory.mkdir()
    _base(directory / "simple-a.pdf")
    _base(directory / "simple-b.pdf", generation="two")
    _base(directory / "corrected.pdf", content=b"0 0 20 10 re S")
    _attachment(directory / "attachment-a.pdf", b"one")
    _attachment(directory / "attachment-b.pdf", b"two")
    _destination(directory / "alias-a.pdf", "gen_abc123", 0)
    _destination(directory / "alias-b.pdf", "gen_def456", 0)
    _destination(directory / "dest-target.pdf", "gen_ghi789", 1)
    _outline(directory / "outline.pdf")


def test_revision_digests_match_cross_version_acceptance(tmp_path):
    corpus = tmp_path / "corpus"
    _corpus(corpus)
    actual = {
        path.name: revision_digest(path)
        for path in sorted(corpus.glob("*.pdf"))
    }
    assert actual == EXPECTED
    assert actual["simple-a.pdf"] == actual["simple-b.pdf"]
    assert actual["alias-a.pdf"] == actual["alias-b.pdf"]
    assert actual["alias-b.pdf"] != actual["dest-target.pdf"]
    assert actual["simple-a.pdf"] != actual["corrected.pdf"]
    assert actual["attachment-a.pdf"] != actual["attachment-b.pdf"]
