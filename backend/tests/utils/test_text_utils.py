import pytest

from src.utils.text_utils import substitute_variables


@pytest.mark.parametrize(
    "text,variables,expected",
    [
        ("Привет, {{name}}!", {"name": "Иван"}, "Привет, Иван!"),
        (
            "Добро пожаловать, {{name}} (компания {{company}})!",
            {"name": "Анна", "company": "«Альфа»"},
            "Добро пожаловать, Анна (компания «Альфа»)!",
        ),
        (
            "{{name}} поздоровался. {{name}} помахал.",
            {"name": "Сергей"},
            "Сергей поздоровался. Сергей помахал.",
        ),
        ("Привет, {{name}}!", {}, "Привет, !"),
        (
            "{{greeting}} {{name}}, компания {{company}}!",
            {"greeting": "Здравствуй", "company": "«Гранит»"},
            "Здравствуй , компания «Гранит»!",
        ),
        ("Здравствуй!", {"name": "Иван"}, "Здравствуй!"),
        ("", {"name": "Иван"}, ""),
        ("Сумма: {{amount}}", {"amount": 42}, "Сумма: 42"),
        ("Цена: {{price}}", {"price": 19.99}, "Цена: 19.99"),
        ("Активен: {{active}}", {"active": True}, "Активен: True"),
        ("Привет, {{name}}!", {"name": None}, "Привет, !"),
        (
            "{{contact_name}} — {{company_name}}",
            {"contact_name": "Иван", "company_name": "«Ромашка»"},
            "Иван — «Ромашка»",
        ),
        ("{{greeting}}, друзья!", {"greeting": "Здравствуй"}, "Здравствуй, друзья!"),
        ("Город: {{place}}", {"place": "Сочи"}, "Город: Сочи"),
        ("{{first}}{{last}}", {"first": "Иван", "last": "Петров"}, "ИванПетров"),
    ],
)
def test_substitute_variables(text, variables, expected):
    result = substitute_variables(text, variables)
    assert result == expected


def test_substitute_variables_multiline():
    text = """Привет, {{name}},

    Компания {{company}} рада вас приветствовать.

    С уважением,
    {{sender}}"""
    variables = {"name": "Иван", "company": "«Ромашка»", "sender": "Анна"}
    result = substitute_variables(text, variables)

    assert "Привет, Иван," in result
    assert "Компания «Ромашка» рада вас приветствовать." in result
    assert "Анна" in result


def test_substitute_variables_special_chars():
    text = "Здравствуй, {{name}}! Как дела? ({{company}})"
    variables = {"name": "Анна", "company": "Гранит"}
    result = substitute_variables(text, variables)
    assert result == "Здравствуй, Анна! Как дела? (Гранит)"


def test_substitute_variables_invalid_syntax():
    text = "Привет, {name}, {{name}} и {{{name}}}"
    variables = {"name": "Иван"}
    result = substitute_variables(text, variables)
    assert result == "Привет, {name}, Иван и {Иван}"


def test_substitute_variables_with_spaces():
    text = "Привет, {{ name }}!"
    variables = {"name": "Иван"}
    result = substitute_variables(text, variables)
    # ``{{ name }}`` (with spaces) is intentionally NOT matched.
    assert result == "Привет, {{ name }}!"
