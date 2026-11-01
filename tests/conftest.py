import pytest

from study_transcriber.line import MemoryLine


@pytest.fixture(params=["memory", "store"])
def line(request, tmp_path):
    """The same line protocol tests run against the in-memory line and the one on disk."""
    if request.param == "memory":
        yield MemoryLine()
        return
    from study_transcriber.linestore import LineStore

    store = LineStore(tmp_path / "line.db")
    yield store
    store.close()
