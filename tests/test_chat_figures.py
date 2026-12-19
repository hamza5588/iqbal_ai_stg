"""Chat questions about a figure in the PDF: find it, read it once, show it (app/utils/chat_figures.py)."""
import json

import pytest

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf

from app.utils import chat_figures as cf

THREAD = "user_7_conv_1_123_abc"


def _triangle_pdf(path):
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 72), "Chapter 3: Triangles", fontsize=18)
    p.insert_text((72, 110), "The sum of the interior angles of any triangle is 180 degrees.", fontsize=11)
    a, b, c = pymupdf.Point(150, 420), pymupdf.Point(420, 420), pymupdf.Point(250, 230)
    sh = p.new_shape()
    sh.draw_polyline([a, b, c, a])
    sh.finish(color=(0, 0, 0), width=1.5)
    sh.commit()
    for pt, txt in [(a + (-14, 14), "A"), (b + (6, 14), "B"), (c + (-4, -8), "C"), (a + (34, -8), "55")]:
        p.insert_text(pt, txt, fontsize=12)
    p.insert_text((200, 455), "Figure 3.1  Triangle ABC", fontsize=10)
    d.new_page().insert_text((72, 72), "3.2 Quadrilaterals add up to 360 degrees.", fontsize=11)
    d.save(str(path))


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "_uploads_dir", lambda: tmp_path)
    _triangle_pdf(tmp_path / f"{THREAD}_triangles.pdf")
    cf._pending.clear()
    return tmp_path


@pytest.mark.parametrize("text,expected", [
    ("What is the interior angle in the figure?", True),
    ("Fig. AC.16 kya dikhata hai", True),
    ("is tasveer mein angle kitna hai", True),
    ("Identify the four voltage curves in the opening graph.", True),
    ("In the given triangle ABC find angle C", True),
    ("Find the area of the triangle with sides 3, 4, 5.", False),
    ("Draw the graph of y = x^2", False),
    ("find the vertex of the graph of y=x^2", False),
    ("What is the unit of inductance?", False),
])
def test_figure_question(text, expected):
    assert cf.is_figure_question(text) is expected


def test_figure_label():
    assert cf.figure_label("see Fig. AC.16 above") == "AC.16"
    assert cf.figure_label("Figure 2.3 shows") == "2.3"
    assert cf.figure_label("the figure") is None


def test_reads_once_and_shows_the_figure(uploads, monkeypatch):
    calls = []

    def fake_read(pngs, question, image_list, page_text):
        calls.append((len(pngs), image_list))
        assert "interior angles" in page_text
        return "FIGURE: 1\nTriangle ABC with angle A = 55 degrees ... angle C = 60 degrees."

    monkeypatch.setattr(cf, "_vision_read", fake_read)
    q = "What is the interior angle C in Figure 3.1?"
    first = cf.reading_for_turn(THREAD, q, [])
    again = cf.reading_for_turn(THREAD, q, [2])  # a later tool round of the same turn
    assert again.page == first.page and calls == [(1, "Image 1: page 1")]  # new hints, same figure: no new call
    assert first.text.startswith("Triangle ABC")
    assert first.page == 1 and first.label == "3.1"
    assert (uploads / f"{THREAD}_{first.names[0]}").read_bytes()[:4] == b"\x89PNG"
    assert "vision model" in cf.evidence_block(first)

    assert cf.take_figure_blocks(THREAD, "another question") == ""  # not this turn's figure
    cf.reading_for_turn(THREAD, q, [])
    blocks = cf.take_figure_blocks(THREAD, q)
    spec = json.loads(blocks.split("\n")[1])
    assert spec["src"] == f"/api/rag/figure/{THREAD}/{first.names[0]}" and spec["page"] == 1

    cf._pending.clear()
    cf.reading_for_turn(THREAD, q, [])  # new turn, same question: from the disk cache
    assert len(calls) == 1


def test_no_figure_question_no_call(uploads, monkeypatch):
    monkeypatch.setattr(cf, "_vision_read", lambda *a: pytest.fail("vision called"))
    assert cf.reading_for_turn(THREAD, "What is a quadrilateral?", []) is None


def test_figure_file_only_serves_cut_figures(uploads):
    (uploads / f"{THREAD}_fig_0123456789_p1_0.png").write_bytes(b"\x89PNG")
    assert cf.figure_file(THREAD, "fig_0123456789_p1_0.png")
    assert cf.figure_file(THREAD, "triangles.pdf") is None
    assert cf.figure_file("../x", "fig_0123456789_p1_0.png") is None


def test_model_written_figure_blocks_are_removed():
    text = '```figure\n{"src": "/api/rag/figure/a/fig_0123456789_p1_0.png"}\n```\n\nAnswer'
    assert cf.strip_figure_blocks(text) == "Answer"


def test_evidence_pages_maps_logical_pages(monkeypatch):
    from app.utils import rag_service

    monkeypatch.setattr(rag_service, "_load_logical_page_map_from_disk", lambda t: {17: 19})
    assert rag_service._evidence_pages("t", "[p. 17] text ... Page 4 more [p. 17]") == [19, 17, 4]


def test_label_from_evidence_follows_the_question():
    evidence = (
        "[p. 15] The phasor diagram is in Figure AC.15. "
        "[p. 17] The source voltage and the four voltage curves of the resistor, inductor and capacitor "
        "are shown in Figure AC.16 in black, red, blue and green."
    )
    assert cf.label_from_evidence("Identify the four voltage curves in the opening graph.", evidence) == "AC.16"
    assert cf.label_from_evidence("What is a phasor?", "Unrelated text, see Figure 2.1.") is None


def test_a_figure_that_does_not_match_is_not_shown(uploads, monkeypatch):
    calls = []
    monkeypatch.setattr(cf, "_vision_read", lambda *a: calls.append(1) or "FIGURE: none")
    assert cf.reading_for_turn(THREAD, "What do the interior angles in the figure show?", []) is None
    assert cf.take_figure_blocks(THREAD, "What do the interior angles in the figure show?") == ""
    assert len(calls) == 1  # one page with a figure; the "no" is cached
    cf.reading_for_turn(THREAD, "What do the interior angles in the figure show?", [])
    assert len(calls) == 1


def test_the_model_picks_among_candidate_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(cf, "_uploads_dir", lambda: tmp_path)
    d = pymupdf.open()
    for n in range(2):
        p = d.new_page()
        p.insert_text((72, 72), f"Voltage curves page {n}", fontsize=12)
        sh = p.new_shape()
        sh.draw_polyline([pymupdf.Point(100, 300), pymupdf.Point(300, 300 - 80 * (n + 1)), pymupdf.Point(400, 300)])
        sh.finish(color=(0, 0, 0), width=1.5)
        sh.commit()
    d.save(str(tmp_path / f"{THREAD}_waves.pdf"))
    cf._pending.clear()
    seen = []
    monkeypatch.setattr(cf, "_vision_read", lambda pngs, q, lst, txt: seen.append(lst) or "FIGURE: 2\nFour curves.")
    reading = cf.reading_for_turn(THREAD, "Identify the voltage curves in the figure.", [1, 2])
    assert seen == ["Image 1: page 1\nImage 2: page 2"]
    assert reading.page == 2 and reading.names[0].endswith("_p2_0.png")
