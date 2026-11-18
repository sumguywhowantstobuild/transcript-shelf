"""A fake ``numpy`` for the helper's tests: just enough array to carry a length through the helper's calls."""

import fake_record

if fake_record.fails("numpy_import"):
    raise ImportError("fake: numpy is not installed")

int16 = "int16"
float32 = "float32"


class Array:
    def __init__(self, length: int, kind: str) -> None:
        self.length, self.kind = length, kind

    def __len__(self) -> int:
        return self.length

    def astype(self, kind: str) -> "Array":
        return Array(self.length, kind)

    def __truediv__(self, divisor: float) -> "Array":
        return Array(self.length, self.kind)

    def __getitem__(self, key) -> "Array":  # features[:, :3000]
        return self


def frombuffer(data: bytes, dtype: str) -> Array:
    if len(data) % 2:
        raise ValueError("buffer size must be a multiple of element size")
    return Array(len(data) // 2, dtype)


def zeros(length: int, dtype: str = float32) -> Array:
    return Array(length, dtype)
