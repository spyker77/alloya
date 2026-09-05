import ast
import pathlib
import re
import sys

SCAN_ROOT = "src"
SKIP_DIRS = frozenset({"__pycache__"})
MIN_EXPECTED_LINES = 15
SPOKEN_SUFFIXES = ("_LINE", "_LINES", "_CONFIRM_PREFIX")
SPOKEN_MODULES = ("handlers/call_helpers/lines.py", "handlers/call_helpers/cues.py")

BANNED = (
    ("за обращение", "госуслуги register — a salon says «спасибо за звонок»"),
    ("внешн", "developer vocabulary: the caller does not know we call external tools"),
    ("инструмент", "developer vocabulary: the caller does not know we call tools"),
    ("восстанавлива", "announces our infrastructure failing — say «одну секунду, пожалуйста»"),
    ("технические неполадки", "reveals the machine — describe what the CALLER experiences instead"),
    ("оформлю", "call-centre back-office speak — «записываю» is what a person says"),
    ("баз", "«база знаний» is our vocabulary, not the caller's"),
    ("подключить специалиста", "frames a colleague as plumbing — «специалист сейчас недоступен»"),
    ("назначенное время", "a confirmation must read the time BACK so a mishearing is catchable"),
    ("сессия", "internal vocabulary"),
    ("сервер", "internal vocabulary"),
)


def spoken_constants(tree: ast.Module, every_constant: bool) -> list[tuple[str, int, str]]:
    return [
        (node.targets[0].id, node.lineno, text)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id.isupper()
        and (every_constant or node.targets[0].id.endswith(SPOKEN_SUFFIXES))
        for text in literal_strings(node.value)
    ]


def literal_strings(value: ast.expr) -> list[str]:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return [value.value]
    if isinstance(value, ast.Tuple | ast.List):
        return [text for element in value.elts for text in literal_strings(element)]
    if isinstance(value, ast.JoinedStr):
        return [v.value for v in value.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
    return []


RELAYED_FACTORIES = ("declined", "written", "blocked", "failed", "read")
RELAYED_OWNER = "IntegrationOutcome"
RELAYED_BANNED = (
    ("yclients", "vendor slug — the caller never hears which back-office we use"),
    ("amocrm", "vendor slug"),
    ("bitrix", "vendor slug"),
    ("retailcrm", "vendor slug"),
    ("bnovo", "vendor slug"),
    ("iiko", "vendor slug"),
    ("личн", "«личный кабинет» addresses the WORKSPACE OWNER, not the person on the phone"),
    ("интеграци", "our plumbing, not the caller's concern"),
    ("внешн", "«внешняя система/сервис» is developer vocabulary"),
    ("сделк", "CRM vocabulary"),
    ("дубл", "CRM vocabulary"),
    ("токен", "developer vocabulary"),
)

UNSPEAKABLE = (
    ("__", "a literal blank — the model reads it aloud or improvises around it"),
    ("**", "markdown reaches TTS as characters"),
    ("`", "a backtick reaches TTS as a character"),
)
QUOTED_UTTERANCE = re.compile(r"«([^»]{4,})»")


def unspeakable_examples(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for quoted in QUOTED_UTTERANCE.findall(text):
        found.extend((quoted, why) for token, why in UNSPEAKABLE if token in quoted)
    return found


def relayed_outcomes(tree: ast.Module) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in RELAYED_FACTORIES:
            continue
        owner = node.func.value
        if not isinstance(owner, ast.Name) or owner.id != RELAYED_OWNER:
            continue
        for argument in node.args:
            found.extend((node.lineno, text) for text in literal_strings(argument))
    return found


def violations_in(path: pathlib.Path, root: pathlib.Path) -> tuple[list[str], int]:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as exc:
        return [f"{path.relative_to(root)}: cannot parse — {exc}"], 0
    found: list[str] = []
    constants = spoken_constants(tree, str(path).endswith(SPOKEN_MODULES))
    for name, lineno, text in constants:
        lowered = text.lower()
        for word, why in BANNED:
            if word in lowered:
                found.append(f"{path.relative_to(root)}:{lineno}  {name} says {text!r} — {why}")
    for lineno, line in enumerate(path.read_text().splitlines(), 1):
        for quoted, why in unspeakable_examples(line):
            found.append(f"{path.relative_to(root)}:{lineno}  example utterance «{quoted[:60]}» — {why}")
    relayed = relayed_outcomes(tree)
    for lineno, text in relayed:
        lowered = re.sub(r"\b\w+_\w+\b", " ", text.lower())
        for word, why in RELAYED_BANNED:
            if word in lowered:
                found.append(f"{path.relative_to(root)}:{lineno}  relayed to the caller: {text[:70]!r} — {why}")
    return found, len(constants) + len(relayed)


def collect_violations() -> tuple[list[str], int]:
    root = pathlib.Path(__file__).resolve().parent.parent
    violations: list[str] = []
    scanned = 0
    for path in sorted((root / SCAN_ROOT).rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        found, count = violations_in(path, root)
        violations.extend(found)
        scanned += count
    return violations, scanned


def main() -> int:
    violations, scanned = collect_violations()
    if scanned < MIN_EXPECTED_LINES:
        print(
            f"Caller-facing jargon: REFUSING a verdict — found only {scanned} spoken lines, expected {MIN_EXPECTED_LINES}+"
        )
        return 1
    print(f"Jargon in caller-facing lines: {len(violations)} (scanned {scanned} spoken constants)")
    for violation in violations:
        print(f"  {violation}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
