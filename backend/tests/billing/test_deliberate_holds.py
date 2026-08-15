import ast
from pathlib import Path

import pytest

from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider

from ._spec import SRC

DELEGATED_SUBSCRIPTION_METHODS = ("create_subscription_checkout", "find_subscription_id")


def call_sites(method: str) -> list[str]:
    found = []
    for path in Path(SRC).rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            f"{path.relative_to(Path(SRC).parent)}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == method
        )
    return found


@pytest.mark.parametrize("method", DELEGATED_SUBSCRIPTION_METHODS)
def test_the_delegated_subscription_client_exists(method):
    assert callable(getattr(CloudPaymentsProvider, method))


@pytest.mark.parametrize("method", DELEGATED_SUBSCRIPTION_METHODS)
def test_the_delegated_subscription_path_is_still_held(method):
    assert call_sites(method) == []
