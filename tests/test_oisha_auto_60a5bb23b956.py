from src.utils.telegram_text import strip_markdown


def test_regression():
    assert strip_markdown("## C#") == "C#"
