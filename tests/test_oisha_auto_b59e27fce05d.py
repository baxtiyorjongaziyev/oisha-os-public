def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/ai/task_creation/builders.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "estimate_due_hours"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.ai.task_creation.builders import estimate_due_hours as fn
    actual = fn(*["Keyingi hafta tez-tez so'raladigan savollarni yuborish"], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == 72
