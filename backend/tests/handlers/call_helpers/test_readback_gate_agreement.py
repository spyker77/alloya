import pytest

from src.handlers.call_helpers.readback import ReadbackEvidence, ReadbackSpeech, missing_readbacks

BOOKING = {"phone": "+79623332211", "datetime": "2026-05-01T11:00:00"}


@pytest.mark.parametrize(
    "shape,spoken,expected",
    [
        (
            "full read-back, digits grouped as the prompt asks",
            "Записываю: девять шесть два, три три три, двадцать два, одиннадцать, первое мая в 11:00",
            [],
        ),
        (
            "full read-back, hyphenated — how the model actually speaks digits",
            "Поняла, номер девять-шесть-два, три-три-три, два-два-один-один, в одиннадцать",
            [],
        ),
        (
            "last-digits confirmation — the form the prompt once mandated for ALL values",
            "Понял, заканчивается на два-два-один-один, в одиннадцать",
            ["phone"],
        ),
        ("no confirmation at all", "Хорошо, записываю.", ["phone", "datetime"]),
        (
            "wrong hour read back — the mishearing the gate exists to catch",
            "Записываю: девять шесть два, три три три, двадцать два, одиннадцать, в 12:00",
            ["datetime"],
        ),
    ],
)
def test_the_gate_accepts_exactly_the_confirmation_shapes_the_product_wants(shape, spoken, expected):
    assert missing_readbacks(BOOKING, ReadbackEvidence(2.0, (ReadbackSpeech(spoken, 1.0),))) == expected
