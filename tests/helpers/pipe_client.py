"""A bare client of the instance server's named pipe, in its own process (a blocking client in the test's own process
would wait on the server's event loop, which is the test itself).

Usage: python pipe_client.py <server name> <payload as hex> <seconds to hold the pipe open after writing> [stay|more]
Connects (retrying for up to 5 s), writes the payload (nothing for an empty one), holds the pipe open, then reads until
the server answers or closes it, and prints ``repr(<what came back>)``. Exit code 3 when it could not connect.
With ``stay`` it keeps the pipe open after the answer and reads again until the server closes it; with ``more`` it
first writes one more byte. Both print ``repr((<answer>, <what the second read got>, <seconds between the reads>))``.
"""

import sys
import time


def connect(name: str):
    deadline = time.monotonic() + 5
    while True:
        try:
            return open(rf"\\.\pipe\{name}", "r+b", buffering=0)
        except OSError:
            if time.monotonic() > deadline:
                raise SystemExit(3)
            time.sleep(0.05)


def read(pipe) -> bytes:
    try:
        return pipe.read(64)  # b"" when the server has closed its end
    except OSError:
        return b""


def main(name: str, payload_hex: str, hold: float, after: str = "") -> None:
    pipe = connect(name)
    payload = bytes.fromhex(payload_hex)
    if payload:
        pipe.write(payload)
    time.sleep(hold)
    reply = read(pipe)
    if not after:
        print(repr(reply), flush=True)
        return
    replied = time.monotonic()
    if after == "more":
        try:
            pipe.write(b"x")
        except OSError:
            pass  # already let go
    closed = read(pipe)
    print(repr((reply, closed, round(time.monotonic() - replied, 2))), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], float(sys.argv[3]), *sys.argv[4:5])
