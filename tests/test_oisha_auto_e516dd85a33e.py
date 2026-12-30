def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/airtable/hygiene.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_card_label"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.airtable.hygiene import _card_label as fn
    actual = fn(*[{"Loyiha ID": "P-12", "Loyiha nomi": "   ", "Loyihani nomi?": "Sample Project"}, "record1"], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == "P-12 Sample Project"
