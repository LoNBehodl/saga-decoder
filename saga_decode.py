"""Read the Solana signature hidden in a Knights of the Ecoverse picture, then print its onchain memo.

Read-only: it asks a public mainnet RPC for one transaction. It never sends anything and never uses a wallet or key.
The decode side is ported from the KoTE chain_print seal (KOTE-SEAL-v1). Tile = 20 x 10 blocks of 8 x 8 px;
each block carries 4 bits as the sign of 4 mid-band DCT coefficient pair differences. Payload: signature (64 B)
+ CRC32 (4 B), Reed-Solomon 32 parity -> 100 B. The decoder searches the 64 pixel alignments and 200 tile phases.

Usage: python saga_decode.py PICTURE [--rpc URL] [--no-fetch]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
import urllib.request
import zlib

import base58
import numpy as np
from PIL import Image
from reedsolo import ReedSolomonError, RSCodec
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


def decode(img: Image.Image, top=4) -> str | None:
    """The signature sealed in a picture at native scale (whole or cropped), or None."""
    y = _luma(img)
    if y.shape[0] < TY * B + B or y.shape[1] < TX * B + B:
        return None
    cands = []
    for oy in range(B):
        for ox in range(B):
            f, n = _fold(y, oy, ox)
            cands.append((np.abs(f).mean() / max(1, n) ** 0.5, oy, ox, f))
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
                        body = bytes(_rs.decode(cw, erase_pos=[int(i) for i in order[:ne]] or None)[0])
                    except ReedSolomonError:
                        continue
                    sig, crc = body[:64], body[64:68]
                    if struct.unpack(">I", crc)[0] == zlib.crc32(sig):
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Decode the Solana signature hidden in a KoTE picture and show its memo.")
    ap.add_argument("picture")
    ap.add_argument("--rpc", default=RPC, help=f"mainnet RPC address (default {RPC})")
    ap.add_argument("--no-fetch", action="store_true", help="only decode the signature; no network")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # memos may hold any Unicode; the Windows console default would garble it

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
