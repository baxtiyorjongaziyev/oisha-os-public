"""Without the private group list nothing is distributed."""
from src.services.core.tarqatish import reja as r


def test_missing_group_list_sends_nowhere(tmp_path):
    q = r.qoidalar(tmp_path / "absent.json")
    assert all(r.reja(tur, q) == [] for tur in r.TURLAR)
    assert q["cheklov"]["kuniga_tolqin"] == 1
