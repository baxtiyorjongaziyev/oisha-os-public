from src.services.sales_quality.helpers import _avatar


def test_regression():
    assert _avatar(" xy ") == "XY"
