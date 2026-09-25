import pytest

from src.utils.naming import generate_clone_name


async def test_first_clone_returns_plain_clone_suffix():
    async def check_exists(_name: str) -> bool:
        return False

    name = await generate_clone_name("My Assistant", check_exists, max_length=64)
    assert name == "My Assistant (clone)"


async def test_walks_counter_until_unique():
    taken = {"My Assistant (clone)", "My Assistant (clone 2)", "My Assistant (clone 3)"}

    async def check_exists(name: str) -> bool:
        return name in taken

    name = await generate_clone_name("My Assistant", check_exists, max_length=64)
    assert name == "My Assistant (clone 4)"


async def test_truncates_base_name_to_fit_max_length():
    async def check_exists(_name: str) -> bool:
        return False

    name = await generate_clone_name("A" * 50, check_exists, max_length=20)
    assert name == "AAAAAAAA (clone)"
    assert len(name) <= 20


async def test_raises_when_all_100_clones_taken():
    async def check_exists(_name: str) -> bool:
        return True

    with pytest.raises(ValueError, match="unique clone name"):
        await generate_clone_name("My Assistant", check_exists, max_length=64)
