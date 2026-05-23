from pydantic import BaseModel


class ConsentStateResponse(BaseModel):
    marketing_email: bool


class ConsentUpdate(BaseModel):
    marketing_email: bool
