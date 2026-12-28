"""Audio formats a recording can arrive in (extension spec section 3.3)."""

from enum import Enum


class AudioFormat(Enum):
    """A recording's container; the value is what ``state.db`` stores."""

    MP3 = "mp3"
    WAV = "wav"
    M4A = "m4a"

    @property
    def extension(self) -> str:
        """The library file's extension, e.g. ``.mp3``."""
        return f".{self.value}"
