# Contributing

The code standard, how reviews work, the repository layout and how to run the tests are in [docs/src/content/docs/contributing.md](docs/src/content/docs/contributing.md).

To run every check before you push:

```bash
uv sync
scripts/check.sh          # everything, including the engines in containers
scripts/check.sh --fast   # lint, types and the tests that need no containers
```
