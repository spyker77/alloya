import asyncio

import httpx

from src.config import CONFIG
from src.infrastructure.numbers.exolve_api import ExolveApi
from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.services.numbers import NumberManagementError, RentalAttachSpec


async def _section(label, coro):
    print(f"\n=== {label} ===")
    try:
        return await coro
    except Exception as e:  # probe: surface the failure and keep going so one bad mapping doesn't hide the rest
        print(f"  ERROR {type(e).__name__}: {e}")
        return None


async def main() -> None:
    if not CONFIG.EXOLVE_API_TOKEN:
        print("EXOLVE_API_TOKEN is empty in this environment — set it in .env and restart the container.")
        return
    print(f"token present (len={len(CONFIG.EXOLVE_API_TOKEN)}); purchase gate = {CONFIG.EXOLVE_ALLOW_NUMBER_PURCHASE}")

    async with httpx.AsyncClient(timeout=20) as http:
        api = ExolveApi(http)
        mgr = ExolveRentalManager(http)

        catalog = await _section("list_catalog (GetList reference)", mgr.list_catalog("RU"))
        if catalog:
            for c in catalog.categories[:8]:
                print(f"  name={c.name!r}  title={c.title!r}")
            print(f"  total categories: {len(catalog.categories)}")

        if catalog and catalog.categories:
            cat = catalog.categories[0]
            regions = await _section(f"list_regions for {cat.name!r}", mgr.list_regions("RU", cat.name))
            if regions:
                for r in regions[:8]:
                    print(f"  region_id={r.region_id}  name={r.name!r}")
                print(f"  total regions: {len(regions)}")

            type_id, _, category_id = cat.name.partition(":")
            region_id = regions[0].region_id if regions else None
            req = {"type_id": int(type_id), "category_id": int(category_id), "limit": 3}
            if region_id:
                req["region_id"] = int(region_id)
            free = await _section(
                f"GetFree (read-only) type_id={type_id} category_id={category_id} region_id={region_id}",
                api.post_idempotent("v1/GetFree", req),
            )
            if free is not None:
                nums = free.get("numbers") or []
                print(f"  returned {len(nums)} numbers")
                for n in nums[:3]:
                    print(
                        f"  number_code={n.get('number_code')}  subscription_fee={n.get('subscription_fee')}  "
                        f"install_fee={n.get('install_fee')}  options={n.get('number_options')}"
                    )

        owned = await _section("list_owned (purchased numbers) — expect our owned DIDs", mgr.list_owned())
        if owned is not None:
            for o in owned:
                print(f"  {o.e164_number}  resource_id={o.provider_resource_id}  monthly_minor={o.monthly_fee_minor}")
            print(f"  total owned: {len(owned)}")

        print("\n=== safety gate (attach must refuse while purchase is disabled — no Lock/Buy) ===")
        try:
            await mgr.attach(RentalAttachSpec(country_code="RU", category_name="1104:10000", region_id="0"))
            print("  !!! attach did NOT raise — gate is OPEN; do not run further until fixed")
        except NumberManagementError as e:
            print(f"  OK refused: {e}")


asyncio.run(main())
