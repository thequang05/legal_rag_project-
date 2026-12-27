import os
from pathlib import Path

import pytest


@pytest.fixture
def vietnamese_font():
    paths = (
        os.getenv("VIETLEGAL_TEST_FONT"),
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    )
    for path in paths:
        if path and Path(path).is_file():
            return path
    pytest.skip("Install Arial or DejaVu Sans, or set VIETLEGAL_TEST_FONT to a Vietnamese-capable font.")
