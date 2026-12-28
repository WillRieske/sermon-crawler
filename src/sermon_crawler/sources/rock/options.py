"""The Rock RMS adapter's name and per-church options (extension spec section 5.1)."""

from pydantic import BaseModel, ConfigDict

NAME = "rock-rms"


class RockOptions(BaseModel):
    """Where a Rock site keeps its sermons; the defaults match the observed site."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_path: str = "/sermons"
    page_param: str = "Page"
    series_link: str = 'article.series h3 a[href*="/series/"]'
    sermon_item: str = ".item-details"
    item_link: str = 'h3 a[href*="/sermon/"]'
    item_speaker: str = "h4"
    item_meta: str = "small"
    audio_link: str = ".c-sermons__media a[href]"
