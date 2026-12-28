def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/systematizer/proposal_guard.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "validate_proposal"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.systematizer.proposal_guard import validate_proposal as fn
    actual = fn(*[{"automation": "FAQ bot", "missing": [None, "CRM API"], "task": "Narx savoli", "weekly_minutes": 30}], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == {"automation": "FAQ bot", "missing": ["CRM API"], "task": "Narx savoli", "weekly_minutes": 30}
