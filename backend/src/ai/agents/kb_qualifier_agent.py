import asyncio
import logging
from collections import defaultdict

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModelSettings

from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.ai.models import KB_QUALIFIER_MODEL
from src.infrastructure.yandex import build_yandex_agent_model

logger = logging.getLogger(__name__)

KB_NORMALIZE_TIMEOUT = 30.0
TABLE_PREFIX = "|"
HEADING_PREFIX = "#"


class QualifierLink(BaseModel):
    fact_line: int = Field(description="НОМЕР строки с фактом (цена, услуга, акция), к которому относится условие")
    qualifier_line: int = Field(description="НОМЕР строки с условием, которое меняет этот факт")


class QualifierLinks(BaseModel):
    links: list[QualifierLink] = Field(default_factory=list)


INSTRUCTIONS = """\
Ты анализируешь базу знаний компании для голосового ассистента. Каждая строка документа пронумерована.
Найди пары «факт → условие», где УСЛОВИЕ находится в ДРУГОМ разделе документа, чем сам факт.

Условие — это то, что меняет цену или доступность для клиента: «не входит», «оплачивается отдельно»,
«только по будням», «при заказе от», «кроме», «доплата», «при условии», «не распространяется».

Верни ТОЛЬКО НОМЕРА строк: fact_line — номер строки с фактом, qualifier_line — номер строки с условием.
Никакого текста из документа возвращать не нужно.
Если условие уже стоит в том же разделе рядом с фактом — НЕ включай эту пару.
Если таких пар нет — верни пустой список.
"""
INSTRUCTIONS = f"{INSTRUCTIONS}\n\n{TRANSCRIPT_INJECTION_GUARD}"

kb_qualifier_agent = Agent(
    build_yandex_agent_model(KB_QUALIFIER_MODEL),
    model_settings=OpenAIChatModelSettings(openai_reasoning_effort="low"),
    output_type=QualifierLinks,
    instructions=INSTRUCTIONS,
    defer_model_check=True,
)


def numbered_document(document: str) -> str:
    return "\n".join(f"{index}: {line}" for index, line in enumerate(document.split("\n")))


def digit_tokens(text: str) -> list[str]:
    return ["".join(ch for ch in token if ch.isdigit()) for token in text.split() if any(ch.isdigit() for ch in token)]


def section_of(lines: list[str], index: int) -> int:
    for candidate in range(index, -1, -1):
        if lines[candidate].lstrip().startswith(HEADING_PREFIX):
            return candidate
    return -1


def usable_link(lines: list[str], link: QualifierLink) -> bool:
    if not (0 <= link.fact_line < len(lines) and 0 <= link.qualifier_line < len(lines)):
        return False
    if link.fact_line == link.qualifier_line:
        return False
    fact, qualifier = lines[link.fact_line].strip(), lines[link.qualifier_line].strip()
    if not fact or not qualifier:
        return False
    if fact.startswith(TABLE_PREFIX) or qualifier.startswith(TABLE_PREFIX):
        return False
    return not (fact.startswith(HEADING_PREFIX) or qualifier.startswith(HEADING_PREFIX))


def insertion_points(lines: list[str], links: list[QualifierLink]) -> dict[int, list[str]]:
    by_qualifier: dict[int, list[int]] = defaultdict(list)
    for link in links:
        if usable_link(lines, link):
            by_qualifier[link.qualifier_line].append(link.fact_line)

    planned: dict[int, list[str]] = defaultdict(list)
    for qualifier_line, fact_lines in by_qualifier.items():
        text = lines[qualifier_line].strip()
        by_section: dict[int, list[int]] = defaultdict(list)
        for fact_line in set(fact_lines):
            by_section[section_of(lines, fact_line)].append(fact_line)
        for heading, section_facts in by_section.items():
            if heading >= 0 and lines[heading + 1].strip() == text:
                continue
            end = next(
                (index for index in range(heading + 1, len(lines)) if lines[index].lstrip().startswith(HEADING_PREFIX)),
                len(lines),
            )
            section_lines = {index for index in range(heading + 1, end) if lines[index].strip()}
            heading_text = lines[heading].lstrip() if heading >= 0 else ""
            depth = len(heading_text) - len(heading_text.lstrip(HEADING_PREFIX))
            has_subsection = end < len(lines) and lines[end].lstrip().startswith(HEADING_PREFIX * (depth + 1))
            anchors = (
                [heading]
                if heading >= 0
                and not has_subsection
                and len(section_facts) > 1
                and set(section_facts) == section_lines
                else sorted(section_facts)
            )
            for anchor in anchors:
                if anchor + 1 < len(lines) and lines[anchor + 1].strip() == text:
                    continue
                if text not in planned[anchor]:
                    planned[anchor].append(text)
    return planned


def colocate_qualifiers(document: str, links: list[QualifierLink]) -> str:
    lines = document.split("\n")
    planned = insertion_points(lines, links)
    for anchor in sorted(planned, reverse=True):
        for text in reversed(planned[anchor]):
            lines.insert(anchor + 1, text)
    return "\n".join(lines)


async def normalize_knowledge_text(document: str) -> str:
    try:
        async with asyncio.timeout(KB_NORMALIZE_TIMEOUT):
            result = await kb_qualifier_agent.run(f"Документ базы знаний:\n\n{numbered_document(document)}")
    except TimeoutError:
        logger.warning(f"KB qualifier timed out after {KB_NORMALIZE_TIMEOUT}s — indexing the original document")
        return document
    fixed = colocate_qualifiers(document, result.output.links)
    if not set(digit_tokens(document)).issubset(set(digit_tokens(fixed))):
        logger.warning("KB qualifier co-location dropped a numeric token — indexing the original document")
        return document
    return fixed
