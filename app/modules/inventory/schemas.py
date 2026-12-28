from pydantic import BaseModel, Field


class WarehouseIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=100)
    sellable: bool = True       # whether its stock is for sale (roadmap 1.7): false for a returns quarantine


class WarehousePatch(BaseModel):
    """What changes of a warehouse (roadmap 1.7); a field left out stays."""
    name: str | None = Field(default=None, min_length=1, max_length=100)
    sellable: bool | None = None
