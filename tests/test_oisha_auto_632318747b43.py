def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/handlers/kirim.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_format_income_amount_for_celebration"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.handlers.kirim import _format_income_amount_for_celebration as fn
    actual = fn(*[{"currency": "UZS", "raw": "500 000,", "value": 500000}], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == "500 000 so'm"
