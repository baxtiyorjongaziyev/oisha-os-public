def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/marketing/seller_metrics.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_fmt_minutes"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.marketing.seller_metrics import _fmt_minutes as fn
    actual = fn(*[59.6], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == "1.0 soat"
