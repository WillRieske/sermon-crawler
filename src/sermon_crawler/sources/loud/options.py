"""The Loud WordPress adapter's name and per-church options."""

from pydantic import BaseModel, ConfigDict

NAME = "loud-wordpress"


class LoudOptions(BaseModel):
    """Loud sites need no per-church settings, so any key under ``options`` is a mistake."""

    model_config = ConfigDict(extra="forbid", frozen=True)
