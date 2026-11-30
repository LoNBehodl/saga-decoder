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
python saga_decode.py PICTURE --hold     # keep the window open until Enter
```

In a terminal, the tool shows the decode live: the picture stays pixelated while the decoder searches
the 64 pixel alignments. It sharpens only when the seal is found and the checksum passes.
The sharp picture needs a terminal that draws sixel images, such as Windows Terminal 1.22 or newer.
When output goes to a file or pipe, the tool prints plain text.

The tool only reads. It makes one `getTransaction` call. It never sends anything and never uses a wallet or key.

## Drag and drop on Windows

Make a shortcut, then drop a picture on it to decode it in a new Windows Terminal window.

1. Right-click the desktop, choose **New > Shortcut**.
2. As the location, enter (with your own folder):
   `wt.exe -d "C:\path\to\saga-decoder" python saga_decode.py --hold`
3. Name it `Saga Decoder` and finish.

Windows adds the dropped picture's path to the end of the command. `--hold` keeps the window open until you press Enter.

## It survives crops and JPEG

The signature repeats across the whole picture in small tiles of 160 × 80 pixels.
So a crop still decodes, from any part of the picture. Crops as small as 200 × 100 pixels decoded at all six spots tested.
It also survives saving as JPEG (tested at quality 95, 85 and 75) and as PNG.
The tests check both: the sample saved as JPEG quality 75, and a 640 × 480 crop.

## Use the full-size original picture

The signature does not survive resizing: a copy shrunk to 2/3 size no longer decodes.
Many sites resize pictures. On X, open the picture and add `name=orig` to the picture address
(for example `...?format=png&name=orig`) to get the original.

## What it proves, and what it does not

A decoded signature proves only that **this picture points to that transaction**.
It does not prove that the picture is genuine. Anyone who knows the method can put the same signature
into another picture. Use the transaction itself (who signed it, and when) to judge where it came from.

## Test

```
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q             # free, no network
SAGA_LIVE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q # adds one mainnet read
```

The tests decode the sample picture as PNG, as JPEG quality 75 and as a crop, check that a 2/3-size copy fails,
and read the memo from a saved copy of the transaction.

## How the signature is hidden

The picture is split into 8 × 8 pixel blocks. Each block carries 4 bits in the signs of pairs of mid-frequency
DCT coefficients. 20 × 10 blocks form one tile of 800 bits: the 64-byte signature, a CRC32 check and
32 Reed-Solomon repair bytes. The tile repeats across the picture, so the decoder adds up every copy, tries all
pixel alignments and tile offsets, and accepts a result only when the CRC32 check matches.

## License

MIT. Free to use, change and share. See `LICENSE`.
