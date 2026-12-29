def test_regression():
    import re
    from pathlib import Path

    css = Path("data/webapp/style.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    blocks = [body for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
              if ".card img" in [n.strip() for n in names.split(",")]]
    if len(blocks) != 1:
        raise ValueError("expected one flat rule")
    values = [v.strip() for item in blocks[0].split(";") for k, sep, v in [item.partition(":")]
              if sep and k.strip() == "object-fit"]
    if len(values) > 1:
        raise ValueError("ambiguous property")
    actual = values[0] if values else None
    assert actual == "cover"
