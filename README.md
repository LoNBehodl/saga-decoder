# saga-decoder

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Knights of the Ecoverse pictures carry a hidden Solana transaction signature in their pixels.
This tool reads that signature, fetches the transaction from Solana mainnet, and prints the memo text stored onchain.

![Dropping the sample picture on the decoder: the seal is found, decoded and read from Solana mainnet](media/demo.gif)

The picture in the demo is the sample in [`sample/`](sample/sagalivesonchain_vortex.png). Download it and decode it yourself.

```
$ python saga_decode.py sample/sagalivesonchain_vortex.png
Signature: 2A1up7ud4zG5NPkQU1TRPZkZBHnsezKqgbEHU3LBJtykNe1rKoMCC5BeC8MLDuNApEJZRvSXxDM1j3akCLvCfRf5
Fetching the transaction from Solana mainnet ...
Slot 475814372, 2026-11-30 15:35 UTC, succeeded
Memo: "Knights of the Ecoverse — #0

The saga lives onchain."
```

## Use

Needs Python 3 (tested with 3.14).

```
git clone https://github.com/LoNBehodl/saga-decoder
cd saga-decoder
pip install -r requirements.txt
python saga_decode.py PICTURE            # decode, then read the memo from a public mainnet RPC
python saga_decode.py PICTURE --no-fetch # decode only, no network
python saga_decode.py PICTURE --rpc URL  # use another mainnet RPC
python saga_decode.py PICTURE --plain    # plain text, no live display
python saga_decode.py PICTURE --no-hold  # exit as soon as decoding finishes
```

In a terminal, the tool shows the decode live: the picture stays pixelated while the decoder scans,
then unpixelates into focus once the seal is found and the checksum passes. The window stays open until
you press Enter (pass `--no-hold` to exit immediately).
The sharp picture needs a terminal that draws sixel images, such as Windows Terminal 1.22 or newer.
When output goes to a file or pipe, the tool prints plain text.

The tool only reads. It makes one `getTransaction` call. It never sends anything and never uses a wallet or key.

## Drag and drop on Windows

Make a shortcut, then drop a picture on it to decode it in a new Windows Terminal window.

1. Right-click the desktop, choose **New > Shortcut**.
2. As the location, enter (with your own folder):
   `wt.exe --size 116,38 -d "C:\path\to\saga-decoder" python saga_decode.py`
3. Name it `Saga Decoder` and finish.

Windows adds the dropped picture's path to the end of the command. The window stays open until you press Enter.

## It survives X downloads, JPEG and crops

`KOTE-SEAL-v2` embeds the signature in repeating tiles of 240 × 120 pixels (20 × 10 blocks of 12 × 12 pixels)
at a canonical longest side of 1536 pixels, so pictures right-click-saved from X (resized to 1200 px JPEG)
still decode directly without needing `name=orig`. It also survives JPEG compression (tested at quality 75)
and 400 × 300 crops at native scale.

The decoder automatically falls back to legacy `KOTE-SEAL-v1` (8 × 8 blocks, native scale only) so older
sealed pictures still decode as PNG, JPEG quality 75, and crops.

## What it proves, and what it does not

A decoded signature proves only that **this picture points to that transaction**.
It does not prove that the picture is genuine. Anyone who knows the method can put the same signature
into another picture. Use the transaction itself (who signed it, and when) to judge where it came from.

## Test

```
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q             # free, no network
SAGA_LIVE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q # adds one mainnet read
```

The tests decode the `v2` sample picture as PNG, as JPEG quality 75, and after X-style resizing (1200 px and 900 px JPEG),
check 400 × 300 crops on a 1536 px picture, verify legacy `v1` fallback, and read the memo from a saved copy of the transaction.

## How the signature is hidden

`KOTE-SEAL-v2` splits the picture (at a canonical 1536 px longest side) into 12 × 12 pixel blocks. Each block
carries 4 bits in the signs of four disjoint mid-frequency DCT coefficient pairs. 20 × 10 blocks form one tile
of 800 bits: the 64-byte signature, a 4-byte CRC32 check, 30 Reed-Solomon repair bytes (byte-grouped across
adjacent blocks), and 2 pilot bytes for fast tile-phase lock. The tile repeats across the picture, so the
decoder rescales uncropped copies to canonical size or searches pixel alignments on crops, sums every tile copy,
and accepts a result only when the CRC32 check matches. Older `KOTE-SEAL-v1` (8 × 8 block) seals are decoded
automatically as a fallback.

## License

MIT. Free to use, change and share. See `LICENSE`.
