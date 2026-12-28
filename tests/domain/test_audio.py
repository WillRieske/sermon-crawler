from sermon_crawler.domain.audio import AudioFormat


def test_each_format_has_its_extension() -> None:
    assert [(f.value, f.extension) for f in AudioFormat] == [
        ("mp3", ".mp3"),
        ("wav", ".wav"),
        ("m4a", ".m4a"),
    ]


def test_every_extension_is_as_long_as_mp3s() -> None:
    """So the path budget, and every truncation, is the same for each format (ext spec 3.2)."""
    assert {len(f.extension) for f in AudioFormat} == {4}
