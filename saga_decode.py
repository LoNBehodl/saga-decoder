"""Read the Solana signature hidden in a Knights of the Ecoverse picture, then print its onchain memo.

Read-only: it asks a public mainnet RPC for one transaction. It never sends anything and never uses a wallet or key.
The decode side is ported from the KoTE chain_print seal (KOTE-SEAL-v1). Tile = 20 x 10 blocks of 8 x 8 px;
each block carries 4 bits as the sign of 4 mid-band DCT coefficient pair differences. Payload: signature (64 B)
+ CRC32 (4 B), Reed-Solomon 32 parity -> 100 B. The decoder searches the 64 pixel alignments and 200 tile phases.

Usage: python saga_decode.py PICTURE [--rpc URL] [--no-fetch] [--plain] [--hold]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import struct
import sys
import threading
import time
import urllib.request
import zlib

import base58
import numpy as np
from PIL import Image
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

B, TX, TY = 8, 20, 10
PAIRS = [((2, 1), (1, 2)), ((3, 1), (1, 3)), ((2, 2), (3, 0)), ((0, 3), (2, 3))]
NSYM = 32
NBITS = (64 + 4 + NSYM) * 8  # 800
ERASE = (0, 12, 20, 26)
assert NBITS == TX * TY * len(PAIRS)
_rs = RSCodec(NSYM)
_rng = np.random.default_rng(int.from_bytes(hashlib.sha256(b"KOTE-SEAL-v1").digest()[:8], "big"))
PERM = _rng.permutation(NBITS)  # slot j carries coded bit PERM[j]
WHITE = _rng.integers(0, 2, NBITS).astype(np.uint8)
WHITE_BY_BIT = WHITE[np.argsort(PERM)]  # whitening seen from the coded-bit side


def _luma(img):
    a = np.asarray(img.convert("RGB"), np.float64)
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


def _blocks(y):
    h, w = (y.shape[0] // B) * B, (y.shape[1] // B) * B
    return dctn(y[:h, :w].reshape(h // B, B, w // B, B).transpose(0, 2, 1, 3), axes=(2, 3), norm="ortho")


def _fold(y, oy, ox):
    c = _blocks(y[oy:, ox:])
    nby, nbx = c.shape[:2]
    s = np.tanh(np.stack([c[:, :, p[0], p[1]] - c[:, :, q[0], q[1]] for p, q in PAIRS], axis=-1) / 6.0)
    f = np.zeros((TY, TX, len(PAIRS)))
    by, bx = np.mgrid[0:nby, 0:nbx]
    np.add.at(f, (by % TY, bx % TX), s)
    return f, nby * nbx


def decode(img: Image.Image, top=4, watch=None) -> str | None:
    """The signature sealed in a picture at native scale (whole or cropped), or None.

    watch, if given, sees the real work: watch("fold", i, f) for each of the 64 pixel alignments and
    watch("found", f, repaired) with the winning tile and the number of bytes Reed-Solomon repaired."""
    y = _luma(img)
    if y.shape[0] < TY * B + B or y.shape[1] < TX * B + B:
        return None
    cands = []
    for oy in range(B):
        for ox in range(B):
            f, n = _fold(y, oy, ox)
            cands.append((np.abs(f).mean() / max(1, n) ** 0.5, oy, ox, f))
            if watch:
                watch("fold", len(cands), f)
    cands.sort(key=lambda t: -t[0])
    for _, oy, ox, f in cands[:top]:
        for py in range(TY):
            for px in range(TX):
                soft = np.empty(NBITS)
                soft[PERM] = np.roll(f, (py, px), axis=(0, 1)).reshape(-1)
                cw = bytes(np.packbits((soft > 0).astype(np.uint8) ^ WHITE_BY_BIT))
                order = np.argsort(np.abs(soft).reshape(-1, 8).min(axis=1))  # weakest bit = byte certainty
                for ne in ERASE:  # errors only first, then erase the least certain bytes
                    try:
                        body = _rs.decode(cw, erase_pos=[int(i) for i in order[:ne]] or None)[0]
                    except ReedSolomonError:
                        continue
                    sig, crc = bytes(body[:64]), bytes(body[64:68])
                    if struct.unpack(">I", crc)[0] == zlib.crc32(sig):
                        if watch:
                            fixed = sum(x != y for x, y in zip(cw, _rs.encode(bytes(body))))  # bytes error correction changed
                            watch("found", np.roll(f, (py, px), axis=(0, 1)), fixed)
                        return base58.b58encode(sig).decode()
    return None


def fetch_tx(sig: str, rpc: str = RPC) -> dict | None:
    """One read-only getTransaction call. None if the RPC does not know the signature."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "getTransaction",
            "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1, "commitment": "finalized"}]}
    req = urllib.request.Request(rpc, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        reply = json.load(r)
    if "error" in reply:
        raise RuntimeError(f"RPC error: {reply['error']}")
    return reply["result"]


def memos(tx: dict) -> list[str]:
    msg = tx["transaction"]["message"]
    inner = [i for g in (tx.get("meta") or {}).get("innerInstructions") or [] for i in g["instructions"]]
    return [i["parsed"] for i in msg["instructions"] + inner
            if i.get("programId") in MEMO_PROGRAMS and isinstance(i.get("parsed"), str)]


# --- the show: a live view of the real decode, for a terminal that speaks truecolor ---

GOLD, EMBER, BONE, DIM, FAINT, GREEN = "#d9a84e", "#c4553b", "#ece3cf", "#7a705f", "#3a352d", "#9bd98f"
RUNES = "ᚠᚢᚦᚨᚱᚲᚷᚹᚺᚾᛁᛃᛇᛈᛉᛊᛏᛒᛖᛗᛚᛜᛞᛟ"
TW, TH = 60, 15  # picture: 60 x 15 cells, half blocks while scanning, a sharp sixel image once decoded
PIC, TILE, LOG = (6, 3), (6, 67), 22  # screen positions (row, column), 1-based
FPS = 15


def _out(s):
    sys.stdout.write(s)
    sys.stdout.flush()


def _sixel(img: Image.Image) -> str:
    """The picture as a sixel image. Windows Terminal draws 10 x 20 sixel pixels per cell."""
    q = img.convert("RGB").quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    a = np.asarray(q)
    h, w = a.shape
    pal = np.array(q.getpalette()[: 3 * (int(a.max()) + 1)]).reshape(-1, 3) * 100 // 255
    out = [f'\x1bP0;1q"1;1;{w};{h}'] + [f"#{i};2;{r};{g};{b}" for i, (r, g, b) in enumerate(pal)]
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
    def __init__(self, path, img):
        from rich.console import Console
        self.con = Console(file=io.StringIO(), color_system="truecolor", force_terminal=True, legacy_windows=False,
                           highlight=False)
        self.cols = os.get_terminal_size().columns
        self.img, self.name = img, os.path.basename(os.path.realpath(path))  # realpath: long name, not THE_SA~1.PNG
        self.px = np.asarray(img.convert("RGB").resize((TW, TH * 2), Image.LANCZOS), np.float64)
        self.grey = (self.px @ [0.299, 0.587, 0.114])[..., None] * [0.62, 0.52, 0.36]  # engraving tone
        self.t0 = time.monotonic()
        self.found = False
        self.folds, self.tile, self.fixed = 0, None, None
        self.row = LOG  # next free row of the log

    def put(self, row, col, renderable, width, clear=True):
        """Draw a renderable at a screen position, clearing only its own width. Returns its height."""
        self.con.file, self.con.width = io.StringIO(), width
        self.con.print(renderable, end="")
        lines = self.con.file.getvalue().split("\n")
        erase = f"\x1b[{width}X" if clear else ""
        _out("".join(f"\x1b[{row + i};{col}H{erase}{line}" for i, line in enumerate(lines)))
        return len(lines)

    def log(self, renderable):
        self.row += self.put(self.row, 1, renderable, self.cols)

    def _picture(self, now):
        t = now - self.t0
        img = self.grey * min(1.0, t / 0.8)  # fade in
        if self.folds:  # gold scan band while the decoder searches
            row = (t * 22) % (TH * 2 + 8) - 4
            band = np.clip(1 - np.abs(np.arange(TH * 2) - row) / 3, 0, 1)[:, None, None]
            img = img + band * np.array([90, 62, 18])
        img = np.clip(img, 0, 255).astype(int)
        out = Text()
        for r in range(TH):
            for c in range(TW):
                (a, b, cc), (d, e, f) = img[2 * r, c], img[2 * r + 1, c]
                out.append("▀", style=f"#{a:02x}{b:02x}{cc:02x} on #{d:02x}{e:02x}{f:02x}")
            out.append("\n")
        out.rstrip()
        return out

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
        cap = Text("THE SEAL TILE  ", style=f"bold {BONE}").append("one hex digit per block", style=DIM)
        if self.found:
            state = Text("LOCKED  ", style=f"bold {GREEN}").append(f"{self.fixed} bytes repaired", style=DIM)
        else:
            bar = int(self.folds / 64 * 20)
            state = Text(f"ALIGNMENT {self.folds:2d}/64  ", style=GOLD)
            state.append("▰" * bar, style=GOLD).append("▱" * (20 - bar), style=FAINT)
        return Group(cap, Text(""), grid, Text(""), state)

    def header(self):
        head = Table.grid(expand=True)
        head.add_column()
        head.add_column(justify="right")
        head.add_row(Text("SAGA DECODER", style=f"bold {GOLD}"), Text("KOTE-SEAL-v1", style=DIM))
        head.add_row(Text("Reads the hidden seal in a picture.", style=BONE),
                     Text(f"{self.name} · {self.img.size[0]}×{self.img.size[1]}", style=DIM))
        self.put(1, 1, Panel(head, box=box.DOUBLE, border_style=GOLD, padding=(0, 2)), self.cols)

    def frame(self, live=None):
        if not self.found:
            self.put(*PIC, self._picture(time.monotonic()), TW, clear=False)  # it fills its own area
            self.put(*TILE, self._tile(), self.cols - TILE[1])
        if live is not None:
            self.put(self.row, 1, live, self.cols)

    def wait(self, job, live_fn):
        """Animate until the background job finishes; live_fn(i) gives the live stage line."""
        res = {}
        th = threading.Thread(target=lambda: res.setdefault("r", job()), daemon=True)
        th.start()
        i = 0
        while th.is_alive():
            self.frame(live_fn(i))
            time.sleep(1 / FPS)
            i += 1
        return res.get("r")

    def pause(self, seconds, live=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.frame(live)
            time.sleep(1 / FPS)

    def resolve(self):
        """Pixelated to sharp: the decoded picture comes into focus."""
        self.put(*TILE, self._tile(), self.cols - TILE[1])
        if not os.environ.get("WT_SESSION"):  # no sixel: show the colour picture in half blocks
            self.grey = self.px
            self.put(*PIC, self._picture(self.t0 + 9), TW)
            return
        w, h = TW * 10, TH * 20
        base = self.img.convert("RGB").resize((w, h), Image.LANCZOS)
        for b in (30, 20, 12, 8, 5, 3, 2, 1):
            t = time.monotonic()
            frame = base if b == 1 else base.resize((w // b, h // b), Image.BOX).resize((w, h), Image.NEAREST)
            _out(f"\x1b[{PIC[0]};{PIC[1]}H" + _sixel(frame))
            time.sleep(max(0.0, 0.12 - (time.monotonic() - t)))


def stage(text, detail="", done=False, spin=0, color=GOLD):
    t = Text("  ")
    t.append("✓ " if done else "◆⬥◇⬥"[spin % 4] + " ", style=GREEN if done else color)
    t.append(text, style=f"bold {BONE if done else color}")
    if detail:
        t.append("   " + detail, style=DIM)
    return t


def memo_panel(text):
    return Padding(Panel(Text(text, style=f"bold {BONE}", justify="center"), box=box.DOUBLE, border_style=GOLD,
                         title=Text(" THE MEMO ONCHAIN ", style=f"bold {GOLD}"), padding=(1, 4), style="on #1d1810"),
                   (0, 2))


def show_run(a) -> int:
    if os.name == "nt":
        os.system("")  # turn on escape codes in the old Windows console
    img = Image.open(a.picture)
    s = Show(a.picture, img)
    _out("\x1b[?25l\x1b[2J")
    try:
        return _show(a, s, img)
    finally:
        _out(f"\x1b[{s.row + 1};1H\x1b[?25h")


def _show(a, s, img) -> int:
    s.header()
    s.pause(1.0)

    def watch(kind, *args):
        if kind == "fold":
            s.folds, s.tile = args
        else:
            s.tile, s.fixed = args
    sig = s.wait(lambda: decode(img, watch=watch),
                 lambda i: stage("READING PIXELS FOR THE SEAL", "8x8 pixel blocks, 4 bits each", spin=i // 3))
    if sig is None:
        s.log(stage("NO SEAL HERE. COPIES CAN LOSE IT. USE THE FULL-SIZE ORIGINAL.", color=EMBER))
        return hold(a, 1)
    s.found = True  # aligned and checksum passed: only now does the picture come into focus
    s.resolve()
    s.log(stage("SEAL FOUND: SOLANA SIGNATURE", done=True))
    rng, t0 = np.random.default_rng(), time.monotonic()
    while (k := int((time.monotonic() - t0) / 1.1 * len(sig))) < len(sig):  # runes resolve into the signature
        noise = "".join(RUNES[j] for j in rng.integers(0, len(RUNES), len(sig) - k))
        s.frame(Text("    ").append(sig[:k], style=f"bold {GOLD}").append(noise, style=DIM))
        time.sleep(1 / 30)
    s.log(Text("    ").append(sig, style=f"bold {GOLD}"))
    s.row += 1
    for flash in range(8):  # the success banner flashes in, then settles
        hot = flash < 4 and flash % 2 == 0
        banner = Text("  ✓  SEAL DECODED  ", style=f"bold {'#14110c on ' + GREEN if hot else GREEN}")
        banner.append("   checksum passed · error correction passed", style=BONE if hot else DIM)
        s.frame(Panel(banner, box=box.HEAVY, border_style=GREEN))
        time.sleep(0.07)
    s.log(Panel(banner, box=box.HEAVY, border_style=GREEN))
    s.pause(0.6)
    if a.no_fetch:
        return hold(a, 0)

    tx = s.wait(lambda: fetch_tx(sig, a.rpc),
                lambda i: stage("CONSULTING THE LEDGER: SOLANA MAINNET", a.rpc.split("//")[-1], spin=i // 3))
    if tx is None:
        s.log(stage("THE LEDGER HAS NO SUCH TRANSACTION.", color=EMBER))
        return hold(a, 2)
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(tx["blockTime"])) if tx.get("blockTime") else ""
    s.log(stage("TRANSACTION FOUND ON THE LEDGER", f"slot {tx['slot']:,} · {when}", done=True))
    s.row += 1
    found = memos(tx)
    text = "\n".join(found) if found else "(this transaction has no memo)"
    t0 = time.monotonic()
    while (k := int((time.monotonic() - t0) / 1.6 * len(text))) < len(text):
        s.frame(memo_panel(text[:k] + "▌"))
        time.sleep(1 / 30)
    s.log(memo_panel(text))
    s.log(Text(f"explorer.solana.com/tx/{sig}", style=DIM, justify="center"))
    return hold(a, 0 if found else 3)


def hold(a, code):
    if a.hold:
        input()
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Decode the Solana signature hidden in a KoTE picture and show its memo.")
    ap.add_argument("picture")
    ap.add_argument("--rpc", default=RPC, help=f"mainnet RPC address (default {RPC})")
    ap.add_argument("--no-fetch", action="store_true", help="only decode the signature; no network")
    ap.add_argument("--plain", action="store_true", help="plain text output (automatic when not in a terminal)")
    ap.add_argument("--hold", action="store_true", help="keep the window open until Enter is pressed")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # memos may hold any Unicode; the Windows console default would garble it
    if not a.plain and sys.stdout.isatty():
        return show_run(a)

    print(f"Reading {a.picture} ...", flush=True)
    sig = decode(Image.open(a.picture))
    if sig is None:
        print("No signature found. Use the full-size original picture (on X: add name=orig to the picture address).")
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
