"""Save two summary receipts from temporary silent deliveries with the same targets."""
from pathlib import Path
import subprocess
import sys
import tempfile

from make import wave

root = Path(__file__).resolve().parent
output = Path(sys.argv[1])
output.mkdir()
with tempfile.TemporaryDirectory() as tmp:
    pack = Path(tmp)
    manifest = pack / "pass.json"
    manifest.write_bytes((root / "pass.json").read_bytes())
    (pack / "plain.wav").write_bytes(wave(48000, 4800))
    for name, data in [("before", wave(44100, 2205, 44100)),
                       ("after", wave(48000, 2400, 48001))]:
        (pack / "ref.wav").write_bytes(data)
        run = subprocess.run([sys.executable, root.parent / "stempack_check.py",
                              manifest, "--summary", "--json"], stdout=subprocess.PIPE)
        if run.returncode != 1:
            raise SystemExit("expected an example receipt with failed checks")
        (output / (name + ".json")).write_bytes(run.stdout)
