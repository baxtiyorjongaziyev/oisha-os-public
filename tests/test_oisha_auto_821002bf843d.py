def test_regression():
    import ast
    import json
    from pathlib import Path

    path = "src/services/core/finance/business_scorecard.py"
    defs = [d for d in ast.parse(Path(path).read_text(encoding="utf-8")).body
            if isinstance(d, ast.FunctionDef) and d.name == "_parse_duration_days"]
    if len(defs) != 1 or defs[0].decorator_list:
        raise ValueError("expected one pure function")
    from src.services.core.finance.business_scorecard import _parse_duration_days as fn
    actual = fn(*["45 kun"], **{})
    json.dumps(actual, allow_nan=False)
    assert actual == 45
