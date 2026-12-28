def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/sales_quality/console_routes.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_clamp_days"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.sales_quality.console_routes import _clamp_days as fn
    actual = fn(*[0], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == 1
