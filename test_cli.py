import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import wave as wavfile

from examples.make import chunk, wave

ROOT = Path(__file__).resolve().parent


def extensible(*, extra=22, valid=24, mask=0x3F, subtype=1, tail=0x71,
               trim=0, block=24, data_size=4800 * 24):
    # Six silent channels in 32-bit containers. Construct the GUID field by field.
    base = struct.pack("<HHIIHH", 0xFFFE, 6, 48000, 48000 * block, block, 32)
    guid = struct.pack("<IHH8B", subtype, 0, 16, 128, 0, 0, 170, 0, 56, 155, tail)
    fmt = base + struct.pack("<HHI", extra, valid, mask) + guid
    return chunk(b"RIFF", b"WAVE" + chunk(b"fmt ", fmt[:len(fmt) - trim])
                 + chunk(b"data", bytes(data_size)))


def rf64(count=4800, data_bytes=9600, entries=0, start=None):
    raw = wave(48000, 4800, start)
    marker = bytes.fromhex("ffffffff")
    # Replace the final data chunk's size and insert a 36-byte ds64 chunk.
    body = raw[12:].replace(b"data" + struct.pack("<I", 9600), b"data" + marker, 1)
    fields = struct.pack("<QQQI", len(raw) + 36 - 8, data_bytes, count, entries)
    return b"RF64" + marker + b"WAVE" + chunk(b"ds64", fields) + body


class Check(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pack = Path(tmp.name) / "pack"
        subprocess.run([sys.executable, ROOT / "examples/make.py", self.pack], check=True)
        self.spec = json.loads((self.pack / "pass.json").read_text())

    def cli(self, code, filename="pass.json", *args, encoding="utf-8"):
        return self.invoke(code, self.pack / filename, *args, encoding=encoding)

    def invoke(self, code, *args, encoding="utf-8"):
        result = subprocess.run([sys.executable, ROOT / "stempack_check.py", *args],
                                capture_output=True, encoding=encoding, cwd=self.pack.parent,
                                env=dict(os.environ, PYTHONIOENCODING=encoding))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertFalse(result.stderr)
        return result.stdout

    def rows(self, code, files):
        self.spec["files"] = files
        (self.pack / "test.json").write_text(json.dumps(self.spec))
        return json.loads(self.cli(code, "test.json", "--json"))["files"]

    def test_utf8_bom_manifest(self):
        path = self.pack / "bom.json"
        path.write_text(json.dumps(self.spec), encoding="utf-8-sig")
        self.assertEqual(json.loads(self.cli(0, "bom.json", "--json")),
                         json.loads(self.cli(0, "pass.json", "--json")))

    def test_examples_read_only(self):
        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.pack.iterdir()}
        before = snapshot()
        self.assertIn("0/2 failed", self.cli(0))
        failure = self.cli(1, "fail.json")
        self.assertIn("3/3 failed", failure)
        self.assertIn('"wrong.wav"  sample rate mismatch (expected 48000 Hz, got 44100 Hz), '
                      'duration mismatch, start mismatch', failure)
        report = json.loads(self.cli(1, "fail.json", "--json"))
        self.assertEqual(report["failed"], 3)
        self.assertEqual([r["errors"] for r in report["files"]], [
            ["sample rate mismatch", "duration mismatch", "start mismatch"],
            ["missing file"], ["nonportable path"]])
        self.assertEqual(before, snapshot())

    def handoff(self, spec, *options):
        (self.pack / "scan.json").write_text(json.dumps(spec))
        report = json.loads(self.cli(1, "scan.json", "--handoff", "--json", *options))
        return [row["handoff"] for row in report["files"] if "handoff" in row]

    def test_handoff_read_only(self):
        def snapshot():
            return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.pack.iterdir()}
        before = snapshot()
        self.assertNotIn("handoff", self.cli(1, "handoff.json", "--json"))
        self.assertIn('"ref.wav" -> "Lead.wav"', self.cli(1, "handoff.json", "--handoff"))
        report = json.loads(self.cli(1, "handoff.json", "--json", "--handoff"))
        self.assertEqual(report["failed"], 1)
        row = report["files"][0]
        self.assertEqual(row["path"], "Lead.wav")
        self.assertEqual(row["errors"], ["missing file"])
        self.assertEqual(row["alignment"], "unknown")
        self.assertEqual(row["handoff"], {"status": "suggestion", "source": "ref.wav"})
        self.assertEqual(before, snapshot())

    def test_handoff_ambiguity(self):
        spec = dict(self.spec, files=["a.wav", "b.wav", "plain.wav"])
        self.assertEqual(self.handoff(spec), [{"status": "shared candidate"}] * 2)
        spec["channels"] = {"b.wav": 2}
        self.assertEqual(self.handoff(spec), [{"status": "suggestion", "source": "ref.wav"},
                                              {"status": "no match"}])
        (self.pack / "copy.wav").write_bytes(wave(48000, 4800, 48000))
        self.assertEqual(self.handoff(spec)[0], {"status": "ambiguous", "count": 2})
        spec["files"] = ["b.wav", "b.wav"]
        self.assertEqual(self.handoff(spec), [{"status": "conflicting manifest paths"}])

    def test_handoff_sibling_evidence(self):
        folder = self.pack / "Room A"
        folder.mkdir()
        spec = dict(self.spec, start_samples=0, files=["Room A/target.wav"])
        for name, raw in [("bad.wav", b"bad"), ("late.wav", wave(48000, 4800, 1)),
                          ("rate.wav", wave(44100, 4410, 0)), ("short.wav", wave(48000, 4799, 0))]:
            (folder / name).write_bytes(raw)
        self.assertEqual(self.handoff(spec), [{"status": "no match"}])
        (folder / "old.WAV").write_bytes(wave(48000, 4800))
        self.assertEqual(self.handoff(spec), [{"status": "unverified start"}])
        (folder / "old.WAV").write_bytes(wave(48000, 4800, 0))
        self.assertEqual(self.handoff(spec), [{"status": "suggestion", "source": "Room A/old.WAV"}])
        spec["files"] = ["Absent/target.wav"]
        self.assertEqual(self.handoff(spec), [{"status": "folder unavailable"}])

    def test_cross_folder_scope(self):
        spec = dict(self.spec, files=["Room A/Lead.wav", "plain.wav", "ref.wav"])
        (self.pack / "Room A").mkdir()
        source = "Room B/Takes/Café.wav"
        path = self.pack / source
        path.parent.mkdir(parents=True)
        path.write_bytes(wave(48000, 4800, 48000))
        source = next(path.parent.iterdir()).relative_to(self.pack).as_posix()
        before = path.stat().st_mtime_ns, path.read_bytes()
        self.assertEqual(self.handoff(spec), [{"status": "no match"}])
        self.assertEqual(self.handoff(spec, "--cross-folder", "--receipt"),
                         [{"status": "suggestion", "source": source}])
        text = self.cli(1, "scan.json", "--handoff", "--cross-folder")
        self.assertIn(f'"{source}" -> "Room A/Lead.wav"', text)
        self.assertIn("missing file", text)
        self.assertEqual(before, (path.stat().st_mtime_ns, path.read_bytes()))
        self.assertFalse((self.pack / "Room A/Lead.wav").exists())

        sibling = "Room A/Café.wav"
        (self.pack / sibling).write_bytes(path.read_bytes())
        sibling = next((self.pack / "Room A").iterdir()).relative_to(self.pack).as_posix()
        self.assertEqual(self.handoff(spec), [{"status": "suggestion", "source": sibling}])
        self.assertEqual(self.handoff(spec, "--cross-folder"),
                         [{"status": "ambiguous", "count": 2}])

    def test_cross_folder_claims(self):
        spec = dict(self.spec, files=["A/Lead.wav", "B/Lead.wav", "plain.wav"])
        self.assertEqual(self.handoff(spec, "--cross-folder"),
                         [{"status": "shared candidate"}] * 2)
        spec["channels"] = {"B/Lead.wav": 2}
        self.assertEqual(self.handoff(spec, "--cross-folder"),
                         [{"status": "suggestion", "source": "ref.wav"}, {"status": "no match"}])
        spec["files"].remove("plain.wav")
        self.assertEqual(self.handoff(spec, "--cross-folder")[0],
                         {"status": "ambiguous", "count": 2})

    def test_cross_folder_boundary(self):
        # Both sides of the boundary are inside this test's silent fixture pack.
        project = self.pack / "Delivery"
        project.mkdir()
        spec = dict(self.spec, files=["Lead.wav", "../ref.wav"])
        manifest = project / "pack.json"
        manifest.write_text(json.dumps(spec))
        args = ("Delivery/pack.json", "--handoff", "--cross-folder", "--json")
        rows = json.loads(self.cli(1, *args))["files"]
        self.assertEqual(rows[0]["handoff"], {"status": "no match"})
        self.assertNotIn("handoff", rows[1])

    def test_cross_folder_links(self):
        project = self.pack / "Delivery"
        project.mkdir()
        manifest = project / "pack.json"
        manifest.write_text(json.dumps(dict(self.spec, files=["Lead.wav"])))
        args = ("Delivery/pack.json", "--handoff", "--cross-folder", "--json")
        try:
            (project / "loop").symlink_to(self.pack, target_is_directory=True)
            (project / "link.wav").symlink_to(self.pack / "ref.wav")
            (project / "link.json").symlink_to(manifest)
        except OSError:
            self.skipTest("cannot create symbolic link")
        row, = json.loads(self.cli(1, *args))["files"]
        self.assertEqual(row["handoff"], {"status": "no match"})
        self.assertIn("non-link", self.cli(2, "Delivery/link.json", *args[1:]))

    def test_handoff_ignores_links(self):
        try:
            (self.pack / "alias.wav").symlink_to(self.pack / "ref.wav")
        except OSError:
            self.skipTest("cannot create symbolic link")
        spec = dict(self.spec, files=["missing.wav", "plain.wav", "ref.wav"])
        self.assertEqual(self.handoff(spec), [{"status": "no match"}])

    def save_summary(self, name, code, manifest="pass.json", *args):
        path = self.pack / name
        path.write_text(self.cli(code, manifest, "--summary", "--json", *args), encoding="utf-8")
        return path

    def compare(self, code, before, after):
        return json.loads(self.invoke(code, "--compare", before, after, "--json"))

    def test_html_demo(self):
        folder = ROOT / "examples" / "receipts"
        before, after = folder / "before.json", folder / "after.json"
        output = self.pack / "delivery review.html"
        result = self.invoke(1, "--compare", before, after, "--json", "--html", output)
        self.assertEqual(json.loads(result), self.compare(1, before, after))
        page = output.read_text(encoding="utf-8")
        for group in ("new", "resolved", "persistent", "unverified"):
            self.assertEqual(page.count(f'<span class="{group}">{group.title()}</span>'), 1)
        for label in ("Lead vocal.wav", "Room pair.wav", "+1/48 ms", "-50 ms",
                      "Unknown", "No target", "default-src 'none'"):
            self.assertIn(label, page)
        self.assertNotIn("<script", page)

    def test_html_compatible_only_and_no_overwrite(self):
        good = self.save_summary("good.json", 0)
        strict = self.save_summary("strict.json", 1, "pass.json", "--require-start")
        output = self.pack / "report.html"
        for other in (strict, self.pack / "pass.json"):
            error = self.invoke(2, "--compare", good, other, "--html", output, "--json")
            self.assertIn("incompatible", json.loads(error)["error"])
            self.assertFalse(output.exists())
        self.invoke(0, "--compare", good, good, "--html", output)
        for existing in (output, good):
            original = existing.read_bytes()
            self.invoke(2, "--compare", good, good, "--html", existing)
            self.assertEqual(existing.read_bytes(), original)

    def test_html_excludes_free_text(self):
        path = self.save_summary("strict.json", 1, "pass.json", "--require-start")
        data = json.loads(path.read_bytes())
        for row in data["files"]:
            row["path"] = "Café " + row["path"]
            row["errors"] = ["<script>private</script>" for _ in row["errors"]]
        path.write_text(json.dumps(data), encoding="utf-8")
        output = self.pack / "report.html"
        self.invoke(1, "--compare", path, path, "--html", output)
        page = output.read_text(encoding="utf-8")
        self.assertIn("Café plain.wav", page)
        self.assertIn("Start metadata", page)
        self.assertNotIn("private", page)

    def test_compare_revisions(self):
        folder = self.pack / "receipts"
        subprocess.run([sys.executable, ROOT / "examples/revisions.py", folder], check=True)
        before, after = folder / "before.json", folder / "after.json"
        old = before.read_bytes()
        data = json.loads(after.read_bytes())
        data["files"].reverse()
        after.write_text(json.dumps(data), encoding="utf-16")
        current = after.read_bytes()
        report = self.compare(1, before, after)
        self.assertEqual(report, {
            "resolved": [{"path": "ref.wav", "check": "sample_rate"}],
            "persistent": [{"path": "ref.wav", "check": "duration_frames"}],
            "new": [{"path": "ref.wav", "check": "start_samples"}],
            "unverified": []})
        self.assertIn("Persistent  1", self.invoke(1, "--compare", before, after))
        self.assertEqual((old, current), (before.read_bytes(), after.read_bytes()))

    def test_compare_lost_evidence(self):
        good = self.save_summary("good.json", 0)
        ref = self.pack / "ref.wav"
        ref.write_bytes(wave(48000, 4800, 48001))
        late = self.save_summary("late.json", 1)
        ref.write_bytes(wave(48000, 4800))
        unknown = self.save_summary("unknown.json", 0)
        ref.write_bytes(b"unreadable")
        broken = self.save_summary("broken.json", 1)
        issue = [{"path": "ref.wav", "check": "start_samples"}]
        self.assertEqual(self.compare(0, late, good)["resolved"], issue)
        for old, new in [(good, unknown), (late, unknown), (late, broken)]:
            result = self.compare(1, old, new)
            self.assertEqual(result["resolved"], [])
            self.assertEqual(result["unverified"], issue)

    def test_compare_incompatible(self):
        good = self.save_summary("good.json", 0)
        strict = self.save_summary("strict.json", 1, "pass.json", "--require-start")
        other = self.save_summary("other.json", 1, "channels.json")
        spec = dict(self.spec, channels={"ref.wav": 1})
        (self.pack / "changed.json").write_text(json.dumps(spec))
        changed = self.save_summary("targets.json", 0, "changed.json")
        for path in [strict, other, changed]:
            result = self.compare(2, good, path)
            self.assertEqual(list(result), ["error"])
            self.assertIn("incompatible manifest", result["error"])
        invalid = self.pack / "invalid.json"
        data = json.loads(good.read_bytes())
        plain = self.cli(0, "pass.json", "--receipt", "--json")
        for content in ["{", "[]", plain, json.dumps(dict(data, failed=1)),
                        json.dumps(dict(data, schema=99)), json.dumps(dict(data, files=data["files"] * 2))]:
            invalid.write_text(content)
            result = self.compare(2, good, invalid)
            self.assertEqual(list(result), ["error"])
            self.assertIn("incompatible schema", result["error"])

    def test_summary_distinguishes_files_and_checks(self):
        text = self.cli(1, "fail.json", "--summary")
        self.assertIn("Failed checks  5", text)
        self.assertIn("3/3 failed", text)
        output = self.cli(1, "fail.json", "--summary", "--json")
        self.assertEqual(output, self.cli(1, "fail.json", "--summary", "--json"))
        self.assertNotIn("../outside.wav", output)
        report = json.loads(output)
        self.assertEqual(report["failed"], 3)
        self.assertEqual([row["failed_checks"] for row in report["files"]], [
            ["sample_rate", "duration_frames", "start_samples"], ["missing_file"], ["path"]])
        self.assertEqual(report["summary"], {
            "require_start": False, "total_issues": 5, "unknown_starts": 0,
            "by_check": {"sample_rate": 1, "duration_frames": 1, "start_samples": 1,
                         "missing_file": 1, "path": 1}})

    def test_summary_strict_start(self):
        legacy = json.loads(self.cli(1, "channels.json", "--require-start", "--receipt", "--json"))
        self.assertNotIn("summary", legacy)
        self.assertNotIn("failed_checks", legacy["files"][0])
        self.assertEqual(len(legacy["files"][0]["errors"]), 1)
        strict = json.loads(self.cli(1, "channels.json", "--require-start", "--summary", "--json"))
        self.assertEqual(strict["failed"], 1)
        self.assertEqual(strict["files"][0]["failed_checks"], ["channels", "start_unavailable"])
        self.assertEqual(strict["summary"]["total_issues"], 2)
        self.assertTrue(strict["summary"]["require_start"])
        self.assertEqual(strict["summary"]["unknown_starts"], 1)

    def test_summary_optional_and_unreadable(self):
        passing = json.loads(self.cli(0, "pass.json", "--summary", "--json"))
        self.assertEqual(passing["summary"]["unknown_starts"], 1)
        self.assertEqual(passing["summary"]["total_issues"], 0)
        self.assertEqual(passing["files"][1]["failed_checks"], [])
        for name in self.spec["files"]:
            (self.pack / name).write_bytes(b"bad header")
        bad = json.loads(self.cli(1, "pass.json", "--summary", "--json", "--require-start"))
        self.assertEqual(bad["summary"]["by_check"], {"unreadable": 2})
        self.assertEqual(bad["summary"]["unknown_starts"], 0)

    def test_receipt_mixed_rates(self):
        self.assertIn("Expected  48000 Hz | 4800 frames | BWF start 48000 samples",
                      self.cli(1, "fail.json", "--receipt"))
        self.assertIn("44100 Hz | 2205 frames (-50 ms) | BWF start 88200 samples (+1000 ms)",
                      self.cli(1, "fail.json", "--receipt"))
        output = self.cli(1, "fail.json", "--receipt", "--json")
        report = json.loads(output)
        self.assertEqual(report["failed"], 3)
        wrong, missing, invalid = report["files"]
        self.assertEqual(wrong["duration_delta_ms"], "-50")
        self.assertEqual(wrong["start_delta_ms"], "1000")
        self.assertIsNone(missing["duration_delta_ms"])
        self.assertIsNone(invalid["start_delta_ms"])
        self.assertNotIn("../outside.wav", output)
        self.assertNotIn("duration_delta_ms", self.cli(1, "fail.json", "--json"))

    def test_receipt_precision_and_unknown(self):
        (self.pack / "ref.wav").write_bytes(wave(48000, 4801, 47999))
        ref, plain = json.loads(self.cli(1, "pass.json", "--receipt", "--json"))["files"]
        self.assertEqual(ref["duration_delta_ms"], "1/48")
        self.assertEqual(ref["start_delta_ms"], "-1/48")
        self.assertEqual(plain["duration_delta_ms"], "0")
        self.assertIsNone(plain["start_delta_ms"])
        self.assertIn("BWF start unknown", self.cli(1, "pass.json", "--receipt"))

    def test_receipt_portability(self):
        args = ("handoff.json", "--handoff", "--receipt", "--json")
        first = self.cli(1, *args)
        self.assertEqual(first, self.cli(1, *args))
        self.assertEqual(json.loads(first)["files"][0]["handoff"]["source"], "ref.wav")
        self.assertNotIn(str(self.pack), first)
        private = "/private/path.wav"
        spec = dict(self.spec, files=[private], channels={private: 1})
        (self.pack / "invalid.json").write_text(json.dumps(spec))
        for flags in ([], ["--json"]):
            self.assertNotIn("private", self.cli(1, "invalid.json", "--receipt", *flags))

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

    def test_sample_rate_diagnostic(self):
        self.spec.update(sample_rate=96000, duration_frames=9600, start_samples=96000)
        row, = self.rows(1, ["ref.wav"])
        self.assertEqual(row["errors"], ["sample rate mismatch"])
        self.assertEqual(row["sample_rate"], 48000)
        self.assertIn('"ref.wav"  sample rate mismatch (expected 96000 Hz, got 48000 Hz)'
                      '  alignment=match', self.cli(1, "test.json"))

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

    def test_unicode_handoff(self):
        names = ["Room A/Lead 01.wav", "Room A/Café 02.wav", "Room A/声 03.wav"]
        (self.pack / "Room A").mkdir()
        for name in names:
            (self.pack / name).write_bytes(wave(48000, 4800, 48000))
        spec = dict(self.spec, files=names, channels={names[2]: 1})
        (self.pack / "pack.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        text = self.cli(0, "pack.json")
        for name in names:
            self.assertIn(f'"{name}"  OK  alignment=match', text)
        escaped = self.cli(0, "pack.json", encoding="ascii")
        self.assertIn(r'Room A/\u58f0 03.wav', escaped)
        report = json.loads(self.cli(0, "pack.json", "--json", encoding="ascii"))
        self.assertEqual([row["path"] for row in report["files"]], names)
        self.assertIn("ERROR", self.cli(2, "不存在.json", encoding="ascii"))

    def test_unicode_path_guards(self):
        bad = ["COM¹.wav", "a\u202eb.wav", "声" * 86, "a\u0000b"]
        for row in self.rows(1, bad):
            self.assertEqual(row["errors"], ["nonportable path"])
        rows = self.rows(1, ["Café.wav", "Cafe\u0301.wav", "CAFÉ.wav"])
        self.assertEqual(rows[1]["errors"], ["path normalization collision"])
        self.assertEqual(rows[2]["errors"], ["path case collision"])
        rows = self.rows(1, ["Café/ref.wav", "Cafe\u0301/plain.wav"])
        self.assertEqual(rows[1]["errors"], ["path normalization collision"])

    def test_unicode_on_disk(self):
        folder = self.pack / "Room A"
        folder.mkdir()
        composed, decomposed = "Café.wav", "Cafe\u0301.wav"
        (folder / decomposed).write_bytes(wave(48000, 4800, 48000))
        stored, = os.listdir(folder)
        self.assertIn(stored, (composed, decomposed))
        alternate = composed if stored == decomposed else decomposed
        exact, alias = f"Room A/{stored}", f"Room A/{alternate}"

        # Some filesystems resolve both spellings to the same directory entry.
        expected = "incorrect path spelling" if (self.pack / alias).exists() else "missing file"
        wrong, = self.rows(1, [alias])
        self.assertEqual(wrong["errors"], [expected])
        self.assertIsNone(wrong["duration_frames"])
        first, second = self.rows(1, [exact, alias])
        self.assertEqual(first["errors"], [])
        self.assertEqual(first["alignment"], "match")
        self.assertEqual(second["errors"], ["path normalization collision"])

    def test_wrong_case_without_collision(self):
        # A case-insensitive filesystem can resolve the file despite the typo.
        name = "REF.wav"
        expected = "incorrect path spelling" if (self.pack / name).exists() else "missing file"
        row, = self.rows(1, [name])
        self.assertEqual(row["errors"], [expected])
        self.assertIsNone(row["duration_frames"])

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

    def test_float_headers(self):
        base = struct.pack("<HHIIHH", 3, 2, 48000, 384000, 8, 32)
        fact = chunk(b"fact", struct.pack("<I", 4800))
        for suffix in (b"", bytes(2)):
            raw = chunk(b"RIFF", b"WAVE" + chunk(b"fmt ", base + suffix)
                        + fact + chunk(b"data", bytes(4800 * 8)))
            path = self.pack / "float.wav"
            path.write_bytes(raw)
            (self.pack / "six.wav").write_bytes(extensible(subtype=3, valid=32))
            rows = self.rows(0, ["float.wav", "six.wav", "ref.wav"])
            self.assertEqual([r["channels"] for r in rows], [2, 6, 1])
            self.assertEqual([r["duration_frames"] for r in rows], [4800] * 3)
            self.assertEqual([r["alignment"] for r in rows], ["unknown", "unknown", "match"])
            self.assertEqual(path.read_bytes(), raw)

    def test_float_fact(self):
        fmt = chunk(b"fmt ", struct.pack("<HHIIHH", 3, 2, 48000, 384000, 8, 32))
        data = chunk(b"data", bytes(4800 * 8))
        path = self.pack / "float.wav"
        for count in (0, 4799, 4800, 0xFFFFFFFF):
            fact = chunk(b"fact", struct.pack("<I", count))
            path.write_bytes(chunk(b"RIFF", b"WAVE" + fmt + data + fact))
            invalid = count not in (0, 4800)
            row, = self.rows(int(invalid), [path.name])
            if invalid:
                self.assertIn(f"fact declares {count} frames, data contains 4800", row["errors"][0])
                self.assertIsNone(row["duration_frames"])

        duplicate = chunk(b"fact", struct.pack("<I", 4800)) * 2
        for bad in (chunk(b"fact", bytes(3)), duplicate):
            path.write_bytes(chunk(b"RIFF", b"WAVE" + fmt + bad + data))
            row, = self.rows(1, [path.name])
            self.assertIn("short or duplicate fact", row["errors"][0])

        # FFmpeg writes the RF64 placeholder in both fact and data.
        marker = bytes.fromhex("ffffffff")
        body = fmt + chunk(b"fact", marker) + b"data" + marker + data[8:]
        fields = struct.pack("<QQQI", 40 + len(body), 4800 * 8, 4800, 0)
        path.write_bytes(b"RF64" + marker + b"WAVE" + chunk(b"ds64", fields) + body)
        row, = self.rows(0, [path.name])
        self.assertEqual(row["duration_frames"], 4800)

    def test_bad_float_headers(self):
        for bits, block, suffix, reason in (
            (16, 4, b"", "32-bit IEEE float"),
            (64, 16, b"", "32-bit IEEE float"),
            (32, 4, b"", "PCM layout"),
            (32, 8, bytes(1), "format extension"),
            (32, 8, bytes([1, 0]), "format extension"),
        ):
            with self.subTest(bits=bits, block=block, suffix=suffix):
                fmt = struct.pack("<HHIIHH", 3, 2, 48000, 48000 * block, block, bits)
                raw = chunk(b"RIFF", b"WAVE" + chunk(b"fmt ", fmt + suffix)
                            + chunk(b"data", bytes(4800 * block)))
                (self.pack / "bad.wav").write_bytes(raw)
                row, = self.rows(1, ["bad.wav"])
                self.assertIn(reason, row["errors"][0])
                self.assertIsNone(row["duration_frames"])

    def test_extensible_pcm(self):
        self.spec["channels"] = {"six.wav": 6}
        for settings in ({}, {"valid": 32, "mask": 0}):
            with self.subTest(settings=settings):
                (self.pack / "six.wav").write_bytes(extensible(**settings))
                row, = self.rows(0, ["six.wav"])
                self.assertEqual(row["duration_frames"], 4800)
                self.assertEqual(row["channels"], 6)
                self.assertEqual(row["alignment"], "unknown")

    def test_bad_extensible_pcm(self):
        cases = [
            ({"trim": 1}, "short extensible"),
            ({"extra": 21}, "extension length"),
            ({"extra": 23}, "extension length"),
            ({"subtype": 3}, "32-bit IEEE float"),
            ({"subtype": 3, "valid": 33}, "32-bit IEEE float"),
            ({"tail": 0}, "unsupported WAV subtype"),
            ({"valid": 0}, "precision"),
            ({"valid": 33}, "precision"),
            ({"mask": 3}, "speaker mask"),
            ({"mask": 0x4001F}, "speaker mask"),
            ({"block": 18}, "PCM layout"),
            ({"data_size": 23}, "PCM layout"),
        ]
        for settings, reason in cases:
            with self.subTest(settings=settings):
                (self.pack / "bad.wav").write_bytes(extensible(**settings))
                row, = self.rows(1, ["bad.wav"])
                self.assertIn(reason, row["errors"][0])
                self.assertIsNone(row["channels"])
                self.assertEqual(row["alignment"], "unknown")

    def test_rf64(self):
        path = self.pack / "small.wav"
        for count in (0, 4800):
            raw = rf64(count=count, start=48000)
            path.write_bytes(raw)
            row, = self.rows(0, [path.name])
            self.assertEqual(row["duration_frames"], 4800)
            self.assertEqual(row["alignment"], "match")
            self.assertEqual(path.read_bytes(), raw)

    def test_bad_rf64(self):
        raw = rf64()
        cases = [
            (raw[:12] + raw[48:], "leading"),
            (raw[:23], "truncated ds64"),
            (raw[:4] + bytes(4) + raw[8:], "RF64 size marker"),
            (raw[:20] + bytes(4) + raw[24:], "length mismatch"),
            (rf64(data_bytes=2**40), "truncated chunk"),
            (rf64(count=4799), "sample count"),
            (rf64(entries=1), "size table"),
            (raw[:48] + b"ds64" + raw[52:], "duplicate ds64"),
            (raw[:76] + bytes(4) + raw[80:], "data size marker"),
        ]
        for content, reason in cases:
            with self.subTest(reason=reason):
                (self.pack / "bad.wav").write_bytes(content)
                row, = self.rows(1, ["bad.wav"])
                self.assertIn(reason, row["errors"][0])
                self.assertIsNone(row["duration_frames"])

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

    def test_manifest_key_diagnostics(self):
        typo = dict(self.spec, sample_rates=self.spec["sample_rate"])
        del typo["sample_rate"]
        cases = [
            ("[]", "manifest must be a JSON object"),
            ('{"files":[],"files":[]}', 'duplicate manifest key "files"'),
            (json.dumps(dict(self.spec, channel={})), 'unknown keys ["channel"]'),
            (json.dumps(typo), 'missing required keys ["sample_rate"], unknown keys ["sample_rates"]'),
            ('{"files":[]}', 'missing required keys ["duration_frames", "sample_rate", "start_samples"]'),
        ]
        for data, message in cases:
            with self.subTest(data=data):
                (self.pack / "invalid.json").write_text(data)
                self.assertEqual(self.cli(2, "invalid.json").strip(), "ERROR " + message)
                report = json.loads(self.cli(2, "invalid.json", "--json"))
                self.assertEqual(report, {"error": message})

    def test_invalid_manifest(self):
        for data in ("{", '{"a":1,"a":2}', json.dumps(dict(self.spec, sample_rate=True))):
            (self.pack / "invalid.json").write_text(data)
            self.assertIn("error", json.loads(self.cli(2, "invalid.json", "--json")))
