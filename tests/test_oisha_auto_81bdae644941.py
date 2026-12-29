def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/ai/quality/models.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_as_str_list"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.ai.quality.models import _as_str_list as fn
    actual = fn(*[[None, "Clear greeting", "", " Good tone "]], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == ["Clear greeting", "Good tone"]
