"""validate_metadata(): the dashboard's only user-entered input.

bandaid's Seestar50 profile maps site_lat/site_lon/site_elev/observer out of
the FITS header, and USER_META is applied last as an override. Real Seestar
frames carry SITELAT and SITELONG but no SITEELEV and no observer code, so
those two are required here and lat/lon are optional overrides that fall back
to the header when left blank.
"""

import pytest

from photom_dashboard import FORM_METADATA_KEYS, validate_metadata


def test_minimal_valid_input():
    meta, errors = validate_metadata(observer="xxxx", site_elev=1675)
    assert errors == []
    assert meta == {"observer": "XXXX", "site_elev": 1675.0}


def test_observer_is_trimmed_and_uppercased():
    meta, errors = validate_metadata(observer="  xxxx  ", site_elev="1675")
    assert errors == []
    assert meta["observer"] == "XXXX"


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_observer_required(blank):
    meta, errors = validate_metadata(observer=blank, site_elev=1675)
    assert "observer" not in meta
    assert any("observer" in e.lower() for e in errors)


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_elevation_required(blank):
    meta, errors = validate_metadata(observer="XXXX", site_elev=blank)
    assert "site_elev" not in meta
    assert any("elevation" in e.lower() for e in errors)


def test_elevation_must_be_numeric():
    meta, errors = validate_metadata(observer="XXXX", site_elev="high up")
    assert "site_elev" not in meta
    assert any("number" in e.lower() for e in errors)


@pytest.mark.parametrize("text", ["nan", "NaN", "inf", "-inf", "infinity"])
def test_non_finite_elevation_is_rejected(text):
    # float() accepts all of these, and nothing downstream would catch them:
    # site_elev has no range check at all.
    meta, errors = validate_metadata(observer="XXXX", site_elev=text)
    assert "site_elev" not in meta
    assert any("number" in e.lower() for e in errors)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_lat_lon_are_rejected(value):
    # The range check is `abs(value) > limit`, which is False for NaN -- so
    # without an explicit finiteness test a NaN latitude passes validation.
    meta, errors = validate_metadata(
        observer="XXXX", site_elev=1675, site_lat=value, site_lon=value
    )
    assert "site_lat" not in meta
    assert "site_lon" not in meta
    assert len(errors) == 2


@pytest.mark.parametrize("flag", [True, False])
def test_booleans_are_not_numbers(flag):
    meta, errors = validate_metadata(observer="XXXX", site_elev=flag)
    assert "site_elev" not in meta
    assert any("number" in e.lower() for e in errors)


def test_negative_elevation_is_allowed():
    # Below sea level is a real place to observe from (Dead Sea, Death Valley).
    meta, errors = validate_metadata(observer="XXXX", site_elev=-50)
    assert errors == []
    assert meta["site_elev"] == -50.0


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_lat_lon_are_omitted_so_the_header_supplies_them(blank):
    meta, errors = validate_metadata(
        observer="XXXX", site_elev=1675, site_lat=blank, site_lon=blank
    )
    assert errors == []
    assert "site_lat" not in meta
    assert "site_lon" not in meta


def test_a_full_form_fills_exactly_the_form_metadata_keys():
    # make_bandaid_processor's prep-failure hint relies on FORM_METADATA_KEYS
    # naming what the form can supply.
    meta, errors = validate_metadata("XYZ", "100", "40", "-90")
    assert errors == []
    assert set(meta) == FORM_METADATA_KEYS


def test_supplied_lat_lon_override():
    meta, errors = validate_metadata(
        observer="XXXX", site_elev=1675, site_lat="30.5952", site_lon="-103.936"
    )
    assert errors == []
    assert meta["site_lat"] == pytest.approx(30.5952)
    assert meta["site_lon"] == pytest.approx(-103.936)


@pytest.mark.parametrize("lat", [90.1, -90.1, 1000])
def test_latitude_range_checked(lat):
    meta, errors = validate_metadata(observer="XXXX", site_elev=1675, site_lat=lat)
    assert "site_lat" not in meta
    assert any("latitude" in e.lower() for e in errors)


@pytest.mark.parametrize("lon", [180.1, -180.1, 1000])
def test_longitude_range_checked(lon):
    meta, errors = validate_metadata(observer="XXXX", site_elev=1675, site_lon=lon)
    assert "site_lon" not in meta
    assert any("longitude" in e.lower() for e in errors)


@pytest.mark.parametrize("edge", [90, -90])
def test_latitude_bounds_are_inclusive(edge):
    meta, errors = validate_metadata(observer="XXXX", site_elev=1675, site_lat=edge)
    assert errors == []
    assert meta["site_lat"] == float(edge)


def test_non_numeric_lat_lon_reported():
    meta, errors = validate_metadata(
        observer="XXXX", site_elev=1675, site_lat="north", site_lon="west"
    )
    assert "site_lat" not in meta
    assert "site_lon" not in meta
    assert len(errors) == 2


def test_required_lat_lon_cannot_be_blank():
    # A telescope whose headers carry no position (the Dwarf 3).
    meta, errors = validate_metadata(
        observer="XXXX", site_elev=1675, require=("site_lat", "site_lon")
    )
    assert "site_lat" not in meta and "site_lon" not in meta
    assert len(errors) == 2
    assert all("required" in e for e in errors)

    meta, errors = validate_metadata(
        observer="XXXX", site_elev=1675, site_lat="40", site_lon="-90",
        require=("site_lat", "site_lon"),
    )
    assert errors == []
    assert (meta["site_lat"], meta["site_lon"]) == (40.0, -90.0)


def test_all_errors_are_collected_not_just_the_first():
    meta, errors = validate_metadata(
        observer="", site_elev="", site_lat=95, site_lon=-500
    )
    assert meta == {}
    assert len(errors) == 4
