"""Supply-chain pin: the vendored tradingview_ta artifacts must match their
recorded sha256 (see vendor/README.md). Skipped when vendor/ is absent, e.g.
when running tests from an sdist that does not ship the wheels.
"""
import hashlib
import pathlib

import pytest

_VENDOR = pathlib.Path(__file__).resolve().parents[1] / "vendor"

# tradingview_ta 3.3.0 (MIT) — pinned in pyproject as tradingview-ta==3.3.0
_ARTIFACTS = {
    "tradingview_ta-3.3.0-py3-none-any.whl":
        "1250068a44e253caeb2066bc1cd6e588f71796612d41d5d55d25083cf86b5531",
    "tradingview_ta-3.3.0.tar.gz":
        "f1a55351ed28554234106a28772f167e818d57f384d47f85b763bd143955c34a",
}


@pytest.mark.parametrize("name,expected", sorted(_ARTIFACTS.items()))
def test_vendored_artifact_matches_pinned_hash(name, expected):
    path = _VENDOR / name
    if not path.exists():
        pytest.skip("vendor/ not present (source distribution)")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
