"""Free tests: no network unless SAGA_LIVE=1 (then one read-only mainnet call)."""
import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

import saga_decode as sd

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "fixtures" / "legacy-parchment.png"
SIG = "2A1up7ud4zG5NPkQU1TRPZkZBHnsezKqgbEHU3LBJtykNe1rKoMCC5BeC8MLDuNApEJZRvSXxDM1j3akCLvCfRf5"
CAMPFIRE = "5VyXDm57oePW9KN9fVsQWc2nXzkNU3ueJK1cDoCnWG8QHQsvnX1WBk5aXE18NiDgfoQEviB5D9aLre5Qc2QZf38K"
MEMO = "Knights of Lore — #000\n\nKnights of Lore is an animated epic fantasy saga and $LORE is it's token. Visit www.knightsoflore.com to learn more. "


@pytest.fixture(scope="module")
def sample():
    return Image.open(SAMPLE).convert("RGB")


def _jpeg(img, quality):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return Image.open(io.BytesIO(buf.getvalue()))


def test_sample_png(sample):
    assert sd.decode(sample) == SIG


def test_realignment_of_noisy_screenshot(sample):
    import numpy as np

    w, h = 1536, 783
    image = sample.resize((w, h), Image.LANCZOS)
    shifted = image.transform((w, h), Image.Transform.AFFINE, (1, 0, 1, 0, 1, 1))
    noise = np.random.default_rng(42).normal(0, 18, (h, w, 1))
    picture = Image.fromarray(np.clip(np.asarray(shifted) + noise, 0, 255).astype(np.uint8))
    weighted = []
    sd._fold(sd._luma(picture), 0, 0, weighted_tiles=weighted, soft_scale=2)
    assert sd._try_tile_v2(weighted[0]) is None
    assert sd.decode(picture) == SIG


def test_faint_seal_among_high_contrast_blocks(sample):
    import numpy as np

    image = np.asarray(sample.resize((1536, 783), Image.LANCZOS)).copy()
    image[:] = 96 + image // 4
    rng = np.random.default_rng(42)
    # Replace half the repeated blocks with strong unrelated detail.
    h, w = image.shape[:2]
    blocks = rng.random((h // sd.B + 1, w // sd.B + 1)) < .5
    mask = blocks.repeat(sd.B, 0).repeat(sd.B, 1)[:h, :w]
    image[mask] = rng.integers(0, 256, (mask.sum(), 3), dtype=np.uint8)
    picture = Image.fromarray(image)
    plain, _ = sd._fold(sd._luma(picture), 0, 0)
    assert sd._try_tile_v2(plain) is None
    assert sd.decode(picture) == SIG


@pytest.mark.parametrize("sealed,width", [(True, 1536), (True, 960), (False, 1536)])
def test_video(tmp_path, sample, sealed, width):
    import cv2
    import numpy as np

    path = tmp_path / "single entry.mkv"
    size = (width, 782)
    picture = sample.resize((1536, 782), Image.LANCZOS).crop((0, 0, *size)) if sealed else Image.new("RGB", size)
    frame = cv2.cvtColor(np.asarray(picture), cv2.COLOR_RGB2BGR)
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"FFV1"), 25, size)
    assert writer.isOpened()
    try:
        # Each frame carries only a third of the block columns in every tile.
        columns = np.arange(size[0]) // sd.B % sd.TX % 3
        for i in range(3):
            part = frame.copy()
            part[:, columns != i] = 128
            writer.write(part)
    finally:
        writer.release()
    assert sd.decode_video(path) == (SIG if sealed else None)


@pytest.mark.parametrize("source", ["picture", "file", "drop"])
def test_offline_input(source, sample, monkeypatch, capsys):
    monkeypatch.setattr(sd, "fetch_tx", lambda *args: pytest.fail("unexpected network read"))
    item = sample.copy() if source == "picture" else [str(SAMPLE)]
    monkeypatch.setattr(sd.ImageGrab, "grabclipboard", lambda: item)
    monkeypatch.setattr("builtins.input", lambda prompt: f'"{SAMPLE}"' if source == "drop" else "")
    args = ["--paste"] if source == "picture" else []
    assert sd.main(args + ["--plain", "--no-fetch"]) == 0
    assert SIG in capsys.readouterr().out


@pytest.mark.parametrize("item", [None, [], ["first", "second"]])
def test_invalid_clipboard(monkeypatch, item):
    monkeypatch.setattr(sd.ImageGrab, "grabclipboard", lambda: item)
    assert sd.main(["--paste", "--no-fetch"]) == 2


def test_video_rejects_clipboard_picture(monkeypatch, sample):
    monkeypatch.setattr(sd.ImageGrab, "grabclipboard", sample.copy)
    assert sd.main(["--paste", "--video", "--no-fetch"]) == 2


def test_animated_picture_reports_first_frame(tmp_path, sample, capsys):
    path = tmp_path / "animated.png"
    sample.save(path, save_all=True, append_images=[Image.new("RGB", sample.size)])
    assert sd.main([str(path), "--plain", "--no-fetch"]) == 0
    captured = capsys.readouterr()
    assert SIG in captured.out and "first frame" in captured.err


def test_bad_file(tmp_path):
    path = tmp_path / "bad.mp4"
    path.write_bytes(b"not media")
    assert sd.main([str(path), "--no-fetch"]) == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows network paths")
def test_reject_network_file(monkeypatch):
    share = r"\\server\share\input.png"
    monkeypatch.setattr(os.path, "isfile", lambda path: pytest.fail("unexpected file access"))
    assert sd.main([share, "--no-fetch"]) == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_stop_before_link_target(monkeypatch):
    from types import SimpleNamespace

    def inspect(path):
        assert path != SAMPLE
        return SimpleNamespace(st_reparse_tag=0xA0000003 if path == SAMPLE.parent else 0)

    with monkeypatch.context() as m:
        m.setattr(os, "lstat", inspect)
        with pytest.raises(ValueError, match="junctions"):
            sd._check_local_file(str(SAMPLE))


def test_lookup_failure_keeps_signature(monkeypatch, capsys):
    def offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(sd.urllib.request, "urlopen", offline)
    assert sd.main([str(SAMPLE), "--plain"]) == 2
    captured = capsys.readouterr()
    assert SIG in captured.out and "Solana lookup failed" in captured.err


@pytest.mark.parametrize("flags,expected", [([], 1), (["--hold"], 1), (["--no-hold"], 0)])
def test_shortcut_holds_on_display_error(monkeypatch, capsys, flags, expected):
    def broken_display(args, img):
        raise OSError("damaged picture")

    prompts = []
    monkeypatch.setattr(sd.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sd.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sd, "show_run", broken_display)
    monkeypatch.setattr("builtins.input", prompts.append)
    assert sd.main([str(SAMPLE), "--no-fetch", *flags]) == 2
    assert "damaged picture" in capsys.readouterr().err
    assert prompts == ["Press Enter to close."] * expected


def test_jpeg_75(sample):
    assert sd.decode(_jpeg(sample, 75)) == SIG


def test_sample_x_resize(sample):
    """The v2 sample survives X feed resizing (1200 px and 900 px JPEG q75)."""
    w, h = sample.size
    for max_w in (1200, 900):
        s = max_w / max(w, h)
        resized = sample.resize((int(round(w * s)), int(round(h * s))), Image.LANCZOS)
        assert sd.decode(_jpeg(resized, 75)) == SIG


def test_v2_survives_x_resize_jpeg_and_crop():
    """KOTE-SEAL-v2: survives X feed resizing (1200 px and 900 px JPEG), JPEG q75, and 400 x 300 crops on 1536 px entries."""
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


def test_legacy_v1_fallback():
    """Legacy KOTE-SEAL-v1 pictures (8 x 8 native blocks) still decode via automatic fallback."""
    import struct
    import zlib
    import base58
    import numpy as np
    from scipy.fft import dctn, idctn

    yy, xx = np.mgrid[0:400, 0:640].astype(np.float64)
    base = 128 + 50 * np.sin(xx / 45.0) * np.cos(yy / 35.0) + 18 * np.sin((xx + yy) / 19.0)
    rgb = np.stack([base, base * 0.92 + 8, base * 0.8 + 16], axis=-1)
    y = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    b = sd._V1_B
    h, w = (y.shape[0] // b) * b, (y.shape[1] // b) * b
    c = dctn(y[:h, :w].reshape(h // b, b, w // b, b).transpose(0, 2, 1, 3), axes=(2, 3), norm="ortho")
    c0 = c.copy()
    nby, nbx = c.shape[:2]
    sig_raw = base58.b58decode(SIG)
    coded = np.unpackbits(np.frombuffer(bytes(sd._v1_rs.encode(sig_raw + struct.pack(">I", zlib.crc32(sig_raw)))), np.uint8))
    by, bx = np.mgrid[0:nby, 0:nbx]
    slot_base = ((by % sd.TY) * sd.TX + (bx % sd.TX)) * len(sd._V1_PAIRS)
    for k, (p, q) in enumerate(sd._V1_PAIRS):
        slot = slot_base + k
        t = (coded[sd._V1_PERM[slot]] ^ sd._V1_WHITE[slot]).astype(np.float64) * 2 - 1
        d = c[:, :, p[0], p[1]] - c[:, :, q[0], q[1]]
        need = np.clip(10.0 - t * d, 0, 30.0)
        c[:, :, p[0], p[1]] += t * need / 2
        c[:, :, q[0], q[1]] -= t * need / 2
    dv = idctn(c - c0, axes=(2, 3), norm="ortho").transpose(0, 2, 1, 3).reshape(nby * b, nbx * b)
    rgb[: nby * b, : nbx * b] += dv[..., None]
    sealed = Image.fromarray(np.round(np.clip(rgb, 0, 255)).astype(np.uint8))

    assert sd.decode(sealed) == SIG
    assert sd.decode(_jpeg(sealed, 75)) == SIG
    assert sd.decode(sealed.crop((115, 53, 515, 353))) == SIG


@pytest.mark.parametrize("failed", [None, False, True])
def test_campfire_in_terminal(monkeypatch, capsys, failed):
    monkeypatch.setattr(sd.os, "get_terminal_size", lambda *args: os.terminal_size((116, 42)))
    monkeypatch.setattr(sd.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sd, "_fit_window", lambda: None)
    monkeypatch.setattr(sd, "_term_graphics", lambda: (False, (10, 20)))
    def lookup(sig, rpc):
        assert failed is not None and sig == CAMPFIRE
        tx = json.loads((ROOT / "tests" / "fixtures" / "tx_5VyXDm.json").read_text())
        if failed:
            tx["meta"]["err"] = {"InstructionError": [0, "InvalidArgument"]}
        return tx

    monkeypatch.setattr(sd, "fetch_tx", lookup)
    flags = ["--no-fetch"] if failed is None else []
    assert sd.main([str(ROOT / "sample" / "Campfire.mkv"), "--no-hold", *flags]) == 0
    output = capsys.readouterr().out
    assert ("TRANSACTION FAILED" in output) == (failed is True)
    assert ("TRANSACTION FOUND ON THE LEDGER" in output) == (failed is False)
    for part in ("Campfire.mkv", "FRAMES 25/25", "LOCKED", "0 bytes repaired", "SEAL DECODED", CAMPFIRE):
        assert part in output


def test_memo_from_saved_transaction():
    tx = json.loads((ROOT / "tests" / "fixtures" / "tx_5VyXDm.json").read_text())
    assert tx["slot"] == 483106578
    assert sd.memos(tx) == [MEMO]


@pytest.mark.skipif(os.environ.get("SAGA_LIVE") != "1", reason="set SAGA_LIVE=1 for the mainnet read")
def test_live_mainnet():
    tx = sd.fetch_tx(CAMPFIRE)
    assert tx["slot"] == 483106578 and sd.memos(tx) == [MEMO]
