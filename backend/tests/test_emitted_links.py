import ast
import inspect
from pathlib import Path
from urllib.parse import urlparse

import pytest

from src import config
from src.config import CONFIG

BACKEND_SRC = Path(inspect.getfile(config)).resolve().parent
ROUTES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "routes"
STATIC = ROUTES.parents[1] / "static"

BACKEND_OWNED_PREFIXES = ("/api/", "/problems/")


def route_exists(path: str) -> bool:
    segments = [s for s in path.strip("/").split("/") if s]
    return _resolve(ROUTES, segments) or STATIC.joinpath(*segments).is_file()


def _resolve(node: Path, segments: list[str]) -> bool:
    if not segments:
        return (node / "+page.svelte").exists()
    head, rest = segments[0], segments[1:]
    if (node / head).is_dir() and _resolve(node / head, rest):
        return True
    for child in sorted(node.iterdir()):
        if not child.is_dir():
            continue
        if child.name.startswith("("):
            if _resolve(child, segments):
                return True
        elif child.name.startswith("[") and _resolve(child, rest):
            return True
    return False


def declared_link_helpers() -> set[str]:
    tree = ast.parse(Path(inspect.getfile(config)).resolve().read_text(encoding="utf-8"))
    definitions = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    found: set[str] = set()
    while True:
        grown = {
            name
            for name, node in definitions.items()
            if name not in found
            and any(
                isinstance(inner, ast.Attribute) and (inner.attr == "PUBLIC_BASE_URL" or inner.attr in found)
                for inner in ast.walk(node)
            )
        }
        if not grown:
            return found
        found |= grown


def emitted_page_paths() -> dict[str, str]:
    found = {}
    for name in declared_link_helpers():
        member = getattr(type(CONFIG), name, None)
        value = getattr(CONFIG, name) if isinstance(member, property) else getattr(CONFIG, name)("placeholder")
        found[name] = urlparse(value).path
    return found


frontend_routes = pytest.mark.skipif(not ROUTES.exists(), reason="frontend route tree not mounted in this container")


@frontend_routes
@pytest.mark.parametrize("helper", sorted(emitted_page_paths()))
def test_every_emitted_link_resolves_to_a_frontend_resource(helper):
    assert route_exists(emitted_page_paths()[helper])


@frontend_routes
def test_the_billing_link_points_at_the_billing_tab():
    assert "tab=billing" in urlparse(CONFIG.BILLING_URL).query


@frontend_routes
def test_the_layout_group_lookup_does_not_pass_everything():
    assert not route_exists("/no-such-page")
    assert not route_exists("/dashboard/no-such-page")
    assert not route_exists("/no-such-asset.png")


def test_no_page_link_is_built_by_hand_outside_the_config_helpers():
    offenders = []
    for path in BACKEND_SRC.rglob("*.py"):
        if path.name == "config.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.JoinedStr):
                continue
            if not _mentions_base_url(node):
                continue
            literal = "".join(v.value for v in node.values if isinstance(v, ast.Constant))
            tail = literal[literal.index("/") :] if "/" in literal else literal
            if not tail.startswith(BACKEND_OWNED_PREFIXES):
                offenders.append(f"{path.relative_to(BACKEND_SRC.parent)}:{node.lineno}")

    assert offenders == []


def _mentions_base_url(node: ast.JoinedStr) -> bool:
    return any(
        isinstance(inner, ast.Attribute) and inner.attr == "PUBLIC_BASE_URL"
        for value in node.values
        for inner in ast.walk(value)
    )


def test_the_link_helper_list_is_derived_not_maintained():
    assert declared_link_helpers() == {
        "BILLING_URL",
        "BRAND_MARK_URL",
        "CALLS_URL",
        "DASHBOARD_URL",
        "NUMBERS_URL",
        "PARTNER_URL",
        "PRIVACY_URL",
        "TERMS_URL",
        "call_url",
        "invite_url",
        "password_reset_url",
        "verify_email_url",
    }
