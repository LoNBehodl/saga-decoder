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
python saga_decode.py PICTURE --no-fetch # skip the Solana lookup
python saga_decode.py CLIP.mp4 --no-fetch
python saga_decode.py --paste --no-fetch # clipboard picture or one copied file
python saga_decode.py PICTURE --rpc URL  # use another mainnet RPC
python saga_decode.py PICTURE --plain    # plain text, no live display
python saga_decode.py PICTURE --no-hold  # exit as soon as decoding finishes
```

For video, use one local, uncropped MP4 or MKV entry with one v2 seal throughout.
Animated pictures use the first frame only.
The decoder combines up to 25 spaced frames and prints plain text.
Trim compilations to one entry first. A recovered signature alone does not prove who made a clip.

In a terminal, the tool shows the picture decode live: the picture stays pixelated while the decoder scans,
then unpixelates into focus once the seal is found and the checksum passes. The window stays open until
you press Enter (pass `--no-hold` to exit immediately).
The sharp picture needs a terminal that draws sixel images, such as Windows Terminal 1.22 or newer.
When output goes to a file or pipe, the tool prints plain text.

For offline use, save the file on a local disk and pass `--no-fetch` to skip the Solana lookup.
Opening a network mount or a cloud placeholder can still cause the operating system to download data.
On Windows, choose a local file outside symbolic links, junctions and mapped network drives.
Without `--no-fetch`, a successful decode sends the signature to the selected Solana server to read the transaction.
The decoder never uses a wallet or key.

## Drag and drop on Windows

Make one offline shortcut for pictures, screenshots and single-entry videos.

1. Right-click the desktop, choose **New > Shortcut**.
2. As the location, enter (with your own folder):
   `"C:\path\to\python.exe" "C:\path\to\saga-decoder\saga_decode.py" --no-fetch --hold`
3. Name it `Saga Decoder` and finish.

Drop one file on the shortcut. Or copy an image or file, open the shortcut and press Enter.
The window stays open until you press Enter again. For a screenshot, crop away player controls and borders.
If the screenshot fails, try the original clip. The decoder can combine information from multiple frames.

## Recovery limits

`KOTE-SEAL-v2` embeds the signature in repeating tiles of 240 × 120 pixels (20 × 10 blocks of 12 × 12 pixels)
at a canonical longest side of 1536 pixels. Tests include resized JPEG pictures and native 400 × 300 crops.
For a screenshot, the decoder compares repeated copies within that image to estimate small shifts and
changes in scale. It retries the corrected image with the same error correction and checksum.
Heavy compression, cropping and screen scaling can erase a seal. A single video frame can fail even when the clip decodes.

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
