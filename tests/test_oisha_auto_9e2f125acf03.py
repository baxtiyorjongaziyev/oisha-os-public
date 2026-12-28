def test_regression():
    from pathlib import Path

    from bs4 import BeautifulSoup

    path = "marketing-os/frontend/index.html"
    markup = Path(path).read_text(encoding="utf-8")
    if path.endswith((".tsx", ".jsx")):
        markup = markup.replace("className=", "class=")
    nodes = BeautifulSoup(markup, "html.parser").select("title")
    if len(nodes) != 1:
        raise ValueError("expected one element")
    actual = nodes[0].get_text(" ", strip=True)
    assert actual == "Marketing OS"
