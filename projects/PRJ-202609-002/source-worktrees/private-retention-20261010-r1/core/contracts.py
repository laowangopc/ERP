from datetime import date
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Command(Input):
    version: int = Field(ge=1)
    key: str = Field(min_length=8, max_length=128)


class Completion(Command):
    note: str = Field(min_length=2, max_length=500)
    confirmed: Literal[True]


class Deadline(Command):
    due: date
    reason: str = Field(min_length=2, max_length=500)


class ToolCall(Input):
    name: str = Field(max_length=80)
    arguments: dict = Field(default_factory=dict)
