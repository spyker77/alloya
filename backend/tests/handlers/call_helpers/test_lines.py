import re
from itertools import product

import pytest

from src.enums.assistant import MASCULINE_YANDEX_VOICES, YandexVoiceEnum
from src.enums.telephony import CallDirectionEnum
from src.handlers.call_helpers.lines import (
    GOODBYE_LINE,
    GOODBYE_LINE_OUTBOUND,
    TRANSFER_UNAVAILABLE_LINE,
    TRANSFER_UNAVAILABLE_LINE_MASCULINE,
    SpokenLineEnum,
    spoken_line,
)

FEMININE_FORMS = re.compile(r"\b(?:сама|расслышала|поняла|готова|узнала|сказала)\b", re.IGNORECASE)


@pytest.mark.parametrize(
    ("kind", "direction", "voice"), list(product(SpokenLineEnum, CallDirectionEnum, YandexVoiceEnum))
)
def test_every_line_exists_for_every_direction_and_voice(kind, direction, voice):
    assert spoken_line(kind, direction, voice.value).strip()


@pytest.mark.parametrize("voice", sorted(MASCULINE_YANDEX_VOICES))
@pytest.mark.parametrize("kind", list(SpokenLineEnum))
def test_a_masculine_voice_never_speaks_of_itself_in_the_feminine(kind, voice):
    assert FEMININE_FORMS.search(spoken_line(kind, CallDirectionEnum.INCOMING, voice.value)) is None


def test_a_callee_we_phoned_is_not_thanked_for_calling():
    assert spoken_line(SpokenLineEnum.GOODBYE, CallDirectionEnum.INCOMING, "marina") == GOODBYE_LINE
    assert spoken_line(SpokenLineEnum.GOODBYE, CallDirectionEnum.OUTGOING, "marina") == GOODBYE_LINE_OUTBOUND
    assert "за звонок" not in GOODBYE_LINE_OUTBOUND


def test_the_bare_constants_are_the_inbound_feminine_defaults():
    assert (
        spoken_line(SpokenLineEnum.TRANSFER_UNAVAILABLE, CallDirectionEnum.INCOMING, "marina")
        == TRANSFER_UNAVAILABLE_LINE
    )
    assert (
        spoken_line(SpokenLineEnum.TRANSFER_UNAVAILABLE, CallDirectionEnum.INCOMING, "zahar")
        == TRANSFER_UNAVAILABLE_LINE_MASCULINE
    )
