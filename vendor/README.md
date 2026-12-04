# vendor/ — supply-chain pins

Artifacts kept in-tree so this repo can be rebuilt when the upstream package
disappears from PyPI (the `tradingview-screener` deletion on 2026-12-02 is the
precedent; `tradingview-ta`'s GitHub repo has been archived since 2024-06-13).

## tradingview_ta 3.3.0 (MIT)

| file | sha256 |
|---|---|
| `tradingview_ta-3.3.0-py3-none-any.whl` | `1250068a44e253caeb2066bc1cd6e588f71796612d41d5d55d25083cf86b5531` |
| `tradingview_ta-3.3.0.tar.gz` | `f1a55351ed28554234106a28772f167e818d57f384d47f85b763bd143955c34a` |

- Upstream: https://pypi.org/project/tradingview-ta/3.3.0/ (uploaded 2022-10-05,
  not yanked as of 2026-12-03)
- Source: https://github.com/AnalyzerREST/python-tradingview-ta (archived
  2024-06-13, last commit 2023-04-29, MIT)
- `pyproject.toml` pins `tradingview-ta==3.3.0`.

## Offline / disaster-recovery install

```bash
pip install --find-links vendor --no-index tradingview-ta==3.3.0
# or, for the whole project:
pip install --find-links vendor -e '.[dev]'
```

Verification (also enforced by `tests/test_vendor_artifacts.py` when the
directory is present):

```bash
sha256sum -c <<'EOF'
1250068a44e253caeb2066bc1cd6e588f71796612d41d5d55d25083cf86b5531  vendor/tradingview_ta-3.3.0-py3-none-any.whl
f1a55351ed28554234106a28772f167e818d57f384d47f85b763bd143955c34a  vendor/tradingview_ta-3.3.0.tar.gz
EOF
```

## Why vendoring is not a compliance fix

`tradingview_ta` posts to TradingView's undocumented scanner endpoints
(ToS §12(a)); §12(e) covers distributing software that enables it and §3 limits
data to display-only use. Vendoring protects *availability*, not legality. The
L2 plan (local OHLCV indicator engine, exchange APIs for CEX) is what removes
the dependency from the published package.
