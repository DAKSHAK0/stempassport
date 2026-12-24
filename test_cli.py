import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import wave as wavfile

from examples.make import chunk, wave

ROOT = Path(__file__).resolve().parent


class Check(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pack = Path(tmp.name) / "pack"
        subprocess.run([sys.executable, ROOT / "examples/make.py", self.pack], check=True)
        self.spec = json.loads((self.pack / "pass.json").read_text())

    def cli(self, code, filename="pass.json", *args):
        result = subprocess.run([sys.executable, ROOT / "stempack_check.py",
                                 self.pack / filename, *args],
                                capture_output=True, text=True, cwd=self.pack.parent)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertFalse(result.stderr)
        return result.stdout

    def rows(self, code, files):
        self.spec["files"] = files
        (self.pack / "test.json").write_text(json.dumps(self.spec))
        return json.loads(self.cli(code, "test.json", "--json"))["files"]

    def test_examples_read_only(self):
        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.pack.iterdir()}
        before = snapshot()
        self.assertIn("0/2 failed", self.cli(0))
        self.assertIn("3/3 failed", self.cli(1, "fail.json"))
        report = json.loads(self.cli(1, "fail.json", "--json"))
        self.assertEqual(report["failed"], 3)
        self.assertEqual([r["errors"] for r in report["files"]], [
            ["sample rate mismatch", "duration mismatch", "start mismatch"],
            ["missing file"], ["nonportable path"]])
        self.assertEqual(before, snapshot())

    def test_mixed_channels(self):
        with wavfile.open(str(self.pack / "pair.wav"), "wb") as stream:
            stream.setparams((2, 2, 48000, 0, "NONE", ""))
            stream.writeframes(bytes(4800 * 4))
        files = ["ref.wav", "pair.wav", "plain.wav"]
        self.spec["channels"] = {"ref.wav": 1, "pair.wav": 2}
        rows = self.rows(0, files)
        self.assertEqual([r["channels"] for r in rows], [1, 2, 1])
        self.assertEqual(rows[1]["alignment"], "unknown")
        self.spec["channels"] = {"pair.wav": 1}
        pair = self.rows(1, files)[1]
        self.assertEqual(pair["errors"], ["channel count mismatch (expected 1, got 2)"])
        self.assertEqual(pair["alignment"], "unknown")
        self.spec["channels"] = {"plain.wav": 2}
        report = self.rows(1, files)
        self.assertEqual(report[2]["errors"], ["channel count mismatch (expected 2, got 1)"])
        self.assertEqual(report[2]["alignment"], "unknown")
        self.assertIn("expected 2, got 1", self.cli(1, "test.json"))

    def test_channel_example(self):
        output = self.cli(1, "channels.json")
        self.assertIn("channel count mismatch (expected 2, got 1)  alignment=unknown", output)

    def test_invalid_channels(self):
        for counts in (None, {"typo.wav": 2}, {"ref.wav": True}, {"ref.wav": 0},
                       {"ref.wav": 65536}, {"ref.wav": "2"}):
            with self.subTest(counts=counts):
                (self.pack / "bad.json").write_text(json.dumps(dict(self.spec, channels=counts)))
                self.assertIn("error", json.loads(self.cli(2, "bad.json", "--json")))

    def test_start(self):
        ref, plain = self.rows(0, ["ref.wav", "plain.wav"])
        self.assertEqual(ref["alignment"], "match")
        self.assertIsNone(plain["start_samples"])
        self.assertEqual(plain["alignment"], "unknown")

    def test_exact_scaling(self):
        (self.pack / "other.wav").write_bytes(wave(44100, 4410, 44100))
        row, = self.rows(1, ["other.wav"])
        self.assertEqual(row["errors"], ["sample rate mismatch"])
        self.assertEqual(row["alignment"], "match")

    def test_require_start_keeps_unknown_distinct_from_zero(self):
        self.spec["start_samples"] = 0
        (self.pack / "zero.wav").write_bytes(wave(48000, 4800, 0))
        files = ["zero.wav", "plain.wav"]
        self.assertEqual([r["alignment"] for r in self.rows(0, files)], ["match", "unknown"])
        report = json.loads(self.cli(1, "test.json", "--json", "--require-start"))
        self.assertEqual(report["failed"], 1)
        known, unknown = report["files"]
        self.assertEqual(known["errors"], [])
        self.assertIsNone(unknown["start_samples"])
        self.assertEqual(unknown["alignment"], "unknown")
        self.assertEqual(unknown["errors"], ["start unavailable"])

    def test_precision(self):
        (self.pack / "off.wav").write_bytes(wave(48000, 4799, 48001))
        row, = self.rows(1, ["off.wav"])
        self.assertEqual(row["errors"], ["duration mismatch", "start mismatch"])

    def test_ambiguous_reference(self):
        body = wave(48000, 4800, 48000)[8:]
        (self.pack / "two.wav").write_bytes(chunk(b"RIFF", body + chunk(b"bext", bytes(602))))
        (self.pack / "late.wav").write_bytes(wave(48000, 4800, 86400 * 48000))
        for row in self.rows(0, ["two.wav", "late.wav"]):
            self.assertEqual(row["alignment"], "unknown")

    def test_paths(self):
        bad = ["", "C:/ref.wav", "/ref.wav", "a//b", "CON.wav", "./x", "../x",
               "a?b", "x.", "x ", r"a\b", "a/../b"]
        for row in self.rows(1, bad):
            self.assertEqual(row["errors"], ["nonportable path"])

    def test_duplicates(self):
        rows = self.rows(1, ["ref.wav", "REF.wav", "ref.wav"])
        self.assertEqual(rows[1]["errors"], ["path case collision"])
        self.assertEqual(rows[2]["errors"], ["duplicate path"])

    def test_link(self):
        try:
            (self.pack / "link").symlink_to(self.pack, target_is_directory=True)
        except OSError:
            self.skipTest("cannot create symbolic link")
        row, = self.rows(1, ["link/ref.wav"])
        self.assertEqual(row["errors"], ["link disallowed"])

    def test_data_before_format(self):
        raw = wave(48000, 4800)
        # The silent fixture has a 12-byte header and a 24-byte fmt chunk.
        (self.pack / "reversed.wav").write_bytes(raw[:12] + raw[36:] + raw[12:36])
        row, = self.rows(1, ["reversed.wav"])
        self.assertIn("data before format", row["errors"][0])
        self.assertIsNone(row["channels"])
        self.assertEqual(row["alignment"], "unknown")

    def test_truncated(self):
        (self.pack / "bad.wav").write_bytes(wave(48000, 4800)[:-1])
        row, = self.rows(1, ["bad.wav"])
        self.assertIn("RIFF length mismatch", row["errors"][0])

    def test_invalid_manifest(self):
        for data in ("{", '{"a":1,"a":2}', json.dumps(dict(self.spec, sample_rate=True))):
            (self.pack / "invalid.json").write_text(data)
            self.assertIn("error", json.loads(self.cli(2, "invalid.json", "--json")))
