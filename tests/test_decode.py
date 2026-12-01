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
    """Legacy v1 sample: a 2/3 shrink still loses the v1 seal."""
    w, h = sample.size
    assert sd.decode(sample.resize((w * 2 // 3, h * 2 // 3), Image.LANCZOS)) is None


def test_v2_survives_x_resize_jpeg_and_crop():
    """KOTE-SEAL-v2: survives X feed resizing (1200 px and 900 px JPEG), JPEG q75, and 400 x 300 crops."""
    import struct
    import zlib
    import base58
    import numpy as np
    from scipy.fft import dctn, idctn

    # Minimal pure-v2 embed on a textured 1536 x 1024 test picture (keeps this repo standalone).
    rng = np.random.default_rng(7)
    base = rng.integers(40, 215, (1024, 1536, 3), dtype=np.uint8)
    rgb = base.astype(np.float64)
    y = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    b = sd.B
    h, w = (y.shape[0] // b) * b, (y.shape[1] // b) * b
    c = dctn(y[:h, :w].reshape(h // b, b, w // b, b).transpose(0, 2, 1, 3), axes=(2, 3), norm="ortho")
    c0 = c.copy()
    nby, nbx = c.shape[:2]
    sig_raw = base58.b58decode(SIG)
    cw = np.unpackbits(np.frombuffer(bytes(sd._rs.encode(sig_raw + struct.pack(">I", zlib.crc32(sig_raw)))), np.uint8))
    coded = np.concatenate([cw, sd.PILOT_BITS])
    by, bx = np.mgrid[0:nby, 0:nbx]
    slot_base = ((by % sd.TY) * sd.TX + (bx % sd.TX)) * len(sd.PAIRS)
    for k, (p, q) in enumerate(sd.PAIRS):
        slot = slot_base + k
        t = (coded[sd.PERM[slot]] ^ sd.WHITE[slot]).astype(np.float64) * 2 - 1
        d = c[:, :, p[0], p[1]] - c[:, :, q[0], q[1]]
        need = np.clip(15.0 - t * d, 0, 67.5)
        c[:, :, p[0], p[1]] += t * need / 2
        c[:, :, q[0], q[1]] -= t * need / 2
    dv = idctn(c - c0, axes=(2, 3), norm="ortho").transpose(0, 2, 1, 3).reshape(nby * b, nbx * b)
    rgb[: nby * b, : nbx * b] += dv[..., None]
    sealed = Image.fromarray(np.round(np.clip(rgb, 0, 255)).astype(np.uint8))

    assert sd.decode(sealed) == SIG
    assert sd.decode(_jpeg(sealed, 75)) == SIG
    assert sd.decode(_jpeg(sealed.resize((1200, 800), Image.LANCZOS), 75)) == SIG
    assert sd.decode(_jpeg(sealed.resize((900, 600), Image.LANCZOS), 75)) == SIG
    assert sd.decode(sealed.crop((505, 313, 905, 613))) == SIG


def test_memo_from_saved_transaction():
    tx = json.loads((ROOT / "tests" / "fixtures" / "tx_2A1up7.json").read_text())
    assert tx["slot"] == 475814372
    assert sd.memos(tx) == [MEMO]


@pytest.mark.skipif(os.environ.get("SAGA_LIVE") != "1", reason="set SAGA_LIVE=1 for the mainnet read")
def test_live_mainnet():
    tx = sd.fetch_tx(SIG)
    assert tx["slot"] == 475814372 and sd.memos(tx) == [MEMO]
