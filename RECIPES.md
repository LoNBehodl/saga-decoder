# Recipes

- Free tests: `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q` (the env var skips unrelated global pytest plugins).
- Add the mainnet read: set `SAGA_LIVE=1` before the test command.
- Decode a picture: `python saga_decode.py PICTURE` (`--no-fetch` for no network).
