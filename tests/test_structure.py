from __future__ import annotations

from ir1s.models import CleanPage, Row
from ir1s.structure import build

BODY = 9.7
LEFT, RIGHT = 54.0, 340.0
FULL = "x" * 60


def page(number: int, rows: list[Row], head: str | None = None) -> CleanPage:
    return CleanPage(page=number, width=396, height=612, head=head, rows=rows)


class Typesetter:
    """上から 12pt ずつ行を置いていく。"""

    def __init__(self) -> None:
        self.y = 540.0
        self.rows: list[Row] = []

    def line(
        self, text: str, indent: float = 0, short: bool = False, size: float = BODY, gap: float = 12
    ) -> None:
        self.y -= gap
        x1 = LEFT + indent + 90 if short else RIGHT
        self.rows.append(Row(x0=LEFT + indent, x1=x1, y1=self.y, size=size, text=text))


def texts(pages: list[CleanPage], slug: str = "front") -> list[tuple[str, str]]:
    section = next(s for s in build(pages, BODY) if s.slug == slug)
    return [(seg.kind, seg.text) for seg in section.segs]


def test_first_line_indent_starts_a_paragraph() -> None:
    t = Typesetter()
    t.line("First paragraph begins " + FULL, indent=10)
    t.line("and ends here.", short=True)
    t.line("Second paragraph begins " + FULL, indent=10)
    t.line("and goes on " + FULL)
    t.line("to its end.", short=True)
    got = texts([page(1, t.rows)])
    assert [k for k, _ in got] == ["para", "para"]
    assert got[1][1].startswith("Second paragraph") and got[1][1].endswith("to its end.")


def test_hanging_indent_list_item_stays_together() -> None:
    t = Typesetter()
    t.line("2 Patient cataloguing. No room for surprises, digressions,")
    t.line("errors, afterthoughts. Any appeal " + FULL, indent=10)
    t.line("discredits an archivist.", indent=10, short=True)
    t.line("3 Hence absence of all commentary, even the briefest, most")
    t.line("provisional.", indent=10, short=True)
    got = texts([page(1, t.rows)])
    assert len(got) == 2 and got[0][1].endswith("discredits an archivist.")


def test_block_quote_and_verse_and_break() -> None:
    t = Typesetter()
    t.line("Body text that introduces a quotation " + FULL)
    t.line("as follows:", short=True)
    t.line("Quoted line one " + FULL, indent=10, gap=18)
    t.line("quoted line two " + FULL, indent=10)
    t.line("and the end [N III 575].", indent=10, short=True)
    t.line("*", indent=140, short=True, size=4.9, gap=18)
    t.line("The lamps are counted", short=True, gap=18)
    t.line("but no one counts the night", short=True)
    got = texts([page(1, t.rows)])
    assert [k for k, _ in got] == ["para", "quote", "break", "verse"]
    assert got[3][1] == "The lamps are counted\nbut no one counts the night"


def test_paragraph_continues_across_pages() -> None:
    a, b = Typesetter(), Typesetter()
    a.line("A paragraph that starts on one page " + FULL, indent=10)
    a.line("and runs to the very bottom of the page with no stop")
    b.line("before it carries on overleaf " + FULL)
    b.line("and stops.", short=True)
    b.line("A new one.", indent=10, short=True)
    got = texts([page(1, a.rows), page(2, b.rows)])
    assert len(got) == 2 and "no stop before it carries on" in got[0][1]


def test_chapters_sections_and_title_cleanup() -> None:
    p1, p2, p3, p4 = Typesetter(), Typesetter(), Typesetter(), Typesetter()
    p1.line("Preface", size=14.0)
    p1.line("Preface text " + FULL, gap=140)
    p2.line("C hapter 1 0", size=11.2)
    p2.line("I ncompl e t e cla s s i ficati o n 1", size=14.0, gap=28)
    p2.line("Opening words " + FULL, gap=140)
    p3.line("More words " + FULL, indent=10)
    p3.line("A subheading", size=11.2, gap=24)
    p3.line("Under the subheading.", short=True, gap=24)
    p4.line("B i b l i og raphy", size=14.0)
    p4.line("Author, A. (1990) The Order of Classification.", gap=140)
    sections = build(
        [
            page(1, p1.rows),
            page(2, p2.rows),
            page(3, p3.rows, head="I ncomplete classification"),
            page(4, p3.rows, head="The book title"),
            page(5, p3.rows, head="Incomplete classification"),
            page(6, p3.rows, head="The book title"),
            page(7, p4.rows),
            page(8, p4.rows[1:], head="The book title"),
        ],
        BODY,
    )
    by_slug = {s.slug: s for s in sections}
    assert list(by_slug) == ["preface", "ch10", "bibliography"]
    assert by_slug["preface"].translate and not by_slug["bibliography"].translate
    chapter = by_slug["ch10"]
    assert chapter.title == "Incomplete classification"  # 柱から取ったきれいな題
    assert (chapter.segs[0].kind, chapter.segs[0].text) == ("heading", "Incomplete classification")
    assert ("heading", "A subheading") in [(s.kind, s.text) for s in chapter.segs]


REPETITION = (
    "R e petit i o n a n d D i f f e re n c e i n K ie r kegaa rd's 1 843 Jou rnal E ntr i e s"
)


def essay_page(number: int, title: str, head: str | None = None) -> CleanPage:
    """論文の最初のページ: 本文と同じ大きさの短い題、大きな空き、本文。"""
    t = Typesetter()
    t.line(title, short=True)
    t.line("Opening words " + FULL, gap=60)
    t.line("that go on " + FULL)
    t.line("for a while " + FULL)
    t.line("and stop.", short=True)
    return page(number, t.rows, head)


def body_page(number: int, head: str | None, words: int = 60) -> CleanPage:
    t = Typesetter()
    for _ in range(words // 10):
        t.line("one two three four five six seven eight nine ten")
    return page(number, t.rows, head)


def contents_page(number: int) -> CleanPage:
    t = Typesetter()
    t.line("CONTENTS", short=True)
    t.line("Notes on Method 123", gap=60)
    t.line("Repetition and Difference in K i erkegaard's 1843")
    t.line("Journal Entries 81", indent=20)
    t.line("S ystematic Doubt 203")
    return page(number, t.rows)


def test_essay_collection_is_split_by_sunk_titles() -> None:
    pages = [
        contents_page(1),
        essay_page(2, "N o t e s on M ethod"),
        body_page(3, "THE BOOK"),
        body_page(4, "N O T E S ON M E THOD"),
        essay_page(5, REPETITION),
        body_page(6, "THE BOOK"),
        body_page(7, "REPE T I T I O N"),
        essay_page(8, "S y s t e m a tic D oubt"),
        body_page(9, "THE BOOK"),
        body_page(10, "SYSTEMATIC DOUBT"),
        body_page(11, "INDEX OF NAMES"),
    ]
    sections = build(pages, BODY)
    assert [(s.slug, s.translate) for s in sections] == [
        ("contents", False),
        ("notes_on_method", True),
        ("repetition_and_differenc", True),
        ("systematic_doubt", True),
        ("indexofnames", False),
    ]
    # 題は目次のきれいな形になる。目次で 2 行に折り返された題も拾う
    titles = [s.title for s in sections[1:4]]
    assert titles[0] == "Notes on Method"
    assert titles[1] == "Repetition and Difference in Ki erkegaard's 1843 Journal Entries"
    assert titles[2] == "Systematic Doubt"
    assert sections[1].segs[0].text == "Notes on Method"


def test_page_with_a_running_head_never_starts_a_section() -> None:
    pages = [essay_page(1, "An Essay"), essay_page(2, "Not a title", head="AN ESSAY")]
    assert len(build(pages, BODY)) == 1


def test_last_line_of_a_paragraph_is_not_a_title() -> None:
    t = Typesetter()
    t.line("ends here.", short=True)
    t.line("A new part begins " + FULL, gap=60)
    t.line("and continues " + FULL)
    t.line("and stops.", short=True)
    assert [s.slug for s in build([page(1, t.rows)], BODY)] == ["front"]


def test_single_article_without_heads_is_translated() -> None:
    t = Typesetter()
    t.line("Working with Doubt", size=16.0, short=True)
    pages = [page(1, t.rows + body_page(1, None, 200).rows[1:]), body_page(2, None, 200)]
    (section,) = build(pages, BODY)
    assert (section.slug, section.translate) == ("working_with_doubt", True)


def test_title_page_without_heads_is_skipped_in_a_book_with_heads() -> None:
    t = Typesetter()
    t.line("THE BOOK", size=20.0, short=True)
    t.line("Some Publisher", short=True, gap=200)
    pages = [
        page(1, t.rows),
        essay_page(2, "An Essay"),
        body_page(3, "THE BOOK"),
        body_page(4, "AN ESSAY"),
    ]
    assert [(s.slug, s.translate) for s in build(pages, BODY)] == [
        ("s01", False),
        ("an_essay", True),
    ]


def test_centered_dedication_stays_together_and_title_stands_apart() -> None:
    t = Typesetter()

    def centered(text: str, half: float, gap: float = 12) -> None:
        t.y -= gap
        middle = (LEFT + RIGHT) / 2
        t.rows.append(Row(x0=middle - half, x1=middle + half, y1=t.y, size=BODY, text=text))

    t.line("Body text that opens the page " + FULL)
    t.line("and ends here.", short=True)
    centered("This volume is offered to an old friend of", 110, gap=20)
    centered("many years, a reader of rare patience, who", 125)
    centered("taught me how to read slowly.", 90)
    centered("PROLOGUE", 30, gap=20)
    t.line("This is the prologue, which begins with " + FULL, indent=10, gap=20)
    t.line("an indent and goes on to its end.", short=True)
    got = texts([page(1, t.rows)])
    assert [text for _, text in got[1:]] == [
        "This volume is offered to an old friend of many years, a reader of rare patience, who"
        " taught me how to read slowly.",
        "PROLOGUE",
        "This is the prologue, which begins with " + FULL + " an indent and goes on to its end.",
    ]
