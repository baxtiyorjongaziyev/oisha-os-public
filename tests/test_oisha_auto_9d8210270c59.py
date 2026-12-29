def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/daily_priority/gatherer.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_to_task"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.daily_priority.gatherer import _to_task as fn
    actual = fn(*[{"id": 7, "name": "   ", "price": 100, "updated_at": 86400}, "Demo", 259200], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == {"idle_days": 2, "lead_id": 7, "name": "Bitim #7", "price": 100, "stage": "Demo"}
