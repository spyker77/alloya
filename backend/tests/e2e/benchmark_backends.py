from fastapi import FastAPI

from src.ai.models import REALTIME_TO_CHAT_MODEL
from src.config import CONFIG
from src.main import app

ALICE_ANSWER_MODEL = "aliceai-llm-flash"


def answering_with(model: str, product: FastAPI) -> FastAPI:
    REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL] = model
    return product


alice_answers_app = answering_with(ALICE_ANSWER_MODEL, app)
