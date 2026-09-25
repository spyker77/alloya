from unittest.mock import AsyncMock, patch

import pytest

from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient


@pytest.mark.parametrize(
    "cause, patch_target, side_effect, expected",
    [
        ("unreachable", "list", ConnectionError("Name or service not known"), "unreachable"),
        ("misnamed", "empty", None, "no trunk named"),
    ],
)
async def test_each_origination_failure_names_its_own_cause(cause, patch_target, side_effect, expected):
    client = LiveKitControlClient()

    if patch_target == "list":
        ctx = patch.object(LiveKitControlClient, "_list_outbound_trunks", AsyncMock(side_effect=side_effect))
    else:
        ctx = patch.object(LiveKitControlClient, "_list_outbound_trunks", AsyncMock(return_value=[]))

    with ctx, pytest.raises(Exception) as exc:
        await client.resolve_outbound_trunk_id()

    assert expected in str(exc.value).lower()


async def test_an_unset_trunk_name_is_not_silent():
    client = LiveKitControlClient()

    with patch("src.handlers.call_helpers.telephony.livekit_control.CONFIG") as cfg:
        cfg.LIVEKIT_SIP_OUTBOUND_TRUNK_NAME = ""
        with pytest.raises(Exception) as exc:
            await client.resolve_outbound_trunk_id()

    assert "not configured" in str(exc.value).lower()
