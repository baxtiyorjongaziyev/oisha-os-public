def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/finance/finance_source.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_row_value"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.finance.finance_source import _row_value as fn
    actual = fn(*[{"currency": ""}, "currency"], **{"default": "UZS"})
    json.dumps(actual, allow_nan=False)
    assert actual == "UZS"
