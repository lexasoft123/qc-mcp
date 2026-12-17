"""Offline regression tests using XML metadata and independently observed cab values."""
import math
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp import catalog  # noqa: E402


def close(actual, expected):
    assert math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9), (actual, expected)


def rejects(call, message):
    try:
        call()
    except ValueError as exc:
        assert message in str(exc), str(exc)
    else:
        raise AssertionError(f"expected ValueError containing {message!r}")


def test_real_cabinet_clones_have_full_schema_and_distinct_mic_defaults():
    for mid, parent in [(12001, 12000), (12007, 12000), (32001, 32000)]:
        cab, base = catalog.lookup(mid), catalog.lookup(parent)
        assert len(cab["params"]) == len(base["params"]) == 21
        assert cab["params"][16]["name"] == "HPF"
        assert cab["params"][17]["skew"] == "0.3"
        assert "Dynamic 57" in cab["params"][1]["default"]
        assert "Ribbon 160" in cab["params"][9]["default"]
        assert cab["params"][1]["type"] == "string"
        assert base["params"][1]["default"] == ""  # no mutation of the parent
    assert catalog.lookup(12001)["params"][1]["default"] != catalog.lookup(12007)["params"][1]["default"]


def test_cabinet_filters_match_known_normalized_targets():
    # Fixed regression vectors, not just a round trip through the same conversion.
    for mid in [12000, 12001, 12007, 32000, 32001]:
        close(catalog.to_norm(mid, 16, 75), 0.5220792537061181)
        close(catalog.to_norm(mid, 17, 9000), 0.779498518844052)
        close(catalog.to_display(mid, 16, 0.5220792537061181), 75)
        close(catalog.to_display(mid, 17, 0.779498518844052), 9000)


def test_old_bad_writes_decode_to_the_independently_observed_display():
    # The UI screenshot showed 26 Hz / 4206 Hz for the old heuristic's writes:
    # both filters are showAsInteger, so the display is the whole number.
    close(catalog.to_display(12001, 16, 0.27263760255213887), 26.0)
    close(catalog.to_display(12001, 17, 0.6076784759319833), 4206.0)


def test_show_as_integer_params_read_back_as_the_app_shows_them():
    # Transpose (18010) SEMITONES, -12..+12 in 25 steps, showAsInteger. A preset
    # stored 0.43875 ("1/2 DOWN") and 0.301 ("BARRY"); Cortex Control shows -1
    # and -5, the line alone gives -1.47 and -4.78.
    close(catalog.to_display(18010, 3, 0.43875), -1.0)
    close(catalog.to_display(18010, 3, 0.301), -5.0)
    close(catalog.to_norm(18010, 3, -1), 11 / 24)
    # MIX is not showAsInteger: it keeps its fraction.
    close(catalog.to_display(18010, 0, 0.4321), 43.21)


def test_forward_and_nested_clones_merge_partial_overrides_and_append():
    parsed = catalog._parse(b'''<Models><Category id="1" name="Test">
      <Model id="3" name="Grandchild" clones="2">
        <Parameter replaces="0" defaultValue="75"/>
      </Model>
      <Model id="2" name="Child" clones="1">
        <Parameter replaces="0" name="Child frequency"/>
        <Parameter replaces="1" skew=""/>
        <Parameter name="Extra" min="0" max="1"/>
      </Model>
      <Model id="1" name="Base">
        <Parameter name="Frequency" type="float" min="20" max="500" skew="0.3"/>
        <Parameter name="Other" min="0" max="10" skew="0.6"/>
      </Model>
    </Category></Models>''')
    p = parsed[3]["params"]
    assert len(p) == 3 and p[0]["name"] == "Child frequency"
    assert p[0]["min"] == "20" and p[0]["skew"] == "0.3" and p[0]["default"] == "75"
    assert p[1]["skew"] == "" and p[2]["name"] == "Extra"
    assert parsed[1]["params"][0]["name"] == "Frequency"
    assert parsed[1]["params"][1]["skew"] == "0.6"
    parsed[3]["params"][0]["name"] = "Changed"
    assert parsed[2]["params"][0]["name"] == "Child frequency"


def test_missing_parent_cycles_and_invalid_replacements_are_rejected():
    def parse(models):
        return catalog._parse(('<Models><Category id="1" name="Test">' + models + '</Category></Models>').encode())
    rejects(lambda: parse('<Model id="1" clones="99"/>'), "missing clone parent")
    rejects(lambda: parse('<Model id="1" clones="2"/><Model id="2" clones="1"/>'), "cyclic model inheritance")
    rejects(lambda: parse('<Model id="1"><Parameter name="X"/></Model><Model id="2" clones="1"><Parameter replaces="2"/></Model>'), "out of range")


def test_root_replaces_attributes_do_not_change_positional_parameters():
    # IOSettings uses replaces for protocol field numbers, not clone array slots.
    m = catalog._parse(b'<Models><Category id="1" name="Test"><Model id="1"><Parameter name="Input" replaces="101"/></Model></Category></Models>')
    assert len(m[1]["params"]) == 1 and m[1]["params"][0]["name"] == "Input"


def test_missing_skew_is_linear_even_for_a_wide_positive_range():
    close(catalog.to_norm(16011, 1, 12), 0.15789473684210525)
    close(catalog.to_display(16011, 1, 0.15789473684210525), 12)


def test_numeric_and_linear_skews_and_empty_override():
    parsed = catalog._parse(b'''<Models><Category id="1" name="Test"><Model id="1">
      <Parameter min="-10" max="10" skew="2"/>
      <Parameter min="3" max="60" skew="LIN_SKEW"/>
      <Parameter min="3" max="60" skew=""/>
    </Model></Category></Models>''')
    with patch.object(catalog, "_catalog", return_value=parsed):
        close(catalog.to_norm(1, 0, 0), 0.25)
        close(catalog.to_display(1, 0, 0.25), 0)
        close(catalog.to_norm(1, 1, 12), 9 / 57)
        close(catalog.to_norm(1, 2, 12), 9 / 57)


def test_unknown_or_invalid_skew_is_not_guessed():
    for skew in ["LOG_SKEW", "0", "-1", "nan", "inf"]:
        parsed = catalog._parse(f'<Models><Category id="1" name="Test"><Model id="1"><Parameter min="0" max="10" skew="{skew}"/></Model></Category></Models>'.encode())
        with patch.object(catalog, "_catalog", return_value=parsed):
            for convert, value in [(catalog.to_norm, 5), (catalog.to_display, 0.5)]:
                rejects(lambda: convert(1, 0, value), "skew")


def test_endpoints_clamping_and_nonfinite_values():
    for index, lo, hi in [(16, 20, 500), (17, 500, 20000)]:
        close(catalog.to_norm(12001, index, lo), 0)
        close(catalog.to_norm(12001, index, hi), 1)
        close(catalog.to_norm(12001, index, lo - 1), 0)
        close(catalog.to_norm(12001, index, hi + 1), 1)
        close(catalog.to_display(12001, index, -0.1), lo)
        close(catalog.to_display(12001, index, 1.1), hi)
        for value in [float('nan'), float('inf'), float('-inf')]:
            rejects(lambda: catalog.to_norm(12001, index, value), "finite")
            rejects(lambda: catalog.to_display(12001, index, value), "finite")


def test_unresolved_ranges_and_unknown_parameters_preserve_raw_values():
    close(catalog.to_norm(999999, 0, 0.4), 0.4)
    close(catalog.to_display(12001, 999, 0.4), 0.4)
    close(catalog.to_norm(12001, -1, 0.4), 0.4)
    # Symbolic dB endpoints are outside this fix; callers must use raw values.
    close(catalog.to_display(12001, 2, 0.4), 0.4)


if __name__ == "__main__":
    import traceback
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    ok = 0
    for fn in fns:
        try:
            fn(); ok += 1; print(f"PASS {fn.__name__}")
        except Exception:
            print(f"FAIL {fn.__name__}"); traceback.print_exc()
    print(f"\n{ok}/{len(fns)} passed")
    sys.exit(0 if ok == len(fns) else 1)
