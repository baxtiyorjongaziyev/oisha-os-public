"""Oisha bilan yozisha oladiganlar asosiy jamoa roʻyxatidan quriladi; ishdan ketganlar chiqmaydi."""
from src.services.core import safe_responder as sr


def test_departed_staff_not_whitelisted():
    allowed = sr.build_team_whitelist()
    assert not sr._in_whitelist(allowed, None, "E_Rhonurn")
    assert not sr._in_whitelist(allowed, None, "@Rhonur_JonBranding")


def test_active_staff_and_extras_whitelisted():
    allowed = sr.build_team_whitelist()
    assert sr._in_whitelist(allowed, 7100000002, None)  # Sigmona (team_roster)
    assert sr._in_whitelist(allowed, None, "sigmonjonbranding")  # katta-kichik harf farqi yoʻq
    assert sr._in_whitelist(allowed, None, "@OmeganzerinJonbranding")
    assert sr._in_whitelist(allowed, 100000001, None)  # egasi
    assert not sr._in_whitelist(allowed, 123, "begona_odam")
