from fastapi import FastAPI

from src.handlers.call_helpers import cascade
from src.main import app

ALICE_ANSWER_MODEL = "aliceai-llm-flash"


def answering_with(model: str, product: FastAPI) -> FastAPI:
    cascade.VOICE_ANSWER_MODEL = model
    return product


alice_answers_app = answering_with(ALICE_ANSWER_MODEL, app)
