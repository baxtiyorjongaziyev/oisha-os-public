def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/daily_priority/composer.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "task_action"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.daily_priority.composer import task_action as fn
    actual = fn(*[{"name": "Demo", "stage": "SHARTNOMA"}, "sales"], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == "Demo bilan shartnomani imzolatib, avansni olish"
