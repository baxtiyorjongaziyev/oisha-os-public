def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/call_events.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "format_duration"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.call_events import format_duration as fn
    actual = fn(*[89.6], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == "01:30"
