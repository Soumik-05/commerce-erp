from pydantic import BaseModel, Field


class ReopenIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
