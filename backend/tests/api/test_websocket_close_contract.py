import ast
from pathlib import Path

from src.enums.websocket import WEBSOCKET_CLOSE_REASONS, WebSocketCloseEnum

SRC_DIR = Path(__file__).resolve().parents[2] / "src"
REJECTION_HELPERS = {"reject_websocket", "reject_handshake"}
CYRILLIC = range(0x0400, 0x0500)


def websocket_endpoints():
    for path in sorted(SRC_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            for decorator in node.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                if isinstance(target, ast.Attribute) and target.attr == "websocket":
                    yield path, node


def test_every_websocket_rejection_routes_through_the_helpers():
    offenders = [
        f"{path.relative_to(SRC_DIR)}:{call.lineno} in {node.name}"
        for path, node in websocket_endpoints()
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "close"
        and call.keywords
    ]
    assert offenders == []


def test_the_rejection_helpers_still_exist_under_those_names():
    auth = ast.parse((SRC_DIR / "security" / "auth.py").read_text(encoding="utf-8"))
    defined = {n.name for n in ast.walk(auth) if isinstance(n, ast.AsyncFunctionDef)}

    assert defined >= REJECTION_HELPERS


def test_every_close_code_has_an_english_reason():
    assert set(WEBSOCKET_CLOSE_REASONS) == set(WebSocketCloseEnum)
    cyrillic = [c.name for c in WebSocketCloseEnum if any(ord(ch) in CYRILLIC for ch in c.reason)]
    assert cyrillic == []
