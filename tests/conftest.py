"""Keep the suite off the developer's disk and off the network.

The Ladder builds a cache by default, which is the right behaviour and also
exactly the sort of thing that quietly writes state into a repo during a test
run. Redirecting the default per test also guarantees no test can ever see a
page another test cached, which would make failures depend on ordering.
"""

import pytest

from ratchet import cache as cache_module


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_module, "DEFAULT_PATH", tmp_path / "cache.db")
    yield
