# Recipes

- Free tests: `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q` (the env var skips unrelated global pytest plugins).
- Add the mainnet read: set `SAGA_LIVE=1` before the test command.
- Decode a picture with `python saga_decode.py PICTURE`. Add `--no-fetch` to skip the Solana lookup.
- Decode one local entry clip offline with `python saga_decode.py --video CLIP.mp4 --no-fetch`.
- Read one copied image or file with `python saga_decode.py --paste --no-fetch`. Use the offline shortcut in the README for drag and drop.
