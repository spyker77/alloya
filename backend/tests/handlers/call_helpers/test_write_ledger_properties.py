from hypothesis import given
from hypothesis import strategies as st

from src.handlers.call_helpers.write_ledger import write_key

JSONABLE = st.recursive(
    st.none() | st.booleans() | st.integers(min_value=-(2**63), max_value=2**63 - 1) | st.text(max_size=20),
    lambda children: st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=8), children, max_size=4),
    max_leaves=8,
)
TOOLS = st.sampled_from(["yclients_book_appointment", "send_email", "create_order"])


@given(tool=TOOLS, args=st.dictionaries(st.text(max_size=8), JSONABLE, max_size=5))
def test_the_same_write_always_keys_identically(tool, args):
    assert write_key(tool, args, "account-a") == write_key(tool, args, "account-a")


@given(tool=TOOLS, args=st.dictionaries(st.text(max_size=8), JSONABLE, min_size=2, max_size=5))
def test_key_ignores_argument_order(tool, args):
    reordered = dict(reversed(list(args.items())))
    assert write_key(tool, reordered, "account-a") == write_key(tool, args, "account-a")


@given(
    tool=TOOLS,
    a=st.dictionaries(st.text(max_size=8), JSONABLE, max_size=5),
    b=st.dictionaries(st.text(max_size=8), JSONABLE, max_size=5),
)
def test_different_writes_never_collide(tool, a, b):
    if a != b:
        assert write_key(tool, a, "account-a") != write_key(tool, b, "account-a")


@given(a=TOOLS, b=TOOLS, args=st.dictionaries(st.text(max_size=8), JSONABLE, max_size=4))
def test_the_tool_name_is_part_of_the_identity(a, b, args):
    if a != b:
        assert write_key(a, args, "account-a") != write_key(b, args, "account-a")
    assert write_key(a, args, "account-a") != write_key(a, args, "account-b")
