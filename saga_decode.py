"""Read the Solana signature hidden in a Knights of Lore picture or video, then print its onchain memo.

Read-only: it asks a public mainnet RPC for one transaction. It sends only a read request and never uses a wallet or key.
The decoder reads the Knights of Lore chain_print seal (KOTE-SEAL-v2, with KOTE-SEAL-v1 fallback).
KOTE-SEAL-v2: Tile = 20 x 10 blocks of 12 x 12 px (240 x 120 px) at a canonical longest side of 1536 px.
Each block carries 4 bits in the signs of 4 mid-band DCT coefficient pair differences. Payload: signature (64 B)
+ CRC32 (4 B) + Reed-Solomon 30 parity = 98 B + 2 pilot bytes -> 100 B = 800 bits. Survives X/social resizing
for full-size originals (>= 1024 px), JPEG compression, and 400 x 300 crops on 1536 px originals.

Usage: python saga_decode.py PICTURE [--rpc URL] [--no-fetch] [--plain] [--no-hold]
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import io
import json
import os
import re
import struct
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
import urllib.request
import zlib

import base58
import numpy as np
from PIL import Image, ImageGrab, UnidentifiedImageError
from reedsolo import ReedSolomonError, RSCodec
from rich import box
from rich.console import Group
from rich.padding import Padding
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from scipy.fft import dctn

RPC = "https://api.mainnet-beta.solana.com"
MEMO_PROGRAMS = {"MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVddwnNFTH6"}

# --- KOTE-SEAL-v2 constants ---
B, TX, TY = 12, 20, 10
CANON = 1536
CANON_MIN = 1024
PAIRS = [((3, 1), (1, 3)), ((3, 2), (2, 3)), ((4, 0), (0, 4)), ((4, 1), (1, 4))]
NSYM = 30
PILOT = b"\xa5\x5a"
NBYTES = 64 + 4 + NSYM + len(PILOT)  # 100
NBITS = NBYTES * 8  # 800
CW_BITS = (64 + 4 + NSYM) * 8  # 784
ERASE = (0, 6, 12, 18, 24, 28)
TAU = 9.0
assert NBITS == TX * TY * len(PAIRS)
_rs = RSCodec(NSYM)
_rng = np.random.default_rng(int.from_bytes(hashlib.sha256(b"KOTE-SEAL-v2").digest()[:8], "big"))
BYTE_PERM = _rng.permutation(NBYTES)
PERM = np.concatenate([BYTE_PERM[j] * 8 + np.arange(8) for j in range(NBYTES)])
WHITE = _rng.integers(0, 2, NBITS).astype(np.uint8)
WHITE_BY_BIT = WHITE[np.argsort(PERM)]
PILOT_BITS = np.unpackbits(np.frombuffer(PILOT, np.uint8))
_pilot_slots = np.argsort(PERM)[CW_BITS:]
_pilot_tmpl = np.zeros((TY, TX, len(PAIRS)), np.float64)
_pilot_tmpl.reshape(-1)[_pilot_slots] = (PILOT_BITS ^ WHITE[_pilot_slots]).astype(np.float64) * 2 - 1

# --- Legacy KOTE-SEAL-v1 constants (decode fallback) ---
_V1_B = 8
_V1_PAIRS = [((2, 1), (1, 2)), ((3, 1), (1, 3)), ((2, 2), (3, 0)), ((0, 3), (2, 3))]
_V1_NSYM = 32
_V1_ERASE = (0, 12, 20, 26)
_v1_rs = RSCodec(_V1_NSYM)
_v1_rng = np.random.default_rng(int.from_bytes(hashlib.sha256(b"KOTE-SEAL-v1").digest()[:8], "big"))
_V1_PERM = _v1_rng.permutation(NBITS)
_V1_WHITE = _v1_rng.integers(0, 2, NBITS).astype(np.uint8)
_V1_WHITE_BY_BIT = _V1_WHITE[np.argsort(_V1_PERM)]


def _luma(img):
    a = np.asarray(img.convert("RGB"), np.float64)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


def _blocks(y, b=B):
    h, w = (y.shape[0] // b) * b, (y.shape[1] // b) * b
    return dctn(y[:h, :w].reshape(h // b, b, w // b, b).transpose(0, 2, 1, 3), axes=(2, 3), norm="ortho")


def _fold(y, oy, ox, b=B, pairs=PAIRS, tau=TAU, *, weighted_tiles=None, soft_scale=1, regions=None):
    c = _blocks(y[oy:, ox:], b)
    nby, nbx = c.shape[:2]
    differences = np.stack([c[:, :, p[0], p[1]] - c[:, :, q[0], q[1]] for p, q in pairs], axis=-1)
    s = np.tanh(differences / tau)
    f = np.zeros((TY, TX, len(pairs)))
    by, bx = np.mgrid[0:nby, 0:nbx]
    np.add.at(f, (by % TY, bx % TX), s)
    if weighted_tiles is not None:
        # Strong picture edges can overwhelm a faint fixed seal. Discount
        # blocks with high contrast, excluding their average brightness.
        c[:, :, 0, 0] = 0
        contrast = np.linalg.norm(c, axis=(2, 3))
        weighted = np.zeros_like(f)
        votes = s if soft_scale == 1 else np.tanh(differences / (soft_scale * tau))
        votes = votes / (tau + contrast[..., None])
        np.add.at(weighted, (by % TY, bx % TX), votes)
        if regions is not None:
            regions[oy, ox] = votes
        weighted_tiles.append(weighted)
    return f, nby * nbx


def _try_tile_v2(f, watch=None, top_phases=16):
    scores = []
    for py in range(TY):
        for px in range(TX):
            rf = np.roll(f, (py, px), axis=(0, 1))
            scores.append((float((rf * _pilot_tmpl).sum()), rf))
    scores.sort(key=lambda t: -t[0])
    for _, rf in scores[:top_phases]:
        soft = np.empty(NBITS)
        soft[PERM] = rf.reshape(-1)
        soft_cw = soft[:CW_BITS]
        cw = bytes(np.packbits((soft_cw > 0).astype(np.uint8) ^ WHITE_BY_BIT[:CW_BITS]))
        order = np.argsort(np.abs(soft_cw).reshape(-1, 8).min(axis=1))
        for ne in ERASE:
            try:
                body = _rs.decode(cw, erase_pos=[int(i) for i in order[:ne]] or None)[0]
            except ReedSolomonError:
                continue
            sig, crc = bytes(body[:64]), bytes(body[64:68])
            if struct.unpack(">I", crc)[0] == zlib.crc32(sig):
                if watch:
                    fixed = sum(x != y for x, y in zip(cw, _rs.encode(bytes(body))))
                    watch("found", rf, fixed)
                return base58.b58encode(sig).decode()
    return None


def _target_sizes(w, h):
    m = max(w, h)
    targets = []
    if m == CANON or m < CANON_MIN:
        targets.append((w, h))
    if m != CANON:
        s = CANON / m
        targets.append((max(1, int(round(w * s))), max(1, int(round(h * s)))))
    return targets


def _realigned_tile(img, size, regions, total):
    """Estimate a small zoom and translation from agreement between repeated tiles."""
    import cv2

    center = regions[0, 0]
    h, w = center.shape[:2]
    if h < TY * 2 or w < TX * 2:
        return None
    # Compare each block only with the other copies of its seal bits.
    y, x = np.mgrid[1:h-1, 1:w-1]
    ref = total[y % TY, x % TX] - center[y, x]
    def agreement(dy, dx):
        # A -1 pixel offset is the previous block sampled at B - 1.
        local = regions[dy % B, dx % B][y + dy // B, x + dx // B]
        return (ref * local).sum(axis=-1)

    # Fit the peak of the local agreement curves. Each displacement is
    # zoom * block position + translation along the corresponding axis.
    mid = agreement(0, 0)
    normal, rhs = np.zeros((3, 3)), np.zeros(3)
    for axis, pos in enumerate((y, x)):
        dy, dx = 1 - axis, axis
        lo, hi = agreement(-dy, -dx), agreement(dy, dx)
        basis = np.zeros((pos.size, 3))
        basis[:, 0] = (pos.ravel() + .5) * B
        basis[:, axis + 1] = 1
        normal += basis.T @ ((2 * mid - lo - hi).reshape(-1, 1) * basis)
        rhs += basis.T @ ((hi - lo).ravel() / 2)
    if np.linalg.eigvalsh(normal)[0] <= 0:
        return None
    zoom, dy, dx = np.linalg.solve(normal, rhs)
    if max(abs(dx), abs(dy), abs(dx + zoom * size[0]), abs(dy + zoom * size[1])) > B / 2:
        return None
    sx, sy = img.width / size[0], img.height / size[1]
    ax, ay = sx * (1 + zoom), sy * (1 + zoom)
    matrix = np.float32([[ax, 0, sx * dx + (ax - 1) / 2], [0, ay, sy * dy + (ay - 1) / 2]])
    aligned = cv2.warpAffine(_luma(img).astype(np.float32), matrix, size,
                             flags=cv2.WARP_INVERSE_MAP | cv2.INTER_LANCZOS4,
                             borderMode=cv2.BORDER_REFLECT)
    tiles = []
    _fold(aligned, 0, 0, weighted_tiles=tiles, soft_scale=2)
    return tiles[0]


def _decode_v2(img: Image.Image, top=4, watch=None) -> str | None:
    w, h = img.size
    m = max(w, h)
    targets = _target_sizes(w, h)
    small_offs = [(0, 0), (0, 1), (1, 0), (B - 1, 0), (0, B - 1)]
    step, total = 0, len(targets) * len(small_offs)
    for tw, th in targets:
        im = img if (tw, th) == (w, h) else img.convert("RGB").resize((tw, th), Image.LANCZOS)
        y = _luma(im)
        if y.shape[0] < TY * B or y.shape[1] < TX * B:
            continue
        cands, weighted, regions = [], [], {}
        for oy, ox in small_offs:
            if y.shape[0] - oy < TY * B or y.shape[1] - ox < TX * B:
                continue
            # A single compressed picture lacks temporal averaging. Let stronger
            # votes retain more of their magnitude before saturation.
            f, n = _fold(y, oy, ox, weighted_tiles=weighted, soft_scale=2, regions=regions)
            step += 1
            if watch:
                watch("fold", step, total, f)
            cands.append((np.abs(f).mean() / max(1, n) ** 0.5, f))
        cands.sort(key=lambda t: -t[0])
        for idx, (_, f) in enumerate(cands[:3]):
            sig = _try_tile_v2(f, watch=watch, top_phases=TY * TX if idx == 0 and m < CANON_MIN else 16)
            if sig:
                return sig
        for f in sorted(weighted, key=np.linalg.norm, reverse=True):
            if sig := _try_tile_v2(f, watch=watch):
                return sig
        aligned = _realigned_tile(img, (tw, th), regions, weighted[0])
        if aligned is not None and (sig := _try_tile_v2(aligned, watch=watch)):
            return sig
    if m <= CANON:
        y = _luma(img)
        if y.shape[0] >= TY * B + B and y.shape[1] >= TX * B + B:
            coarse = []
            step, total = 0, (B // 2) ** 2 + 24
            for oy in range(0, B, 2):
                for ox in range(0, B, 2):
                    f, n = _fold(y, oy, ox)
                    step += 1
                    if watch:
                        watch("fold", step, total, f)
                    coarse.append((np.abs(f).mean() / max(1, n) ** 0.5, oy, ox, f))
            coarse.sort(key=lambda t: -t[0])
            seen = {(oy, ox): (sc, f) for sc, oy, ox, f in coarse}
            for _, cy, cx, _ in coarse[:6]:
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        oy, ox = (cy + dy) % B, (cx + dx) % B
                        if (oy, ox) not in seen:
                            f, n = _fold(y, oy, ox)
                            step += 1
                            if watch:
                                watch("fold", step, max(total, step), f)
                            seen[(oy, ox)] = (np.abs(f).mean() / max(1, n) ** 0.5, f)
            all_cands = sorted([(sc, f) for sc, f in seen.values()], key=lambda t: -t[0])
            for idx, (_, f) in enumerate(all_cands[:top]):
                sig = _try_tile_v2(f, watch=watch, top_phases=TY * TX if idx == 0 else 16)
                if sig:
                    return sig
    return None


def _decode_v1(img: Image.Image, top=4, watch=None) -> str | None:
    y = _luma(img)
    if y.shape[0] < TY * _V1_B + _V1_B or y.shape[1] < TX * _V1_B + _V1_B:
        return None
    cands = []
    for oy in range(_V1_B):
        for ox in range(_V1_B):
            f, n = _fold(y, oy, ox, b=_V1_B, pairs=_V1_PAIRS, tau=6.0)
            cands.append((np.abs(f).mean() / max(1, n) ** 0.5, oy, ox, f))
            if watch:
                watch("fold", len(cands), 64, f)
    cands.sort(key=lambda t: -t[0])
    for _, oy, ox, f in cands[:top]:
        for py in range(TY):
            for px in range(TX):
                soft = np.empty(NBITS)
                soft[_V1_PERM] = np.roll(f, (py, px), axis=(0, 1)).reshape(-1)
                cw = bytes(np.packbits((soft > 0).astype(np.uint8) ^ _V1_WHITE_BY_BIT))
                order = np.argsort(np.abs(soft).reshape(-1, 8).min(axis=1))
                for ne in _V1_ERASE:
                    try:
                        body = _v1_rs.decode(cw, erase_pos=[int(i) for i in order[:ne]] or None)[0]
                    except ReedSolomonError:
                        continue
                    sig, crc = bytes(body[:64]), bytes(body[64:68])
                    if struct.unpack(">I", crc)[0] == zlib.crc32(sig):
                        if watch:
                            fixed = sum(x != y for x, y in zip(cw, _v1_rs.encode(bytes(body))))
                            watch("found", np.roll(f, (py, px), axis=(0, 1)), fixed)
                        return base58.b58encode(sig).decode()
    return None


def decode(img: Image.Image, top=4, watch=None) -> str | None:
    """The signature sealed in a picture (KOTE-SEAL-v2, resized/cropped/JPEG, or legacy v1), or None.

    watch, if given, sees the real work: watch("fold", i, total, f) for each alignment check and
    watch("found", f, repaired) with the winning tile and the number of bytes Reed-Solomon repaired."""
    return _decode_v2(img, top=top, watch=watch) or _decode_v1(img, top=top, watch=watch)


def decode_video(path, watch=None):
    """Pool aligned v2 votes from one uncropped, single-entry clip."""
    import cv2

    # Only hand local MP4 or Matroska containers to the video backend.
    with open(path, "rb") as stream:
        header = stream.read(12)
    if header[4:8] != b"ftyp" and not header.startswith(b"\x1a\x45\xdf\xa3"):
        raise ValueError("Choose a picture or a single-entry MP4 or MKV file.")
    video = cv2.VideoCapture(os.fspath(path), cv2.CAP_FFMPEG)
    try:
        count = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        if not video.isOpened() or count < 1:
            raise ValueError("Cannot read video or determine frame count.")
        votes = {}
        index = -1
        targets = np.linspace(0, count - 1, min(25, count), dtype=int)
        for step, target in enumerate(targets, 1):
            while index < target:
                if not video.grab():
                    raise ValueError("Video ended before the reported frame count.")
                index += 1
            ok, frame = video.retrieve()
            if not ok:
                raise ValueError("Cannot read video frame.")
            image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            if not votes:
                dimensions = image.size
                votes = {size: ([], []) for size in _target_sizes(*dimensions)}
            if image.size != dimensions:
                raise ValueError("Video dimensions changed within the clip.")
            for size, (tiles, weighted) in votes.items():
                y = _luma(image.resize(size, Image.LANCZOS))
                tiles.append(_fold(y, 0, 0, weighted_tiles=weighted)[0])
            if watch:
                watch("frame", step, len(targets), image, np.mean(next(iter(votes.values()))[0], axis=0))
        for tiles, weighted in votes.values():
            if sig := _try_tile_v2(np.mean(tiles, axis=0), watch=watch):
                return sig
            # Compression can erase the signal in most frames. Pool the five
            # strongest repeated patterns and require the same checksum.
            strongest = sorted(weighted, key=np.linalg.norm, reverse=True)[:5]
            if sig := _try_tile_v2(np.mean(strongest, axis=0), watch=watch):
                return sig
        return None
    finally:
        video.release()


class LookupFailed(Exception):
    """A signature was recovered but the Solana transaction could not be read."""


def fetch_tx(sig: str, rpc: str = RPC) -> dict | None:
    """One read-only getTransaction call. None if the RPC does not know the signature."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "getTransaction",
            "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "commitment": "finalized"}]}
    try:
        req = urllib.request.Request(rpc, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            reply = json.load(r)
        if "error" in reply:
            raise LookupFailed(f"RPC error: {reply['error']}")
        return reply["result"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LookupFailed(str(exc)) from exc


def memos(tx: dict) -> list[str]:
    msg = tx["transaction"]["message"]
    inner = [i for g in (tx.get("meta") or {}).get("innerInstructions") or [] for i in g["instructions"]]
    return [i["parsed"] for i in msg["instructions"] + inner
            if i.get("programId") in MEMO_PROGRAMS and isinstance(i.get("parsed"), str)]


# --- the show: a live view of the real decode, for a terminal that speaks truecolor ---

GOLD, EMBER, BONE, DIM, FAINT, GREEN = "#d9a84e", "#c4553b", "#ece3cf", "#7a705f", "#3a352d", "#9bd98f"
RUNES = "ᚠᚢᚦᚨᚱᚲᚷᚹᚺᚾᛁᛃᛇᛈᛉᛊᛏᛒᛖᛗᛚᛜᛞᛟ"
FPS = 15


def _out(s):
    sys.stdout.write(s)
    sys.stdout.flush()


def _fit_window(want_cols: int = 116, want_lines: int = 38):
    """Grow a small terminal to a balanced half-screen window so every panel fits without scrolling."""
    try:
        sz = os.get_terminal_size()
    except OSError:
        return
    if sz.columns >= want_cols - 4 and sz.lines >= want_lines - 2:
        return
    cols, lines = max(sz.columns, want_cols), max(sz.lines, want_lines)
    if os.name == "nt" and not os.environ.get("WT_SESSION"):
        try:
            k32 = ctypes.windll.kernel32
            h = k32.GetStdHandle(-11)
            class _COORD(ctypes.Structure):
                _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]
            class _RECT(ctypes.Structure):
                _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short), ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]
            class _INFO(ctypes.Structure):
                _fields_ = [("dwSize", _COORD), ("dwCursorPosition", _COORD), ("wAttributes", ctypes.c_ushort),
                            ("srWindow", _RECT), ("dwMaximumWindowSize", _COORD)]
            info = _INFO()
            if k32.GetConsoleScreenBufferInfo(h, ctypes.byref(info)):
                cols = min(cols, info.dwMaximumWindowSize.X)
                lines = min(lines, info.dwMaximumWindowSize.Y)
                k32.SetConsoleScreenBufferSize(h, _COORD(max(info.dwSize.X, cols), max(info.dwSize.Y, lines)))
                rect = _RECT(0, 0, cols - 1, lines - 1)
                k32.SetConsoleWindowInfo(h, True, ctypes.byref(rect))
                return
        except Exception:
            pass
    _out(f"\x1b[8;{lines};{cols}t")
    time.sleep(0.05)


def _term_graphics() -> tuple[bool, tuple[int, int]]:
    """Ask the terminal (DA1 + CSI 16 t) whether it draws Sixel and its cell size in pixels."""
    has_sixel = bool(os.environ.get("WT_SESSION"))
    cell = (10, 20)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return has_sixel, cell
    buf = ""
    try:
        if os.name == "nt":
            import msvcrt
            k32 = ctypes.windll.kernel32
            hi, ho = k32.GetStdHandle(-10), k32.GetStdHandle(-11)
            mi, mo = ctypes.c_uint32(), ctypes.c_uint32()
            if k32.GetConsoleMode(hi, ctypes.byref(mi)) and k32.GetConsoleMode(ho, ctypes.byref(mo)):
                try:
                    k32.SetConsoleMode(ho, mo.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
                    k32.SetConsoleMode(hi, (mi.value | 0x0200) & ~0x0006)  # VT input, no echo/line mode
                    _out("\x1b[c\x1b[16t")
                    end = time.monotonic() + 0.15
                    while time.monotonic() < end:
                        while msvcrt.kbhit():
                            buf += msvcrt.getwch()
                        if "c" in buf and "t" in buf:
                            break
                        time.sleep(0.005)
                finally:
                    k32.SetConsoleMode(hi, mi.value)
                    k32.SetConsoleMode(ho, mo.value)
        else:
            import select
            import termios
            fd = sys.stdin.fileno()
            old = termios.tcgetattr(fd)
            try:
                raw = termios.tcgetattr(fd)
                raw[3] &= ~(termios.ECHO | termios.ICANON)
                termios.tcsetattr(fd, termios.TCSANOW, raw)
                _out("\x1b[c\x1b[16t")
                end = time.monotonic() + 0.15
                while time.monotonic() < end:
                    r, _, _ = select.select([fd], [], [], max(0.0, end - time.monotonic()))
                    if not r:
                        break
                    buf += os.read(fd, 256).decode("latin1", errors="ignore")
                    if "c" in buf and "t" in buf:
                        break
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, old)
    except Exception:
        return has_sixel, cell
    if m := re.search(r"\x1b\[\?([\d;]+)c", buf):
        has_sixel = "4" in m.group(1).split(";")
    if m := re.search(r"\x1b\[6;(\d+);(\d+)t", buf):
        ch, cw = int(m.group(1)), int(m.group(2))
        if 4 <= cw <= 40 and 8 <= ch <= 80:
            cell = (cw, ch)
    return has_sixel, cell


def _sixel(img: Image.Image) -> str:
    """The picture as an opaque sixel image."""
    q = img.convert("RGB").quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    a = np.asarray(q)
    h, w = a.shape
    pal = np.array(q.getpalette()[: 3 * (int(a.max()) + 1)]).reshape(-1, 3) * 100 // 255
    out = [f'\x1bP0;0q"1;1;{w};{h}'] + [f"#{i};2;{r};{g};{b}" for i, (r, g, b) in enumerate(pal)]
    cols = np.arange(w)
    for y0 in range(0, h, 6):
        bits = np.zeros((len(pal), w), np.uint8)
        for k, row in enumerate(a[y0:y0 + 6]):
            bits[row, cols] |= 1 << k
        for c in np.nonzero(bits.any(axis=1))[0]:
            s = (bits[c] + 63).tobytes().decode()
            out.append(f"#{c}" + re.sub(r"(.)\1{3,}", lambda m: f"!{len(m.group(0))}{m.group(1)}", s) + "$")
        out.append("-")
    return "".join(out) + "\x1b\\"


class Show:
    def __init__(self, path, img, sixel=False, cell=(10, 20)):
        from rich.console import Console
        self.con = Console(file=io.StringIO(), color_system="truecolor", force_terminal=True, legacy_windows=False,
                           highlight=False)
        sz = os.get_terminal_size()
        self.cols, self.lines = sz.columns, sz.lines
        self.con.height = self.lines
        self.compact = self.lines < 44
        self.img, self.name = img, os.path.basename(os.path.realpath(path))  # realpath: long name, not THE_SA~1.PNG
        self.sixel, self.cell = sixel, cell
        # Size picture and tile dynamically so every element fits balanced in half-screen or fullscreen windows.
        self.th = 15 if self.lines >= 42 else (14 if self.lines >= 36 else 12)
        self.video = img is None
        self.preview = self.middle = None
        if img is not None:
            self.picture(img)
        self.t0 = time.monotonic()
        self.found = False
        self.folds, self.total, self.tile, self.fixed = 0, 10, None, None
        self.row = self.th + (6 if self.compact else 8)

    def picture(self, img):
        self.img = img
        tile_w = TX * 2
        gap = 4 if self.cols >= 96 else 2
        max_tw = min(60, max(26, self.cols - tile_w - gap - 4))
        cw, ch = self.cell
        want_tw = int(round(self.th * (ch / max(1, cw)) * (img.size[0] / max(1, img.size[1]))))
        self.tw = max(24, min(max_tw, want_tw))
        block_w = self.tw + gap + tile_w
        pic_col = max(2, (self.cols - block_w) // 2 + 1)
        pic_row = 5 if self.compact else 6
        self.pic = (pic_row, pic_col)
        self.tile_pos = (pic_row, pic_col + self.tw + gap)
        self.px = np.asarray(img.convert("RGB").resize((self.tw, self.th * 2), Image.LANCZOS), np.float64)
        self.grey = (self.px @ [0.299, 0.587, 0.114])[..., None] * [0.62, 0.52, 0.36]  # engraving tone

    def put(self, row, col, renderable, width, clear=True):
        """Draw a renderable at a screen position, clearing only its own width. Returns its height."""
        self.con.file, self.con.width = io.StringIO(), max(1, width)
        self.con.print(renderable, end="")
        lines = self.con.file.getvalue().split("\n")
        erase = f"\x1b[{width}X" if clear else ""
        _out("".join(f"\x1b[{row + i};{col}H{erase}{line}" for i, line in enumerate(lines)))
        return len(lines)

    def log(self, renderable):
        self.row += self.put(self.row, 1, renderable, self.cols)

    def _halfblocks(self, rgb):
        img = np.clip(rgb, 0, 255).astype(int)
        out = Text()
        for r in range(self.th):
            for c in range(self.tw):
                (a, b, cc), (d, e, f) = img[2 * r, c], img[2 * r + 1, c]
                out.append("▀", style=f"#{a:02x}{b:02x}{cc:02x} on #{d:02x}{e:02x}{f:02x}")
            out.append("\n")
        out.rstrip()
        return out

    def _picture(self, now):
        t = now - self.t0
        img = self.grey * min(1.0, t / 0.8)  # fade in
        if self.folds and not self.found:  # gold scan band while the decoder searches
            row = (t * 22) % (self.th * 2 + 8) - 4
            band = np.clip(1 - np.abs(np.arange(self.th * 2) - row) / 3, 0, 1)[:, None, None]
            img = img + band * np.array([90, 62, 18])
        return self._halfblocks(img)

    def _tile(self):
        grid = Text()
        if self.tile is None:
            for r in range(TY):
                grid.append("· " * TX + "\n", style=FAINT)
        else:
            conf = np.abs(self.tile).mean(axis=2)
            conf = conf / (conf.max() or 1)
            for r in range(TY):
                for c in range(TX):
                    nib = int("".join("1" if v > 0 else "0" for v in self.tile[r, c]), 2)
                    k = conf[r, c]
                    style = (GREEN if k > 0.25 else DIM) if self.found else (GOLD if k > 0.55 else DIM if k > 0.25 else FAINT)
                    grid.append(f"{nib:X} ", style=style)
                grid.append("\n")
        grid.rstrip()
        title = "TILE PREVIEW" if self.video and not self.found else "THE SEAL TILE"
        cap = Text(title + "  ", style=f"bold {BONE}").append("one hex digit per block", style=DIM)
        if self.found:
            state = Text("LOCKED  ", style=f"bold {GREEN}").append(f"{self.fixed} bytes repaired", style=DIM)
        else:
            bar = min(20, int(self.folds / max(1, self.total) * 20))
            label = "FRAMES" if self.video else "ALIGNMENT"
            state = Text(f"{label} {self.folds:2d}/{self.total:<2d} ", style=GOLD)
            state.append("▰" * bar, style=GOLD).append("▱" * (20 - bar), style=FAINT)
        return Group(cap, grid, state) if self.th <= 12 else Group(cap, Text(""), grid, Text(""), state)

    def header(self):
        head = Table.grid(expand=True)
        head.add_column()
        head.add_column(justify="right")
        head.add_row(Text("SAGA DECODER", style=f"bold {GOLD}"), Text("Knights of Lore · $LORE", style=DIM))
        head.add_row(Text("Reads the hidden seal in a video." if self.video else "Reads the hidden seal in a picture.", style=BONE),
                     Text(f"{self.name} · {self.img.size[0]}×{self.img.size[1]}", style=DIM))
        self.put(1, 1, Panel(head, box=box.DOUBLE, border_style=GOLD, padding=(0, 2)), self.cols)

    def frame(self, live=None):
        if self.preview is not None and self.preview is not self.img:
            first = self.img is None
            self.picture(self.preview)
            if first:
                self.header()
        if not self.found and self.img is not None:
            self.put(*self.pic, self._picture(time.monotonic()), self.tw, clear=False)  # it fills its own area
            self.put(*self.tile_pos, self._tile(), self.cols - self.tile_pos[1])
        if live is not None:
            self.put(self.row, 1, live, self.cols)

    def wait(self, job, live_fn):
        """Animate until the background job finishes; live_fn(i) gives the live stage line."""
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(job)
            i = 0
            while not result.done():
                self.frame(live_fn(i))
                time.sleep(1 / FPS)
                i += 1
            return result.result()

    def pause(self, seconds, live=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.frame(live)
            time.sleep(1 / FPS)

    def resolve(self):
        """Pixelated to sharp: the decoded picture comes into focus."""
        self.put(*self.tile_pos, self._tile(), self.cols - self.tile_pos[1])
        if not self.sixel:  # no sixel: animate half-block unpixelation from chunky sepia to full colour
            steps = (10, 6, 4, 2, 1)
            for idx, b in enumerate(steps):
                t = time.monotonic()
                alpha = (idx + 1) / len(steps)
                rgb = self.grey * (1.0 - alpha) + self.px * alpha
                if b > 1:
                    im = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))
                    im = im.resize((max(1, self.tw // b), max(1, (self.th * 2) // b)), Image.BOX).resize((self.tw, self.th * 2), Image.NEAREST)
                    rgb = np.asarray(im, np.float64)
                self.put(*self.pic, self._halfblocks(rgb), self.tw, clear=False)
                time.sleep(max(0.0, 0.14 - (time.monotonic() - t)))
            return
        # Clear half-block glyphs under the picture before drawing opaque sixel frames at exact terminal cell size.
        _out("".join(f"\x1b[{self.pic[0] + r};{self.pic[1]}H{' ' * self.tw}" for r in range(self.th)))
        cw, ch = self.cell
        w, h = self.tw * cw, self.th * ch
        base = self.img.convert("RGB").resize((w, h), Image.LANCZOS)
        base_a = np.asarray(base, np.float64)
        sepia_a = (base_a @ [0.299, 0.587, 0.114])[..., None] * [0.62, 0.52, 0.36]
        steps = (32, 22, 14, 9, 6, 4, 2, 1)
        for idx, b in enumerate(steps):
            t = time.monotonic()
            alpha = min(1.0, (idx + 1) / 4)
            src = base if alpha >= 1.0 else Image.fromarray(np.clip(sepia_a * (1.0 - alpha) + base_a * alpha, 0, 255).astype(np.uint8))
            frame = src if b == 1 else src.resize((max(1, w // b), max(1, h // b)), Image.BOX).resize((w, h), Image.NEAREST)
            _out(f"\x1b[{self.pic[0]};{self.pic[1]}H" + _sixel(frame))
            time.sleep(max(0.0, 0.13 - (time.monotonic() - t)))


def stage(text, detail="", done=False, spin=0, color=GOLD):
    t = Text("  ")
    t.append("✓ " if done else "◆⬥◇⬥"[spin % 4] + " ", style=GREEN if done else color)
    t.append(text, style=f"bold {BONE if done else color}")
    if detail:
        t.append("   " + detail, style=DIM)
    return t


def memo_panel(text, compact=False):
    pad = (0, 4) if compact else (1, 4)
    return Padding(Panel(Text(text, style=f"bold {BONE}", justify="center"), box=box.DOUBLE, border_style=GOLD,
                         title=Text(" THE MEMO ONCHAIN ", style=f"bold {GOLD}"), padding=pad, style="on #1d1810"),
                   (0, 2))


def show_run(a, img) -> int:
    if os.name == "nt":
        os.system("")  # turn on escape codes in the old Windows console
    _fit_window()
    sixel, cell = _term_graphics()
    s = Show(a.picture, img, sixel=sixel, cell=cell)
    _out("\x1b[?25l\x1b[2J")
    try:
        return _show(a, s, img)
    finally:
        _out(f"\x1b[{min(s.lines, s.row + 1)};1H\x1b[?25h")


def _show(a, s, img) -> int:
    if not s.video:
        s.header()
        s.pause(0.8)

    def watch(kind, *args):
        if kind == "frame":
            s.folds, s.total, s.preview, s.tile = args
            if s.folds == s.total // 2 + 1:
                s.middle = s.preview
        elif kind == "fold":
            s.folds, s.total, s.tile = args
        else:
            s.tile, s.fixed = args
    t_scan = time.monotonic()
    live_scan = lambda i: stage("READING PIXELS FOR THE SEAL", "12x12 pixel blocks, 4 bits each", spin=i // 3)
    if s.video:
        sig = s.wait(lambda: decode_video(a.picture, watch=watch), live_scan)
        s.preview = s.middle
        s.frame()
    else:
        sig = s.wait(lambda: decode(img, watch=watch), live_scan)
    if sig is not None and (rem := 0.9 - (time.monotonic() - t_scan)) > 0:
        s.pause(rem, live_scan(0))  # let the cypherpunk scan sweep before snapping into focus
    if sig is None:
        s.log(stage("NO SEAL HERE. HEAVY COMPRESSION OR CROPPING CAN ERASE IT.", color=EMBER))
        return hold(s, a, 1)
    s.found = True  # aligned and checksum passed: only now does the picture come into focus
    s.resolve()
    s.log(stage("SEAL FOUND: SOLANA SIGNATURE", done=True))
    rng, t0 = np.random.default_rng(), time.monotonic()
    while (k := int((time.monotonic() - t0) / 1.1 * len(sig))) < len(sig):  # runes resolve into the signature
        noise = "".join(RUNES[j] for j in rng.integers(0, len(RUNES), len(sig) - k))
        s.frame(Text("    ").append(sig[:k], style=f"bold {GOLD}").append(noise, style=DIM))
        time.sleep(1 / 30)
    s.log(Text("    ").append(sig, style=f"bold {GOLD}"))
    if not s.compact:
        s.row += 1
    tight = s.lines <= 32
    for flash in range(8):  # the success banner flashes in, then settles
        hot = flash < 4 and flash % 2 == 0
        banner = Text("  ✓  SEAL DECODED  ", style=f"bold {'#14110c on ' + GREEN if hot else GREEN}")
        banner.append("   checksum passed · error correction passed", style=BONE if hot else DIM)
        box_view = banner if tight else Panel(banner, box=box.HEAVY, border_style=GREEN)
        s.frame(box_view)
        time.sleep(0.07)
    s.log(box_view)
    s.pause(0.6)
    if a.no_fetch:
        return hold(s, a, 0)

    tx = s.wait(lambda: fetch_tx(sig, a.rpc),
                lambda i: stage("CONSULTING THE LEDGER: SOLANA MAINNET", a.rpc.split("//")[-1], spin=i // 3))
    if tx is None:
        s.log(stage("THE LEDGER HAS NO SUCH TRANSACTION.", color=EMBER))
        return hold(s, a, 2)
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(tx["blockTime"])) if tx.get("blockTime") else ""
    failed = (tx.get("meta") or {}).get("err") is not None
    status = "TRANSACTION FAILED" if failed else "TRANSACTION FOUND ON THE LEDGER"
    s.log(stage(status, f"slot {tx['slot']:,} · {when}", done=not failed, color=EMBER))
    if not s.compact:
        s.row += 1
    found = memos(tx)
    text = "\n".join(found) if found else "(this transaction has no memo)"
    t0 = time.monotonic()
    while (k := int((time.monotonic() - t0) / 1.6 * len(text))) < len(text):
        s.frame(memo_panel(text[:k] + "▌", compact=s.compact))
        time.sleep(1 / 30)
    s.log(memo_panel(text, compact=s.compact))
    if s.compact and not a.no_hold:
        s.log(Text(f"explorer.solana.com/tx/{sig}   ·   press Enter to close", style=DIM, justify="center"))
        return hold(s, a, 0 if found else 3, footer=False)
    s.log(Text(f"explorer.solana.com/tx/{sig}", style=DIM, justify="center"))
    return hold(s, a, 0 if found else 3)


def hold(s, a, code, footer=True):
    if not a.no_hold:
        if footer and s is not None:
            if not s.compact:
                s.row += 1
            s.log(Text("press Enter to close", style=DIM, justify="center"))
        try:
            input("" if s is not None else "Press Enter to close.")
        except (EOFError, KeyboardInterrupt):
            pass
    return code


def _check_local_file(path):
    if os.name == "nt":
        drive = os.path.splitdrive(path)[0]
        if drive.startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4:
            raise ValueError("Copy the file to a local drive first.")
        # Inspect each component before opening its children. Resolving a
        # junction or symlink first could already contact a remote share.
        file = Path(path)
        for part in (*reversed(file.parents), file):
            if getattr(os.lstat(part), "st_reparse_tag", 0) & 0x20000000:  # name surrogate
                raise ValueError("Open the local file directly, outside links and junctions.")
    if not os.path.isfile(path):
        raise ValueError("Choose one local file.")


def read_input(a):
    if not a.picture and not a.paste:
        a.picture = input("Drop one file here and press Enter, or press Enter for the clipboard.\n> ").strip().strip('"')
    if not a.picture:
        item = ImageGrab.grabclipboard()
        if isinstance(item, Image.Image):
            if a.video:
                item.close()
                raise ValueError("Video mode needs a copied video file.")
            a.picture = "Clipboard"
            return item
        if not isinstance(item, list) or len(item) != 1:
            raise ValueError("Copy one picture or one local file first.")
        a.picture = item[0]
    a.picture = os.path.abspath(a.picture)
    _check_local_file(a.picture)
    if not a.video:
        try:
            return Image.open(a.picture)
        except UnidentifiedImageError:
            pass
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Decode a Knights of Lore picture or single-entry video and show its memo.")
    source = ap.add_mutually_exclusive_group()
    source.add_argument("picture", nargs="?")
    source.add_argument("--paste", action="store_true", help="read a copied picture or file")
    ap.add_argument("--video", action="store_true", help="read one local single-entry clip")
    ap.add_argument("--rpc", default=RPC, help=f"mainnet RPC address (default {RPC})")
    ap.add_argument("--no-fetch", action="store_true", help="decode the signature and skip the Solana lookup")
    ap.add_argument("--plain", action="store_true", help="plain text output (automatic when not in a terminal)")
    ap.add_argument("--hold", action="store_true", help="keep the window open until Enter (default in a terminal)")
    ap.add_argument("--no-hold", action="store_true", help="exit immediately once done instead of waiting for Enter")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    pause = sys.stdin.isatty() and (a.hold or sys.stdout.isatty())
    img = None
    try:
        img = read_input(a)
        if getattr(img, "is_animated", False):
            print("Animated picture. Reading the first frame only.", file=sys.stderr)
        if not a.plain and sys.stdout.isatty():
            result = show_run(a, img)
            pause = False
            return result
        print(f"Reading {a.picture} ...", flush=True)
        sig = decode(img) if img is not None else decode_video(a.picture)
        return report(a, sig)
    except LookupFailed as exc:
        print(f"Signature decoded. Solana lookup failed. {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError, EOFError, NotImplementedError) as exc:
        print(f"Cannot read input. {exc}", file=sys.stderr)
        return 2
    finally:
        if img is not None:
            img.close()
        if pause:
            hold(None, a, 0)


def report(a, sig):
    if sig is None:
        print("No signature found. Heavy compression or heavy cropping can erase the seal.")
        return 1
    print(f"Signature: {sig}", flush=True)
    if a.no_fetch:
        return 0

    print("Fetching the transaction from Solana mainnet ...", flush=True)
    tx = fetch_tx(sig, a.rpc)
    if tx is None:
        print("The RPC has no transaction with this signature.")
        return 2
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(tx["blockTime"])) if tx.get("blockTime") else "unknown time"
    print(f"Slot {tx['slot']}, {when}, {'failed' if (tx.get('meta') or {}).get('err') else 'succeeded'}")
    found = memos(tx)
    if not found:
        print("This transaction has no memo.")
        return 3
    for m in found:
        print(f'Memo: "{m}"')
    print(f"Explorer: https://explorer.solana.com/tx/{sig}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
