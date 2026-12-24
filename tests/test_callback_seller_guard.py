"""Web dialer: sotuvchi aniqlanmasa, Tetamura nomidan qoʻngʻiroq yoki yozuv qilinmaydi."""
import pytest

from src.services.core.crm.callback_service import CrmCallService, UnknownSellerError


def test_unknown_or_missing_seller_is_not_guessed(tmp_path):
    svc = CrmCallService(db_path=str(tmp_path / "dialer.db"))
    for bad in (None, "", "begona"):
        with pytest.raises(UnknownSellerError):
            svc._get_seller(bad)
    assert svc._get_seller("tetamura")["name"].startswith("Tetamura")
