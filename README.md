# Knights of Lore · Saga Decoder

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**[Knights of Lore](https://www.knightsoflore.com) · $LORE**

The campfire scene carries a hidden Solana transaction signature. Saga Decoder reads it from the artwork, finds the transaction on Solana and shows the message stored there.

![Saga Decoder recovers the seal from the campfire scene and reveals the Knights of Lore memo](media/demo.gif)

[Download the demo video (MP4)](https://raw.githubusercontent.com/LoNBehodl/saga-decoder/main/media/Knights-of-Lore-Saga-Decoder.mp4) · [Download the sealed scene (MKV)](https://raw.githubusercontent.com/LoNBehodl/saga-decoder/main/sample/Campfire.mkv) · [View transaction #000 on Solana](https://explorer.solana.com/tx/5VyXDm57oePW9KN9fVsQWc2nXzkNU3ueJK1cDoCnWG8QHQsvnX1WBk5aXE18NiDgfoQEviB5D9aLre5Qc2QZf38K)

## Try the campfire scene

Use **Campfire.mkv** as input. The MP4 and GIF show the decoder in action. The original MKV carries the seal.

You need Python 3 and Git. The decoder was tested with Python 3.14. You do not need a wallet, a private key or $LORE.

```sh
git clone https://github.com/LoNBehodl/saga-decoder.git
cd saga-decoder
python -m pip install -r requirements.txt
python saga_decode.py sample/Campfire.mkv
```

The gold scan follows the sampled frames. When the checksum passes, the seal turns green and the signature appears. The decoder then asks Solana for the transaction and displays its memo.

<details>
<summary>Read the onchain memo for #000</summary>

```text
Knights of Lore — #000

Knights of Lore is an animated epic fantasy saga and $LORE is it's token. Visit www.knightsoflore.com to learn more.
```

</details>

## Decode your own file

Replace the example filename with a local picture or video. Use one uncropped MP4 or MKV with the same seal throughout. The decoder combines up to 25 frames. For animated image files, it reads the first frame.

```sh
python saga_decode.py picture.png
python saga_decode.py clip.mp4 --no-fetch
python saga_decode.py --paste
```

| Option | What it does |
| --- | --- |
| `--no-fetch` | Recover the signature offline and skip the Solana lookup. |
| `--paste` | Read a copied image, screenshot or single file. |
| `--plain` | Print text without animation. This happens automatically when output goes to a file or pipe. |
| `--no-hold` | Exit when decoding finishes. Otherwise, press Enter to close the terminal display. |
| `--rpc URL` | Choose a different Solana mainnet server for the lookup. |

For a sharp reveal, use a terminal that supports sixel graphics, such as Windows Terminal 1.22 or newer.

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

To show the onchain memo as in the demo, remove `--no-fetch` from the shortcut.

Drop one file on the shortcut. Or copy an image or file, open the shortcut and press Enter.
The window stays open until you press Enter again. For a screenshot, crop away player controls and borders.
If the screenshot fails, try the original clip. The decoder can combine information from multiple frames.

## Recovery limits

The v2 seal embeds the signature in repeating tiles of 240 × 120 pixels (20 × 10 blocks of 12 × 12 pixels)
at a canonical longest side of 1536 pixels. Tests include resized JPEG pictures and native 400 × 300 crops.
For a screenshot, the decoder compares repeated copies within that image to estimate small shifts and
changes in scale. It retries the corrected image with the same error correction and checksum.
Heavy compression, cropping and screen scaling can erase a seal. A single video frame can fail even when the clip decodes.

The decoder automatically falls back to the legacy v1 seal (8 × 8 blocks, native scale only) so older
sealed pictures still decode as PNG, JPEG quality 75, and crops.

## What it proves, and what it does not

A decoded signature proves only that **this artwork points to that transaction**.
It does not prove that the picture or video is genuine. Anyone who knows the method can put the same signature
into other artwork. Use the transaction itself (who signed it, and when) to judge where it came from.

## Test

Run these commands in a POSIX shell. The second command makes one live Solana read.

```
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q             # free, no network
SAGA_LIVE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q # adds one mainnet read
```

The tests decode the campfire video in the terminal. They also decode a historical `v2` picture as PNG, as JPEG quality 75, and after X-style resizing (1200 px and 900 px JPEG),
check 400 × 300 crops on a 1536 px picture, verify legacy `v1` fallback, and read the memo from a saved copy of the transaction.

## How the signature is hidden

The v2 seal splits the picture (at a canonical 1536 px longest side) into 12 × 12 pixel blocks. Each block
carries 4 bits in the signs of four disjoint mid-frequency DCT coefficient pairs. 20 × 10 blocks form one tile
of 800 bits: the 64-byte signature, a 4-byte CRC32 check, 30 Reed-Solomon repair bytes (byte-grouped across
adjacent blocks), and 2 pilot bytes for fast tile-phase lock. The tile repeats across the picture, so the
decoder rescales uncropped copies to canonical size or searches pixel alignments on crops, sums every tile copy,
and accepts a result only when the CRC32 check matches. Older v1 (8 × 8 block) seals are decoded
automatically as a fallback.

## License

MIT. Free to use, change and share. See `LICENSE`.
