def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/api/admin.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_coerce_text"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.api.admin import _coerce_text as fn
    actual = fn(*[{}], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == None
