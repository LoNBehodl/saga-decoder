"""Free tests: no network unless SAGA_LIVE=1 (then one read-only mainnet call)."""
import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

import saga_decode as sd

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample" / "sagalivesonchain_vortex.png"
SIG = "2A1up7ud4zG5NPkQU1TRPZkZBHnsezKqgbEHU3LBJtykNe1rKoMCC5BeC8MLDuNApEJZRvSXxDM1j3akCLvCfRf5"
MEMO = "Knights of the Ecoverse — #0\n\nThe saga lives onchain."


@pytest.fixture(scope="module")
def sample():
    return Image.open(SAMPLE).convert("RGB")


def _jpeg(img, quality):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return Image.open(io.BytesIO(buf.getvalue()))


def test_sample_png(sample):
    assert sd.decode(sample) == SIG


def test_jpeg_75(sample):
    assert sd.decode(_jpeg(sample, 75)) == SIG


def test_crop(sample):
    w, h = sample.size
    assert sd.decode(sample.crop((w // 3 + 5, h // 3 + 3, w // 3 + 645, h // 3 + 483))) == SIG


def test_shrunk_fails(sample):
    """Documented limit: a resized picture loses the signature."""
    w, h = sample.size
    assert sd.decode(sample.resize((w * 2 // 3, h * 2 // 3), Image.LANCZOS)) is None


def test_memo_from_saved_transaction():
    tx = json.loads((ROOT / "tests" / "fixtures" / "tx_2A1up7.json").read_text())
    assert tx["slot"] == 475814372
    assert sd.memos(tx) == [MEMO]


@pytest.mark.skipif(os.environ.get("SAGA_LIVE") != "1", reason="set SAGA_LIVE=1 for the mainnet read")
def test_live_mainnet():
    tx = sd.fetch_tx(SIG)
    assert tx["slot"] == 475814372 and sd.memos(tx) == [MEMO]
