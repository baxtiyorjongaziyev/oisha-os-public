"""Synthetic projects only. No live ledger or Telegram connection."""
import pytest

from src.services.core.finance.project_match import NAME, SERVICES, choose, normalize


def project(title, *services, key="a"):
    return {"id": key, "fields": {NAME: title, SERVICES: list(services)}}


@pytest.mark.parametrize("source", ["caption", "text"])
def test_explicit_service_wins_over_payment_channel(source):
    request = {"client": "NAMUNA", "service": "click", source: "Xizmat:Moshina dizayn\nToʻlov turi: Click"}
    rows = [project("Namuna — Avtomobil dizayni", "Car wrap"), project("Namuna - Patent", "Patent", key="b")]
    assert choose(request, rows) == "a"
    assert choose(request, rows[1:]) is None


def test_client_brand_and_service_must_both_match():
    request = {"client": "Sinovchi opa – Namuna matolari", "service": "Logotip"}
    patent = project("Namuna matolari - Patent", "Patent", key="b")
    logo = project("Namuna matolari — Logotip", "Logo")
    assert choose(request, [patent]) is None
    assert choose(request, [logo, patent]) == "a"
    assert choose(request, [logo, project("Namuna matolari - Logo", "Logo", key="c")]) is None


def test_exact_name_and_service_alias():
    request = {"client": "Namuna", "service": "ekspert tekshiruvi"}
    rows = [project("Namuna - Ekspert tekshiruvi", "Naming check"), project("Namuna - Naming", "Naming", key="b")]
    assert choose(request, rows) == "a"
    assert choose({"client": "Namuna - Ekspert tekshiruvi"}, rows) == "a"
    assert choose({"client": "Namuna"}, rows) is None


def test_exact_stem_is_not_a_fuzzy_prefix():
    rows = [project("Namuna - Patent"), project("Namunachi", key="b")]
    assert choose({"client": "namuna"}, rows) == "a"
    assert choose({"client": "namuna"}, rows + [project("Namuna Logo", key="c")]) is None
    assert choose({"client": "Namuna"}, [project("Namuna Matolari - Logo", "Logo")]) is None
    assert choose({"client": "Nam"}, rows) is None


@pytest.mark.parametrize("client", [None, "", "a", "??", "  "])
def test_no_guess_from_unstructured_purpose(client):
    assert choose({"client": client, "purpose": "Namuna logo"}, [project("Namuna - Logo", "Logo")]) is None


def test_no_conflicting_service_or_ambiguous_caption():
    rows = [project("Namuna - Patent", "Logo")]
    assert choose({"client": "Namuna", "service": "Logo"}, rows) is None
    assert choose({"client": "Namuna", "service": "Patent"}, rows) is None
    request = {"client": "Namuna", "service": "Patent", "text": "Xizmat: Logotip"}
    assert choose(request, [project("Namuna - Logo", "Logo")]) is None
    assert choose(request, [project("Namuna - Patent", "Patent")]) is None


def test_normalization_preserves_word_boundaries_and_uzbek_letters():
    assert normalize("  SINOV–GʻOʻZA ") == normalize("sinov  ğöza")
    assert normalize("Sinov 5") != normalize("Sinov 50")


def test_no_match_when_another_possible_project_has_no_service():
    rows = [project("Namuna", key="b"), project("Namuna - Logo", "Logo")]
    assert choose({"client": "Namuna", "service": "Logo"}, rows) is None
    assert choose({"client": "Namuna - Logo"}, [project("Logo - Patent", "Patent")]) is None


def test_do_not_split_an_unknown_product_as_a_client_or_brand():
    assert choose({"client": "Namuna — Banner"}, [project("Banner — Logo", "Logo")]) is None
    assert choose({"client": "Namuna", "service": "Logo"}, [project("Namuna — Matolar", "Logo")]) is None


@pytest.mark.parametrize("service", ["click", "Logo", ""])
@pytest.mark.parametrize("title", ["Namuna - Logo + Patent", "Namuna Logo + Patent", "Namuna–Patent + Logo"])
def test_unrecognized_bundle_for_same_client_blocks_auto_link(service, title):
    single = project("Namuna - Logo", "Logo")
    bundle = project(title, "Logo", "Patent", key="b")
    request = {"client": "Namuna", "service": service}
    assert choose(request, [single, bundle]) is None
    assert choose(request, [bundle]) is None
    assert choose(request, [single, project("Namunachi Logo + Patent", key="c")]) == "a"


def test_correction_cannot_revive_a_stale_service():
    request = {"client": "Namuna", "service": "click", "caption": "Xizmat: Logo"}
    rows = [project("Namuna - Logo", "Logo")]
    assert choose({**request, "category_fixed": True}, rows) is None
    assert choose({**request, "service": None, "purpose": "Patent"}, rows) is None
