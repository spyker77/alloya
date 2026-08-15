import asyncio

from tests.services._knowledge_contract import CONTRACT

from src.config import CONFIG
from src.services.knowledge_backends import VectorStoreBackend


async def main() -> int:
    if not CONFIG.YANDEX_API_KEY or not CONFIG.YANDEX_FOLDER_ID:
        print("YANDEX_API_KEY / YANDEX_FOLDER_ID required")
        return 2

    backend = VectorStoreBackend()
    print(f"Running {len(CONTRACT)} contract checks against the REAL Yandex vector store\n")

    failures = 0
    for check in CONTRACT:
        try:
            await check(backend)
            print(f"  PASS  {check.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"  FAIL  {check.__name__}\n        {str(e).splitlines()[0]}")
        except Exception as e:
            failures += 1
            print(f"  ERROR {check.__name__}: {type(e).__name__}: {str(e)[:160]}")

    print()
    if failures:
        print(f"{failures}/{len(CONTRACT)} checks failed — the fake and the real service DISAGREE.")
        print("Update FakeKnowledgeBackend to match what the service actually did, then re-read every")
        print("caller that relied on the old behaviour. Record the new verdict in PROVIDER_FACTS.md.")
        return 1
    print(f"All {len(CONTRACT)} checks passed — the fake still models the real service.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
