# File version: 0.3.66
# SPDX-License-Identifier: MIT
"""Validate the browser resource's binding to the paired SDK and reviewed table."""

from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from tools.generate_matrix_layout import generate


def inputs(tmp_path, *, frozen=True, wire_mismatch=False):
    source = tmp_path / "test-table.json"
    wire = tuple(tuple((19 * (y*8 + x)) % 64 for x in range(8)) for y in range(8))
    points = [{"x": x+1, "y": y+1, "wire_index0": index, "rgb_offset0": index*3}
              for y, row in enumerate(wire) for x, index in enumerate(row)]
    status = "frozen" if frozen else "candidate"
    source.write_text(json.dumps({"user_mapping_frozen": frozen, "status": status, "points": points}))
    digest = sha256(source.read_bytes()).hexdigest()
    preview = tuple(tuple((x, y) for x in range(1, 9)) for y in range(8, 0, -1))
    wheel = tmp_path / "test-sdk.whl"
    sdk_wire = (*wire[1:], wire[0]) if wire_mismatch else wire
    table = (f"COORDINATE_SOURCE_SHA256 = {digest!r}\n"
             f"COORDINATE_STATUS = {status!r}\n"
             f"WIRE_PIXEL_BY_YX = {sdk_wire!r}\nPREVIEW_COORDINATES = {preview!r}\n")
    with ZipFile(wheel, "w") as sdk:
        sdk.writestr("emoraos_manager/_led_coordinate_table.py", table)
    return source, wheel


def test_coordinate_resource_uses_sdk_preview_and_all_wire_indices(tmp_path):
    source, wheel = inputs(tmp_path)
    generated = tmp_path / "matrix-layout.js"
    generate(source, wheel, generated)
    lines = generated.read_text().splitlines()
    assert 'export const viewportAxes = {"x": "right", "y": "up"};' in lines
    assert 'export const coordinateTableStatus = "frozen";' in lines
    assert lines.index("  {x:1, y:8, rgbIndex:40},") == lines.index("export const viewportLayout = [") + 1
    assert sum(line.startswith("  {x:") for line in lines) == 64


def test_rejects_unfrozen_input_and_sdk_mismatch(tmp_path):
    generated = tmp_path / "matrix-layout.js"
    source, wheel = inputs(tmp_path, frozen=False)
    with pytest.raises(ValueError, match="signed, complete"):
        generate(source, wheel, generated)
    source, wheel = inputs(tmp_path, wire_mismatch=True)
    with pytest.raises(ValueError, match="wire indices differ"):
        generate(source, wheel, generated)
    source.write_text(source.read_text() + "\n")
    with pytest.raises(ValueError, match="SHA-256"):
        generate(source, wheel, generated)
    assert not generated.exists()
