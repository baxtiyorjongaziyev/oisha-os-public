def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/sales_quality/helpers.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_avatar"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.sales_quality.helpers import _avatar as fn
    actual = fn(*["   "], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == "??"
