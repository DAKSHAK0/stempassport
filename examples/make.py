"""Create silent PCM WAV examples in a new directory."""
from pathlib import Path
import struct
import sys


def chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data + bytes(len(data) % 2)


def wave(rate, frames, start=None):
    body = b"WAVE" + chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16))
    if start is not None:
        bext = bytearray(602)
        struct.pack_into("<QH", bext, 338, start, 1)
        body += chunk(b"bext", bext)
    return chunk(b"RIFF", body + chunk(b"data", bytes(frames * 2)))


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir()
    for name in ("pass.json", "fail.json", "channels.json", "handoff.json", "cross-folder.json"):
        (folder / name).write_bytes(Path(__file__).with_name(name).read_bytes())
    (folder / "ref.wav").write_bytes(wave(48000, 4800, 48000))
    (folder / "plain.wav").write_bytes(wave(48000, 4800))
    (folder / "wrong.wav").write_bytes(wave(44100, 2205, 88200))
