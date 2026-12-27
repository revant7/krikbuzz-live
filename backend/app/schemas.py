from typing import Literal

from pydantic import BaseModel, Field, field_validator


class SignupInput(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=80)


class LoginInput(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class PredictionInput(BaseModel):
    innings: int = Field(ge=1)
    over: int = Field(ge=1)
    bucket: Literal["0-5", "6-10", "11+"]


class BallInput(BaseModel):
    runs_bat: int = Field(default=0, ge=0, le=6)
    extras: int = Field(default=0, ge=0, le=7)
    extra_type: str | None = None
    batter: str | None = Field(default=None, max_length=80)
    bowler: str | None = Field(default=None, max_length=80)
    wicket: bool = False

    @field_validator("extra_type")
    @classmethod
    def valid_extra_type(cls, value: str | None) -> str | None:
        allowed = {None, "wide", "no_ball", "bye", "leg_bye", "penalty"}
        if value not in allowed:
            raise ValueError("extra_type must be wide, no_ball, bye, leg_bye, penalty, or null")
        return value


class SimulateInput(BaseModel):
    deliveries: list[BallInput] = Field(default_factory=list, max_length=120)


class ChatInput(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class AskInput(BaseModel):
    question: str = Field(min_length=1, max_length=500)
