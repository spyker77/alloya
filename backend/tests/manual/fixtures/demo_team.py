import json
from pathlib import Path

from src.ai.demo_instructions import (
    DEMO_ACTION_LIMITS,
    DEMO_CONTACT,
    DEMO_OWNER_EXAMPLE,
    DEMO_SPEECH_ONLY,
    DEMO_SPOKEN_TERMS,
)

SHARED_INSTRUCTIONS = f"Говори тепло. {DEMO_ACTION_LIMITS}\n{DEMO_SPOKEN_TERMS}.\n{DEMO_SPEECH_ONLY}\n{DEMO_CONTACT}"

SPECIALIST_ANSWER = (
    "Начни с запрошенного факта. На вопрос «нужно ли» достаточно ответа и существенного условия. "
    "Шаги объясняй, когда владелец спрашивает, как это сделать."
)


def demo_team() -> dict:
    team = json.loads(Path(__file__).with_name("demo-team.json").read_text(encoding="utf-8"))
    for member in (team["entry"], *team["members"]):
        guidance = DEMO_OWNER_EXAMPLE if member is team["entry"] else SPECIALIST_ANSWER
        member["instructions"] = f"{SHARED_INSTRUCTIONS}\n\n{member.pop('role_instructions')} {guidance}"
    return team


if __name__ == "__main__":
    print(json.dumps(demo_team(), ensure_ascii=False, indent=2))
