from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ir1s import clean, ids, pricing
from ir1s.models import Line, PageDump

slugs = st.from_regex(r"[a-z0-9_]{1,24}", fullmatch=True)


@given(slugs, slugs, st.integers(1, 9999), st.integers(1, 99))
def test_custom_id_roundtrip(book: str, chapter: str, ordinal: int, attempt: int) -> None:
    seg = ids.segment_id(book, chapter, ordinal)
    cid = ids.custom_id(seg, attempt)
    assert ids.CUSTOM_ID_RE.fullmatch(cid)  # Anthropic が受け付ける形
    assert ids.parse_custom_id(cid) == (seg, attempt)


@pytest.mark.parametrize("bad", ["", "Essays", "a-b", "a/b", "../etc", "x" * 25, "本"])
def test_slug_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        ids.check_slug(bad)


@pytest.mark.parametrize("bad", ["x", "a-b-0001", "a-b-0001-b2", "a-b-c-0001-a1"])
def test_parse_custom_id_rejects(bad: str) -> None:
    with pytest.raises(ValueError):
        ids.parse_custom_id(bad)


def test_src_hash_ignores_unicode_form() -> None:
    assert ids.src_hash("é") == ids.src_hash("é")


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("Preface xix", "Preface"),
        ("xvi i i Preface", "Preface"),
        ("2 The order of classifi cation", "The order of classifi cation"),
        ("'The death of sound philosophy' 3", "'The death of sound philosophy'"),
        ("1 86 The order of classification", "The order of classification"),
        ("I ncomplete classification 207", "I ncomplete classification"),
        ("War most civil", "War most civil"),  # ローマ数字に見える単語は消さない
        ("37", ""),
    ],
)
def test_strip_folio(raw: str, want: str) -> None:
    assert clean.strip_folio(raw) == want


def test_fix_text() -> None:
    assert clean.fix_text("of evil (u tter loss) .") == "of evil (u tter loss)."
    assert (
        clean.fix_text("wound , allowing ( = death) [ I I I 47] .")
        == "wound, allowing (= death) [I I I 47]."
    )
    assert clean.fix_text("its gutter . . .") == "its gutter ..."
    assert clean.fix_text("rewards . . the sprawling") == "rewards ... the sprawling"


def test_join_lines() -> None:
    assert (
        clean.join_lines(["the pseudo-com\u00ad", "munication of"]) == "the pseudo-communication of"
    )
    assert clean.join_lines(["at the flood-", "gates that"]) == "at the flood-gates that"
    assert clean.join_lines(["and - above all -", "massively"]) == "and - above all - massively"


def hyphens(extra: list[str]) -> clean.Hyphens:
    # 行末で語を切る組版だと分かるだけの、確かめられる例を 5 つ用意する
    seen = ["control", "process", "passage", "external", "negative"]
    broken = [w for word in seen for w in (f"x {word[:3]}-", f"{word[3:]} y")]
    return clean.Hyphens.survey([" ".join(seen), *broken, *extra])


def test_line_end_hyphens() -> None:
    found = hyphens(["the self-organizing machines of desiring production", "data and storms"])
    assert found.splits_words

    def join(left: str, right: str) -> str:
        return clean.join_lines([left, right], found)

    # つないだ形がほかの行にある
    assert join("under con-", "trol of") == "under control of"
    # ハイフンつきの形がほかの行にある
    assert join("a self-", "organizing whole") == "a self-organizing whole"
    # どちらの断片も、単独の語としては出てこない
    assert join("index of inhu-", "manity, for") == "index of inhumanity, for"
    # 左右とも単独の語として出てくるので、複合語と見なして残す
    assert join("descending data-", "storms and") == "descending data-storms and"
    assert join("the desiring-", "machines are") == "the desiring-machines are"
    # 崩れた語には手を出さない
    assert join("sImultAmQush-", "sCRAmbhng") == "sImultAmQush-sCRAmbhng"


def test_line_end_hyphens_need_evidence() -> None:
    # 語を切った跡が確かめられない本では、知らない語はつながない
    found = clean.Hyphens.survey(["burning the witch-", "burnings of control", "con-", "trol"])
    assert not found.splits_words
    assert clean.join_lines(["the witch-", "burnings"], found) == "the witch-burnings"
    assert clean.join_lines(["con-", "trol"], found) == "control"


def _line(x0: float, y1: float, text: str, size: float = 9.7, width: float = 280) -> Line:
    return Line(x0=x0, x1=x0 + width, y0=y1 - size, y1=y1, size=size, text=text)


def test_clean_page_merges_fragments_and_drops_head() -> None:
    page = PageDump(
        page=20,
        width=396,
        height=612,
        lines=[
            _line(204, 561, "I ncomplete classification", size=8.8),
            _line(326, 561, "1 87", size=8.8, width=20),
            _line(150, 236.3, "landscape of metaphysics,", width=180),
            _line(54, 236.3, "This", width=20),
            _line(82, 236.3, "is the ghost", width=60),
            _line(54, 248, "system, however indirectly."),
            _line(190, 30, "12", width=10),
        ],
    )
    cleaned = clean.clean_page(page, body=9.7)
    assert cleaned.head == "I ncomplete classification"
    assert [r.text for r in cleaned.rows] == [
        "system, however indirectly.",
        "This is the ghost landscape of metaphysics,",
    ]


def test_big_text_at_top_is_not_a_running_head() -> None:
    page = PageDump(page=24, width=396, height=612, lines=[_line(54, 561, "Chapter 1", size=11.2)])
    cleaned = clean.clean_page(page, body=9.7)
    assert cleaned.head is None and cleaned.rows[0].text == "Chapter 1"


def test_cost_estimate() -> None:
    sonnet = pricing.anthropic("claude-sonnet-5-5")
    est = pricing.estimate(sonnet, pricing.Load(100, 1000, 50_000, 20_000))
    # 共通部分 1000 を 1 回書き (2 倍)、99 回読む (0.05 倍)。入力 $1、出力 $5 / MTok
    assert est.expected_usd == pytest.approx((2000 + 99_000 * 0.05 + 50_000 + 20_000 * 5) / 1e6)
    assert est.upper_usd == pytest.approx((100_000 * 2 + 50_000 + 20_000 * 5) / 1e6)
    # 512 トークン未満の共通部分はキャッシュされない
    short = pricing.estimate(sonnet, pricing.Load(100, 300, 50_000, 20_000))
    assert short.expected_usd == short.upper_usd
    # キャッシュのない単価 (OpenRouter) は、入力をそのまま数える
    plain = pricing.estimate(pricing.Rates(0.2, 0.6), pricing.Load(10, 1000, 5000, 2000))
    assert plain.expected_usd == plain.upper_usd == pytest.approx((15_000 * 0.2 + 2000 * 0.6) / 1e6)
    assert pricing.estimate(pricing.FREE, pricing.Load(10, 1000, 5000, 2000)).upper_usd == 0
    with pytest.raises(pricing.UnknownModelError):
        pricing.anthropic("mystery-model")


def test_reported_cost_wins() -> None:
    from ir1s.models import TranslateResult

    result = TranslateResult(custom_id="x", ok=True, in_tokens=10**6, cost_usd=0.0123)
    assert pricing.actual(pricing.Rates(5.0, 5.0), result) == 0.0123


def test_running_head_with_body_sized_type_is_found_by_recurrence() -> None:
    def dump(number: int, head_size: float) -> PageDump:
        lines = [
            _line(120, 590, "COLLECTED ESSAYS", size=head_size, width=80),
            _line(54, 540, "Body text."),
        ]
        return PageDump(page=number, width=396, height=612, lines=lines)

    # OCR で 3 ページ目の柱だけ本文と同じ大きさに見えている
    pages, _ = clean.clean_pages([dump(1, 7.0), dump(2, 7.0), dump(3, 9.7)])
    assert [p.head for p in pages] == ["COLLECTED ESSAYS"] * 3
    assert [r.text for r in pages[2].rows] == ["Body text."]


def test_running_heads_in_the_bottom_margin_are_removed() -> None:
    def dump(number: int) -> PageDump:
        foot = "4 7 2 JOURNAL NAME" if number % 2 else "THE ARTICLE TITLE 4 7 3"
        lines = [
            _line(54, 540, "Body text."),
            _line(54, 40, foot, size=8.0, width=300),
            _line(54, 590, "Chapter 1", size=11.2, width=80),
        ]
        return PageDump(page=number, width=420, height=658, lines=lines)

    pages, _ = clean.clean_pages([dump(n) for n in range(1, 5)])
    # 章の見出しは、毎ページ同じでも柱として外さない
    assert [[r.text for r in p.rows] for p in pages] == [["Chapter 1", "Body text."]] * 4
    assert [p.head for p in pages] == ["JOURNAL NAME", "THE ARTICLE TITLE"] * 2


def spread(number: int, shift: float = 0.0, foot: tuple[str, str] | None = None) -> PageDump:
    """見開きでスキャンした PDF の 1 ページ。左右に 12 行ずつあり、shift だけ横にずれている。"""
    lines = []
    for n in range(12):
        y = 520 - 14 * n
        lines.append(_line(100 + shift, y, f"left {number} line {n} of the body", width=270))
        lines.append(_line(430 + shift, y, f"right {number} line {n} of the body", width=270))
    if foot:
        lines.append(_line(100 + shift, 120, foot[0], size=5.5, width=90))
        lines.append(_line(610 + shift, 120, foot[1], size=5.5, width=90))
    return PageDump(page=number, width=800, height=620, lines=lines)


def test_spreads_are_split_into_left_and_right_pages() -> None:
    from ir1s.ingest import layout

    dumps = [spread(1), spread(2, shift=25), spread(3, shift=-30)]
    assert layout.is_spread(dumps)
    pages, was_spread = layout.arrange(dumps)
    assert was_spread and [p.page for p in pages] == [1, 2, 3, 4, 5, 6]
    for left, right in zip(pages[::2], pages[1::2], strict=True):
        assert all(f.text.startswith("left") for f in left.lines) and len(left.lines) == 12
        assert all(f.text.startswith("right") for f in right.lines) and len(right.lines) == 12
        # 右のページは、左端が 0 になるようにずらしてある
        assert 0 <= min(f.x0 for f in right.lines) < 40
    # のどはページごとに探す (2 ページ目は 25pt 右にずれている)
    assert layout.gutter(dumps[1])[1] == pytest.approx(layout.gutter(dumps[0])[1] + 25)
    # 分けなければ、同じ高さの左右の行が 1 行につながってしまう
    merged = clean.merge_rows(dumps[0].lines)
    assert merged[0].text == "left 1 line 0 of the body right 1 line 0 of the body"
    assert clean.merge_rows(pages[0].lines)[0].text == "left 1 line 0 of the body"


def test_layout_can_be_forced() -> None:
    from ir1s.ingest import layout

    portrait = [
        PageDump(
            page=n, width=400, height=620, lines=[_line(50, 500 - 14 * i, "x") for i in range(12)]
        )
        for n in (1, 2)
    ]
    assert layout.arrange(portrait) == (portrait, False)
    assert layout.arrange([spread(1), spread(2)], "single")[1] is False
    # 縦長のページでも、指定すれば左右に分ける (2 段組みを段ごとに読むのにも使える)
    forced, was_spread = layout.arrange(portrait, "spread")
    assert was_spread and len(forced) == 4


def test_scan_margins_are_trimmed_so_that_foot_heads_are_found() -> None:
    from ir1s.ingest import layout

    def foot(n: int) -> tuple[str, str]:
        # ページ番号は OCR でよく読み違えられる
        left = [f"{n} I THE BOOK TITLE", "Ill! I THE BOOK TITLE", "9ft I THE BOOK TlTLE"][n % 3]
        return left, f"THE CHAPTER TITLE I {n + 1}"

    dumps = [spread(n, shift=5 * (n % 4), foot=foot(n)) for n in range(1, 13)]
    pages, _ = layout.arrange(dumps)
    # 紙のまわりの余白を除いたので、下の柱がページの下 8% に入る
    assert all(min(f.y1 for f in p.lines) < p.height * clean.FOOT_ZONE for p in pages)
    cleaned, _ = clean.clean_pages(pages)
    assert all(
        len(p.rows) == 12 and p.rows[-1].text.endswith("line 11 of the body") for p in cleaned
    )
    assert {p.head for p in cleaned[1::2]} == {"THE CHAPTER TITLE I"}


def test_footnotes_at_the_bottom_are_not_taken_for_heads() -> None:
    def dump(number: int) -> PageDump:
        lines = [_line(54, 540 - 14 * i, f"Body line {i} of page {number}.") for i in range(20)]
        lines.append(_line(54, 230, f"{number} Ibid., {40 + number}.", size=8.0, width=90))
        return PageDump(page=number, width=396, height=612, lines=lines)

    cleaned, _ = clean.clean_pages([dump(n) for n in range(1, 13)])
    assert all(p.rows[-1].text.endswith(f"Ibid., {40 + p.page}.") for p in cleaned)


def test_soft_hyphens_used_as_real_hyphens_are_kept() -> None:
    def dump(texts: list[str]) -> PageDump:
        lines = [_line(54, 540 - 14 * i, t) for i, t in enumerate(texts)]
        return PageDump(page=1, width=396, height=612, lines=lines)

    shy = clean.SOFT_HYPHEN
    browser = dump(
        [
            f"the cracked{shy}out remnants of a self{shy}consuming machine, Jean{shy}",
            f"François screams {shy}{shy} the series q(a v {shy}a) of non{shy}linear",
            f"time is out{shy}of{shy}joint and all{shy}too{shy}late.",
        ]
    )
    pages, _ = clean.clean_pages([browser])
    text = clean.fix_text(clean.join_lines([r.text for r in pages[0].rows]))
    assert "cracked-out" in text and "Jean-François" in text
    assert "screams -- the series q(a v -a)" in text
    # OCR の本のように行末にしかなければ、語を切った跡としてつなぐ
    ocr = dump([f"a pseudo-com{shy}", f"munication of the con{shy}", "trol"])
    pages, _ = clean.clean_pages([ocr])
    text = clean.fix_text(clean.join_lines([r.text for r in pages[0].rows]))
    assert text == "a pseudo-communication of the control"


def test_line_end_hyphen_before_a_capital() -> None:
    assert clean.join_lines(["the anti-", "Freudian turn"]) == "the anti-Freudian turn"
    # 索引のページ範囲のあとは、次の項目なのでつながない
    assert clean.join_lines(["Bataille 84, 369-", "Derrida 12"]) == "Bataille 84, 369- Derrida 12"
    assert clean.norm_ws("\ufd3esur\ufd3freal non\u2011linear") == "(sur)real non-linear"
