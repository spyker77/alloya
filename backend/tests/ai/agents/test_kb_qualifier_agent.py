import pytest

from src.ai.agents.kb_qualifier_agent import (
    QualifierLink,
    colocate_qualifiers,
    digit_tokens,
    numbered_document,
    section_of,
)

PRICE_DOC = "\n".join(
    [
        "# Салон",
        "",
        "## Прайс",
        "Окрашивание в один тон — 4500 рублей.",
        "",
        "## Расходные материалы",
        "Стоимость краски в цену окрашивания НЕ входит — от 1200 рублей.",
    ]
)
PRICE_LINK = QualifierLink(fact_line=3, qualifier_line=6)

SECTION_DOC = "\n".join(
    [
        "## Стрижки",
        "Женская стрижка — 2200 рублей.",
        "Мужская стрижка — 1400 рублей.",
        "Детская стрижка — 900 рублей.",
        "",
        "## Мастера",
        "У топ-стилистов другая стоимость услуг.",
    ]
)


def test_numbered_document_is_what_the_model_sees():
    assert numbered_document("a\nb").split("\n") == ["0: a", "1: b"]


def test_qualifier_lands_directly_under_its_fact():
    lines = colocate_qualifiers(PRICE_DOC, [PRICE_LINK]).split("\n")
    at = lines.index("Окрашивание в один тон — 4500 рублей.")
    assert lines[at + 1] == "Стоимость краски в цену окрашивания НЕ входит — от 1200 рублей."


def test_original_qualifier_is_left_in_place():
    fixed = colocate_qualifiers(PRICE_DOC, [PRICE_LINK])
    assert fixed.count("Стоимость краски в цену окрашивания НЕ входит — от 1200 рублей.") == 2


def test_no_numeric_token_is_lost():
    fixed = colocate_qualifiers(PRICE_DOC, [PRICE_LINK])
    assert set(digit_tokens(PRICE_DOC)).issubset(set(digit_tokens(fixed)))


@pytest.mark.parametrize(
    "document,links",
    [
        (PRICE_DOC, [PRICE_LINK]),
        (SECTION_DOC, [QualifierLink(fact_line=fact, qualifier_line=6) for fact in (1, 2, 3)]),
    ],
    ids=["fact", "section"],
)
def test_applying_twice_does_not_stack_duplicates(document, links):
    original = document.split("\n")
    once = colocate_qualifiers(document, links)
    current = once.split("\n")
    rebased = [
        QualifierLink(
            fact_line=current.index(original[link.fact_line]),
            qualifier_line=len(current) - 1 - current[::-1].index(original[link.qualifier_line]),
        )
        for link in links
    ]
    assert colocate_qualifiers(once, rebased) == once


def test_out_of_range_index_is_refused():
    assert colocate_qualifiers(PRICE_DOC, [QualifierLink(fact_line=3, qualifier_line=999)]) == PRICE_DOC
    assert colocate_qualifiers(PRICE_DOC, [QualifierLink(fact_line=-1, qualifier_line=6)]) == PRICE_DOC


def test_self_referential_link_is_refused():
    assert colocate_qualifiers(PRICE_DOC, [QualifierLink(fact_line=6, qualifier_line=6)]) == PRICE_DOC


def test_headings_and_blank_lines_are_never_moved():
    assert colocate_qualifiers(PRICE_DOC, [QualifierLink(fact_line=3, qualifier_line=2)]) == PRICE_DOC
    assert colocate_qualifiers(PRICE_DOC, [QualifierLink(fact_line=3, qualifier_line=4)]) == PRICE_DOC


def test_markdown_table_rows_are_never_touched():
    doc = "## Прайс\n| Окрашивание | 4500 |\n\n## Условия\n| Краска | не входит |"
    assert colocate_qualifiers(doc, [QualifierLink(fact_line=1, qualifier_line=4)]) == doc


def test_section_wide_qualifier_is_inserted_once_under_the_heading():
    links = [QualifierLink(fact_line=fact, qualifier_line=6) for fact in (1, 2, 3)]
    fixed = colocate_qualifiers(SECTION_DOC, links)
    assert fixed.count("У топ-стилистов другая стоимость услуг.") == 2
    lines = fixed.split("\n")
    assert lines[lines.index("## Стрижки") + 1] == "У топ-стилистов другая стоимость услуг."


@pytest.mark.parametrize("heading", ["## Услуги\n", ""])
@pytest.mark.parametrize("unlinked", ["Маникюр — 900 рублей.", "| Маникюр | 900 |", "Маникюр доступен ежедневно."])
def test_partial_qualifier_links_never_expand_to_unlinked_section_content(heading, unlinked):
    first = "Стрижка — 2200 рублей."
    last = "Окрашивание — 4500 рублей."
    condition = "Только по будням."
    document = f"{heading}{first}\n{unlinked}\n{last}\n\n## Условия\n{condition}"
    lines = document.split("\n")
    links = [
        QualifierLink(fact_line=lines.index(fact), qualifier_line=lines.index(condition))
        for fact in (first, last, first)
    ]

    assert colocate_qualifiers(document, links) == (
        f"{heading}{first}\n{condition}\n{unlinked}\n{last}\n{condition}\n\n## Условия\n{condition}"
    )


def test_single_fact_qualifier_still_attaches_to_the_fact_not_the_heading():
    fixed = colocate_qualifiers(SECTION_DOC, [QualifierLink(fact_line=2, qualifier_line=6)])
    lines = fixed.split("\n")
    assert lines[lines.index("Мужская стрижка — 1400 рублей.") + 1] == "У топ-стилистов другая стоимость услуг."


def test_complete_immediate_links_do_not_extend_into_an_unlinked_subsection():
    document = "## Услуги\nСтрижка\nОкрашивание\n### Маникюр\nМаникюр\n## Условия\nТолько по будням"
    links = [QualifierLink(fact_line=fact, qualifier_line=6) for fact in (1, 2)]

    assert colocate_qualifiers(document, links) == (
        "## Услуги\nСтрижка\nТолько по будням\nОкрашивание\nТолько по будням"
        "\n### Маникюр\nМаникюр\n## Условия\nТолько по будням"
    )


def test_section_of_finds_the_enclosing_heading():
    lines = SECTION_DOC.split("\n")
    assert section_of(lines, 2) == 0
    assert section_of(lines, 6) == 5


def test_empty_link_list_is_a_no_op():
    assert colocate_qualifiers(PRICE_DOC, []) == PRICE_DOC
