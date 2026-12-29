def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/rop/service.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_find_seller_calls"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.rop.service import _find_seller_calls as fn
    actual = fn(*["  ", {"seller a": {"answered": 3, "total": 5}}], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == {}
