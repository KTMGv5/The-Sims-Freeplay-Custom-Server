"""Design-system, WCAG 2.1 contrast, elevation & responsive layout tests for Tweak UI v2.2.0."""

from __future__ import annotations

import pytest

_audit = pytest.importorskip("tools.audit_tweak_ui")
parse_theme_tokens = _audit.parse_theme_tokens
run_design_audit = _audit.run_design_audit


def test_tweak_theme_header_has_no_objc_classes() -> None:
    tokens = parse_theme_tokens()
    src = tokens["source"]
    assert "SFP_M3_SURFACE_HEX" in tokens["colors"]
    assert "SFP_M3_PRIMARY_HEX" in tokens["colors"]
    assert "@interface" not in "\n".join(
        ln for ln in src.splitlines() if ln.lstrip().startswith("@")
    )
    assert "@implementation" not in "\n".join(
        ln for ln in src.splitlines() if ln.lstrip().startswith("@")
    )


def test_tweak_material3_contrast_elevation_radii_and_viewports() -> None:
    audit = run_design_audit()
    assert audit["ok"] is True
    assert audit["theme_isolated"] is True
    assert audit["elevation_monotonic"] is True
    assert audit["radii_monotonic"] is True
    assert audit["all_layouts_fit"] is True
    assert audit["min_contrast"] >= 4.5
    assert audit["min_contrast"] > audit["old_worst_contrast"]
    for item in audit["contrast_results"]:
        assert item["ok"] is True, f"Contrast failed for {item['pair']}: {item['ratio']}:1"
    for vp_name, vp in audit["viewports"].items():
        for screen_name, dims in vp.items():
            assert dims["fits"] is True, f"{screen_name} overflows {vp_name}: {dims}"
