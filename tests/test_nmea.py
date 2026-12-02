from datetime import UTC, datetime

import pytest

from logline.core.model import Quality, RawMessage
from logline.parsers.base import ParseError
from logline.parsers.nmea import NmeaOptions, NmeaParser, build_sentence, checksum

RECEIVED = datetime(2026, 10, 30, 12, 35, 20, tzinfo=UTC)


def parse(text: str, **opts: object) -> list:
    parser = NmeaParser("nav", NmeaOptions(**opts))
    return parser.parse(RawMessage("nav", RECEIVED, text.encode()))


def test_checksum_known_value() -> None:
    # Reference sentence from the NMEA spec examples.
    assert checksum("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,") == "47"


def test_gga() -> None:
    [s] = parse("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert s.kind == "gga"
    assert s.fields["lat"] == pytest.approx(48 + 7.038 / 60)
    assert s.fields["lon"] == pytest.approx(11 + 31 / 60)
    assert s.fields["satellites"] == 8
    assert s.fields["altitude"] == 545.4
    assert s.time == datetime(2026, 10, 30, 12, 35, 19, tzinfo=UTC)
    assert s.quality is Quality.GOOD


def test_gga_southern_western_and_no_fix() -> None:
    [s] = parse(build_sentence("INGGA,000001.00,3633.0000,S,01133.0000,W,0,,,,M,,M,,"))
    assert s.fields["lat"] == pytest.approx(-36.55)
    assert s.fields["lon"] == pytest.approx(-11.55)
    assert s.quality is Quality.BAD


def test_time_of_day_midnight_rollover() -> None:
    received = datetime(2026, 10, 31, 0, 0, 1, tzinfo=UTC)
    parser = NmeaParser("nav", NmeaOptions())
    body = "GPGGA,235959.50,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,"
    [s] = parser.parse(RawMessage("nav", received, build_sentence(body).encode()))
    assert s.time == datetime(2026, 10, 30, 23, 59, 59, 500000, tzinfo=UTC)


def test_zda_clock_offset() -> None:
    [s] = parse(build_sentence("GPZDA,123518.00,30,10,2026,00,00"))
    assert s.time == datetime(2026, 10, 30, 12, 35, 18, tzinfo=UTC)
    assert s.fields["clock_offset_s"] == pytest.approx(2.0)


def test_hdt_and_multiple_sentences() -> None:
    text = (
        build_sentence("HEHDT,123.4,T") + "\r\n" + build_sentence("GPVTG,10.0,T,,M,5.5,N,10.2,K,A")
    )
    hdt, vtg = parse(text)
    assert hdt.fields == {"heading": 123.4}
    assert vtg.fields == {"cog": 10.0, "sog": 5.5}


def test_rmc() -> None:
    [s] = parse(build_sentence("GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,301026,003.1,W"))
    assert s.time == datetime(2026, 10, 30, 12, 35, 19, tzinfo=UTC)
    assert s.fields["sog"] == 22.4


def test_bad_checksum_raises() -> None:
    with pytest.raises(ParseError, match="checksum"):
        parse("$HEHDT,123.4,T*00")


def test_missing_checksum_optional() -> None:
    with pytest.raises(ParseError):
        parse("$HEHDT,123.4,T")
    [s] = parse("$HEHDT,123.4,T", require_checksum=False)
    assert s.fields["heading"] == 123.4


def test_partial_garbage_keeps_good_sentences() -> None:
    [s] = parse("garbage\n" + build_sentence("HEHDT,1.0,T"))
    assert s.fields["heading"] == 1.0


def test_unknown_and_filtered_sentences_ignored() -> None:
    assert parse(build_sentence("GPGSV,1,1,00")) == []
    assert parse(build_sentence("HEHDT,1.0,T"), sentences=["GGA"]) == []


def test_truncated_sentence_raises_parse_error() -> None:
    with pytest.raises(ParseError):
        parse(build_sentence("GPGGA,123519,4807.038"))


def test_dpt_water_depth_includes_positive_offset_only() -> None:
    [s] = parse(build_sentence("SDDPT,1234.5,6.0,"))
    assert s.fields["water_depth"] == pytest.approx(1240.5)
    assert s.units["water_depth"] == "m"
    [s] = parse(build_sentence("SDDPT,100.0,-2.0"))
    assert s.fields["water_depth"] == pytest.approx(100.0)


def test_dbt_metres_and_feet_fallback() -> None:
    [s] = parse(build_sentence("SDDBT,328.1,f,100.0,M,54.7,F"))
    assert s.fields["water_depth"] == 100.0
    [s] = parse(build_sentence("SDDBT,328.1,f,,M,,F"))
    assert s.fields["water_depth"] == pytest.approx(100.0, abs=0.01)


def test_mwv_apparent_and_true_wind_in_knots() -> None:
    [s] = parse(build_sentence("IIMWV,045.0,R,12.5,N,A"))
    assert s.fields == {"wind_angle": 45.0, "wind_speed": 12.5}
    assert s.quality is Quality.GOOD
    [s] = parse(build_sentence("IIMWV,300.0,T,10.0,M,A"))
    assert s.fields["wind_angle_true"] == 300.0
    assert s.fields["wind_speed_true"] == pytest.approx(10 * 3600 / 1852)
    [s] = parse(build_sentence("IIMWV,045.0,R,12.5,N,V"))
    assert s.quality is Quality.BAD


def test_mwd_vhw_mtw() -> None:
    mwd, vhw, mtw = parse(
        build_sentence("WIMWD,240.0,T,237.5,M,14.2,N,7.3,M")
        + "\r\n"
        + build_sentence("VWVHW,123.0,T,120.5,M,5.40,N,10.00,K")
        + "\r\n"
        + build_sentence("YXMTW,14.5,C")
    )
    assert mwd.fields == {"wind_direction_true": 240.0, "wind_speed_true": 14.2}
    assert vhw.fields == {"stw": 5.4, "heading_vhw": 123.0}
    assert mtw.fields == {"water_temp": 14.5}


def test_hdg_corrected_to_true_with_variation() -> None:
    [s] = parse(build_sentence("HCHDG,100.0,1.0,W,3.0,E"))
    assert s.fields["heading_mag"] == 100.0
    assert s.fields["heading_mag_true"] == pytest.approx(102.0)
    [s] = parse(build_sentence("HCHDG,1.0,,,3.0,W"))
    assert s.fields["heading_mag_true"] == pytest.approx(358.0)
    [s] = parse(build_sentence("HCHDG,100.0,,,,"))
    assert "heading_mag_true" not in s.fields


def test_xte_sign_follows_steer_direction() -> None:
    [s] = parse(build_sentence("GPXTE,A,A,0.25,L,N,A"))
    assert s.fields["xte"] == -0.25
    [s] = parse(build_sentence("GPXTE,A,A,0.10,R,N,A"))
    assert s.fields["xte"] == 0.10


def test_simulated_boat_sentences_parse() -> None:
    from logline.sources.simulator import BoatSimOptions, boat_state, sentences

    b = boat_state(1000.0, BoatSimOptions())
    samples = parse("\r\n".join(sentences(RECEIVED, b)))
    fields = {k: v for s in samples for k, v in s.fields.items()}
    assert fields["lat"] == pytest.approx(b.lat, abs=1e-5)
    assert fields["lon"] == pytest.approx(b.lon, abs=1e-5)
    assert fields["sog"] == pytest.approx(b.sog, abs=0.01)
    assert fields["heading"] == pytest.approx(b.heading, abs=0.1)
    assert fields["depth_below_transducer"] == pytest.approx(b.depth, abs=0.1)
    assert fields["wind_angle"] == pytest.approx(b.awa, abs=0.1)
    assert fields["stw"] == pytest.approx(b.stw, abs=0.01)
    assert fields["water_temp"] == pytest.approx(b.water_temp, abs=0.1)
