import pytest

from sermon_crawler.domain.sermon import Series, SermonKey
from tests.factories import SERIES_ONE, make_draft


def test_placed_copies_every_field_and_adds_the_position() -> None:
    draft = make_draft()
    sermon = draft.placed(3, 12)
    assert (sermon.position, sermon.series_size) == (3, 12)
    assert (sermon.title, sermon.date, sermon.series, sermon.speaker) == (
        draft.title,
        draft.date,
        draft.series,
        draft.speaker,
    )
    assert sermon.passages == draft.passages
    assert (sermon.church, sermon.id, sermon.slug, sermon.published) == (
        draft.church,
        draft.id,
        draft.slug,
        draft.published,
    )
    assert sermon.page_url == "https://grace.example.org/sermons/example-sermon-thirty-six/"


def test_key_is_church_slug_and_site_id() -> None:
    assert make_draft(id="42").placed(1, 1).key == SermonKey("grace-fellowship", "42")


def test_a_sermon_without_a_series_has_no_position() -> None:
    sermon = make_draft(series=None).placed(None, None)
    assert (sermon.series, sermon.position, sermon.series_size) == (None, None, None)


@pytest.mark.parametrize(
    ("series", "position", "size"),
    [(None, 1, 1), (None, None, 1), (SERIES_ONE, None, None), (SERIES_ONE, 1, None)],
)
def test_position_and_size_go_with_a_series_and_only_with_one(
    series: Series | None, position: int | None, size: int | None
) -> None:
    with pytest.raises(ValueError, match="series"):
        make_draft(series=series).placed(position, size)
