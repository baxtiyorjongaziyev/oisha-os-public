def test_regression():
    from pathlib import Path

    from bs4 import BeautifulSoup

    path = "salescoach-ai/apps/web/src/app/admin/page.tsx"
    markup = Path(path).read_text(encoding="utf-8")
    if path.endswith((".tsx", ".jsx")):
        markup = markup.replace("className=", "class=")
    nodes = BeautifulSoup(markup, "html.parser").select("h2")
    if len(nodes) != 1:
        raise ValueError("expected one element")
    actual = nodes[0].get_text(" ", strip=True)
    assert actual == "Sales Operations Dashboard"
