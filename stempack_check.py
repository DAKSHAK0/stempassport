"""Read-only integer PCM and float WAV stem validator."""
import argparse
from collections import Counter
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import unicodedata


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate manifest key {json.dumps(key)}")
        result[key] = value
    return result


def manifest(path):
    return validate_spec(json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique))


def validate_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError("manifest must be a JSON object")
    required = {"sample_rate", "duration_frames", "start_samples", "files"}
    missing = required - spec.keys()
    unknown = spec.keys() - required - {"channels"}
    problems = []
    if missing:
        problems.append("missing required keys " + json.dumps(sorted(missing)))
    if unknown:
        problems.append("unknown keys " + json.dumps(sorted(unknown)))
    if problems:
        raise ValueError(", ".join(problems))
    for key in ("sample_rate", "duration_frames", "start_samples"):
        if type(spec[key]) is not int or spec[key] < (0 if key == "start_samples" else 1):
            raise ValueError(f"invalid {key}")
    if spec["start_samples"] >= 86400 * spec["sample_rate"]:
        raise ValueError("start_samples exceeds one day")
    files = spec["files"]
    if not isinstance(files, list) or not files or not all(isinstance(p, str) for p in files):
        raise ValueError("files must be a nonempty list of strings")
    channels = spec.get("channels", {})
    if not isinstance(channels, dict) or channels.keys() - set(files):
        raise ValueError("channels must map listed file paths to channel counts")
    if any(type(n) is not int or not 1 <= n <= 65535 for n in channels.values()):
        raise ValueError("channel counts must be integers from 1 to 65535")
    return spec


def portable(name):
    for part in name.split("/"):
        if not part or part.endswith((" ", ".")):
            return False
        if any(c not in "_.() -" and not c.isalpha() and not c.isdecimal()
               and not unicodedata.category(c).startswith("M") for c in part):
            return False
        if len(part.encode("utf-8")) > 255:
            return False
        base = part.split(".")[0].rstrip().upper()
        if re.fullmatch(r"CON|AUX|PRN|NUL|COM[1-9]|LPT[1-9]", base):
            return False
    return True


FLOAT_SUBTYPE = bytes.fromhex("03000000 0000 1000 8000 00aa00389b71")
PCM_SUBTYPE = bytes.fromhex("01000000 0000 1000 8000 00aa00389b71")


def read_format(stream, length):
    codec, channels, rate, byte_rate, block, bits = struct.unpack("<HHIIHH", stream.read(16))
    valid = bits
    if codec == 0xFFFE:  # WAVE_FORMAT_EXTENSIBLE
        if length < 40:
            raise ValueError("short extensible format")
        extra, valid, mask, subtype = struct.unpack("<HHI16s", stream.read(24))
        if extra != length - 18:
            raise ValueError("inconsistent format extension length")
        if subtype not in (PCM_SUBTYPE, FLOAT_SUBTYPE):
            raise ValueError("unsupported WAV subtype")
        codec = 3 if subtype == FLOAT_SUBTYPE else 1
        if codec == 1 and not 1 <= valid <= bits:
            raise ValueError("invalid PCM precision")
        # Zero leaves speaker positions unspecified. Only standard positions are supported.
        if mask and (mask & ~0x3FFFF or mask.bit_count() != channels):
            raise ValueError("invalid speaker mask")
    elif codec == 3:
        # Classic float writers use either the base format or a zero-length extension.
        if length != 16 and (length != 18 or stream.read(2) != bytes(2)):
            raise ValueError("invalid float format extension")
    elif codec != 1:
        raise ValueError("expected integer PCM or IEEE float WAV")
    if codec == 3 and (bits != 32 or valid != 32):
        raise ValueError("expected 32-bit IEEE float")
    if bits not in (8, 16, 24, 32):
        raise ValueError("unsupported PCM container width")
    return codec, channels, rate, byte_rate, block, bits


def read_ds64(stream, size):
    """Read only the fixed RF64 size fields, never an arbitrary size table."""
    if stream.read(8) != b"ds64\x1c\x00\x00\x00":
        raise ValueError("expected leading 28-byte ds64 chunk")
    fields = stream.read(28)
    if len(fields) != 28:
        raise ValueError("truncated ds64")
    riff_bytes, data_bytes, frames, entries = struct.unpack("<QQQI", fields)
    if entries:
        raise ValueError("unsupported ds64 size table")
    if riff_bytes + 8 != size:
        raise ValueError("RF64 length mismatch")
    return data_bytes, frames


def read_wave(stream):
    """Walk RIFF chunks without loading sample data."""
    size = os.fstat(stream.fileno()).st_size
    header = stream.read(12)
    if len(header) != 12 or header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
        raise ValueError("expected RIFF or RF64 WAVE")
    rf64 = header[:4] == b"RF64"
    if rf64:
        if header[4:8] != bytes.fromhex("ffffffff"):
            raise ValueError("missing RF64 size marker")
        data_bytes, frames = read_ds64(stream, size)
    elif int.from_bytes(header[4:8], "little") + 8 != size:
        raise ValueError("RIFF length mismatch")

    fmt = data_size = start = fact = None
    references = 0
    while stream.tell() < size:
        if size - stream.tell() < 8:
            raise ValueError("short chunk header")
        tag, length = struct.unpack("<4sI", stream.read(8))
        if rf64:
            if tag == b"ds64":
                raise ValueError("duplicate ds64")
            if tag == b"data":
                if length != 0xFFFFFFFF:
                    raise ValueError("missing RF64 data size marker")
                length = data_bytes
            elif length == 0xFFFFFFFF:
                raise ValueError("unsupported RF64 chunk size marker")
        end = stream.tell() + length + length % 2
        if end > size:
            raise ValueError("truncated chunk or missing pad byte")
        if tag == b"fmt ":
            if fmt is not None or length < 16:
                raise ValueError("invalid or duplicate format")
            fmt = read_format(stream, length)
        elif tag == b"data":
            if fmt is None:
                raise ValueError("data before format")
            if data_size is not None:
                raise ValueError("multiple data chunks")
            data_size = length
        elif tag == b"fact":
            if fact is not None or length < 4:
                raise ValueError("short or duplicate fact chunk")
            fact = int.from_bytes(stream.read(4), "little")
        elif tag == b"bext":
            references += 1
            if length >= 602:
                stream.seek(338, 1)
                offset, version = struct.unpack("<QH", stream.read(10))
                if version <= 2:
                    start = offset
        stream.seek(end)

    if fmt is None or data_size is None:
        raise ValueError("missing format or data")
    codec, channels, rate, byte_rate, block, bits = fmt
    if (not channels or not rate or block != channels * (bits // 8)
            or byte_rate != rate * block or data_size % block):
        raise ValueError("inconsistent PCM layout")
    if rf64 and frames and frames != data_size // block:
        raise ValueError("ds64 sample count mismatch")
    # RF64 writers may redirect the fact count to the checked ds64 fields.
    if codec == 3 and fact and not (rf64 and fact == 0xFFFFFFFF):
        if fact != data_size // block:
            raise ValueError(f"fact declares {fact} frames, data contains {data_size // block}")
    if references != 1 or start is None or start >= rate * 86400:
        start = None
    return rate, data_size // block, start, channels


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))


def record_failure(row, check, message):
    row["errors"].append(message)
    if "failed_checks" in row:
        row["failed_checks"].append(check)


def inspect(root, name, spec, spellings, listed, directories, *, scanning=False, summary=False):
    row = dict(path=name, channels=None, sample_rate=None, duration_frames=None,
               start_samples=None, alignment="unknown", errors=[])
    if summary:
        row["failed_checks"] = []
    if not portable(name):
        record_failure(row, "path", "nonportable path")
        return row
    path = root
    try:
        for part in name.split("/"):
            path /= part
            key = unicodedata.normalize("NFC", str(path).casefold())
            original = spellings.setdefault(key, str(path))
            if original != str(path):
                if unicodedata.normalize("NFC", original) == unicodedata.normalize("NFC", str(path)):
                    record_failure(row, "path", "path normalization collision")
                else:
                    record_failure(row, "path", "path case collision")
                return row
        if name in listed:
            record_failure(row, "path", "duplicate path")
            return row
        listed.add(name)
        path = root
        for part in name.split("/"):
            path /= part
            info = path.lstat()
            if is_link(info):
                record_failure(row, "path", "link disallowed")
                return row
            if os.name == "nt" or sys.platform == "darwin":
                if path.parent not in directories:
                    directories[path.parent] = set(os.listdir(path.parent))
                if part in directories[path.parent]:
                    continue
                record_failure(row, "path", "incorrect path spelling")
                return row
        if not stat.S_ISREG(info.st_mode):
            record_failure(row, "path", "expected regular file")
            return row
        with path.open("rb") as stream:
            rate, frames, start, channels = read_wave(stream)
    except (FileNotFoundError, NotADirectoryError):
        if scanning:
            raise
        record_failure(row, "missing_file", "missing file")
        return row
    except (OSError, ValueError, struct.error) as exc:
        if scanning and isinstance(exc, OSError):
            raise
        record_failure(row, "unreadable", f"cannot read WAV ({getattr(exc, 'strerror', None) or exc})")
        return row

    row.update(sample_rate=rate, duration_frames=frames, start_samples=start, channels=channels)
    return check_metadata(row, spec)


def check_metadata(row, spec):
    rate, frames = row["sample_rate"], row["duration_frames"]
    start, channels = row["start_samples"], row["channels"]
    target = spec.get("channels", {}).get(row["path"])
    if target is not None and channels != target:
        record_failure(row, "channels", f"channel count mismatch (expected {target}, got {channels})")
    expected = spec["sample_rate"]
    if rate != expected:
        record_failure(row, "sample_rate", "sample rate mismatch")
    if frames * expected != spec["duration_frames"] * rate:
        record_failure(row, "duration_frames", "duration mismatch")
    if start is not None:
        aligned = start * expected == spec["start_samples"] * rate
        row["alignment"] = "match" if aligned else "mismatch"
        if not aligned:
            record_failure(row, "start_samples", "start mismatch")
    return row


def find_candidates(root, parent, spec, listed, directories, recursive):
    """Read each eligible header once. Propagate scan failures rather than break ties."""
    pending = [parent]
    candidates = []
    while pending:
        folder = pending.pop()
        directory = root / folder
        if directory not in directories:
            directories[directory] = set(os.listdir(directory))
        for entry in directories[directory]:
            if not portable(entry):
                continue
            name = f"{folder}/{entry}" if folder else entry
            if recursive:
                info = (directory / entry).lstat()
                if is_link(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(name)
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
            if not entry.lower().endswith((".wav", ".wave", ".bwf", ".rf64")):
                continue
            if unicodedata.normalize("NFC", name.casefold()) in listed:
                continue
            candidate = inspect(root, name, spec, {}, set(), directories, scanning=recursive)
            if not candidate["errors"]:
                candidates.append(candidate)
    return candidates


def handoff(root, rows, spec, directories, cross_folder=False):
    """Annotate missing rows only. A suggestion never clears validation errors."""
    missing = [row for row in rows if row["errors"] == ["missing file"]]
    if not missing:
        return
    if any(error in {"duplicate path", "path case collision", "path normalization collision"}
           for row in rows for error in row["errors"]):
        for row in missing:
            row["handoff"] = {"status": "conflicting manifest paths"}
        return

    listed = {unicodedata.normalize("NFC", name.casefold()) for name in spec["files"]}
    folders = {}
    claims = Counter()
    for row in missing:
        parent = "" if cross_folder else row["path"].rpartition("/")[0]
        if parent not in folders:
            try:
                folders[parent] = find_candidates(root, parent, spec, listed, directories,
                                                  cross_folder)
            except OSError:
                folders[parent] = None

        if folders[parent] is None:
            status = "project scan incomplete" if cross_folder else "folder unavailable"
            row["handoff"] = {"status": status}
            continue
        channels = spec.get("channels", {}).get(row["path"])
        matches = [item for item in folders[parent]
                   if channels is None or item["channels"] == channels]
        claims.update(item["path"] for item in matches)
        if not matches:
            row["handoff"] = {"status": "no match"}
        elif len(matches) > 1:
            row["handoff"] = {"status": "ambiguous", "count": len(matches)}
        elif matches[0]["alignment"] == "unknown":
            row["handoff"] = {"status": "unverified start"}
        else:
            row["handoff"] = {"status": "suggestion", "source": matches[0]["path"]}

    # A file shared with another missing row is ambiguous even if that row
    # also has other options. Never break ties using directory order.
    for row in missing:
        source = row["handoff"].get("source")
        if source and claims[source] > 1:
            row["handoff"] = {"status": "shared candidate"}


def offset_ms(row, spec, key):
    """Exact observed minus expected time, even when the sample rates differ."""
    if row[key] is None:
        return None
    observed = Fraction(row[key], row["sample_rate"])
    target = Fraction(spec[key], spec["sample_rate"])
    return str(1000 * (observed - target))


def receipt_rows(rows, spec):
    for index, row in enumerate(rows, 1):
        # Avoid sharing an absolute, traversing or otherwise unsafe manifest path.
        if "nonportable path" in row["errors"]:
            row["path"] = f"<invalid path #{index}>"
        row["duration_delta_ms"] = offset_ms(row, spec, "duration_frames")
        row["start_delta_ms"] = offset_ms(row, spec, "start_samples")


def print_observed(row):
    if row["sample_rate"] is None:
        print("  Observed  unavailable")
        return

    def delta(value):
        return ("+" if value != "0" and not value.startswith("-") else "") + value + " ms"

    start = "unknown"
    if row["start_samples"] is not None:
        start = f"{row['start_samples']} samples ({delta(row['start_delta_ms'])})"
    print(f"  Observed  {row['sample_rate']} Hz | {row['duration_frames']} frames "
          f"({delta(row['duration_delta_ms'])}) | BWF start {start}")


def summarize(rows, require_start):
    counts = Counter(check for row in rows for check in row["failed_checks"])
    return dict(require_start=require_start, total_issues=counts.total(),
                by_check=dict(sorted(counts.items())),
                unknown_starts=sum(row["sample_rate"] is not None and row["start_samples"] is None
                                   for row in rows))


def validate_saved_row(row, spec, strict):
    """Check recorded evidence without opening any paths from the receipt."""
    checks, errors = row["failed_checks"], row["errors"]
    if not isinstance(checks, list) or not isinstance(errors, list) or len(checks) != len(errors):
        raise ValueError
    if not all(isinstance(message, str) and message for message in errors):
        raise ValueError
    rate, frames = row["sample_rate"], row["duration_frames"]
    start, channels = row["start_samples"], row["channels"]
    if rate is None:
        if (checks not in (["missing_file"], ["unreadable"], ["path"])
                or any(v is not None for v in (frames, start, channels))
                or row["alignment"] != "unknown"):
            raise ValueError
    else:
        if (type(rate) is not int or rate <= 0 or type(frames) is not int or frames < 0
                or type(channels) is not int or not 1 <= channels <= 65535
                or (start is not None and (type(start) is not int or not 0 <= start < 86400 * rate))):
            raise ValueError
        verified = check_metadata(dict(row, errors=[], failed_checks=[], alignment="unknown"), spec)
        if strict and start is None:
            verified["failed_checks"].append("start_unavailable")
        if checks != verified["failed_checks"] or row["alignment"] != verified["alignment"]:
            raise ValueError
    if (row["duration_delta_ms"] != offset_ms(row, spec, "duration_frames")
            or row["start_delta_ms"] != offset_ms(row, spec, "start_samples")):
        raise ValueError


def load_summary(path):
    try:
        report = json.loads(path.read_bytes(), object_pairs_hook=unique)
        if set(report) != {"expected", "files", "failed", "summary"}:
            raise ValueError
        rows = report["files"]
        strict = report["summary"]["require_start"]
        if (type(strict) is not bool or not isinstance(rows, list)
                or not isinstance(report["expected"], dict) or "files" in report["expected"]):
            raise ValueError
        names = [row["path"] for row in rows]
        spec = validate_spec(dict(report["expected"], files=names))
        if len(set(names)) != len(names) or not all(map(portable, names)):
            raise ValueError
        for row in rows:
            validate_saved_row(row, spec, strict)
        if (type(report["failed"]) is not int
                or report["failed"] != sum(bool(row["errors"]) for row in rows)
                or report["summary"] != summarize(rows, strict)):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise ValueError("incompatible schema: use --summary --json with unique, portable paths") from None
    return report["expected"], strict, {row["path"]: row for row in rows}


def compare_receipts(paths, as_json, html_path=None):
    old_spec, old_strict, old = load_summary(paths[0])
    spec, strict, current = load_summary(paths[1])
    if old_spec != spec or old.keys() != current.keys():
        raise ValueError("incompatible manifest: expected targets or file paths differ")
    if old_strict != strict:
        raise ValueError("incompatible manifest: --require-start policies differ")

    changes = {"resolved": [], "persistent": [], "new": [], "unverified": []}
    for name in sorted(current):
        previous = set(old[name]["failed_checks"])
        row = current[name]
        present = set(row["failed_checks"])
        if (not strict and old[name]["alignment"] == "match"
                and row["sample_rate"] is not None and row["start_samples"] is None):
            changes["unverified"].append({"path": name, "check": "start_samples"})
        for check in sorted(previous | present):
            if check in present:
                group = "persistent" if check in previous else "new"
            elif row["sample_rate"] is None or (
                    check in ("start_samples", "start_unavailable") and row["start_samples"] is None):
                group = "unverified"
            else:
                group = "resolved"
            changes[group].append({"path": name, "check": check})
    if html_path:
        from handoff_html import render
        page = render(spec, strict, old, current, changes)
        with html_path.open("x", encoding="utf-8", newline="\n") as output:
            output.write(page)
    if as_json:
        print(json.dumps(changes, indent=2))
    else:
        for group, issues in changes.items():
            print(f"{group.capitalize()}  {len(issues)}")
            for item in issues:
                print(f"  {json.dumps(item['path'], ensure_ascii=False)}  {item['check']}")
    return int(any(changes[key] for key in ("persistent", "new", "unverified")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BEFORE", "AFTER"),
                        help="compare saved --summary --json receipts without reading stems")
    parser.add_argument("--html", type=Path, metavar="FILE",
                        help="with --compare, create a new standalone HTML report")
    parser.add_argument("manifest", nargs="?", type=Path, help="JSON file relative to which stems are resolved")
    parser.add_argument("--json", action="store_true", help="emit machine-readable results")
    parser.add_argument("--require-start", action="store_true",
                        help="fail files with unknown start metadata")
    parser.add_argument("--handoff", action="store_true",
                        help="look for possible renames beside missing files (dry run only)")
    parser.add_argument("--cross-folder", action="store_true",
                        help="with --handoff, search the manifest folder and its subfolders")
    parser.add_argument("--receipt", action="store_true",
                        help="include header measurements and exact timing differences")
    parser.add_argument("--summary", action="store_true",
                        help="include a receipt and count independent failures by check")
    args = parser.parse_args()
    if args.compare:
        if any((args.manifest, args.summary, args.receipt, args.require_start,
                args.handoff, args.cross_folder)):
            parser.error("--compare accepts only two receipts, --json and --html FILE")
    elif args.html:
        parser.error("--html requires --compare BEFORE AFTER")
    elif not args.manifest:
        parser.error("a manifest or --compare BEFORE AFTER is required")
    if args.summary:
        args.receipt = True
    if args.cross_folder and not args.handoff:
        parser.error("--cross-folder requires --handoff")
    # Redirected output on Windows may use a legacy code page.
    sys.stdout.reconfigure(errors="backslashreplace")
    try:
        if args.compare:
            return compare_receipts(args.compare, args.json, args.html)
        if args.cross_folder and (is_link(args.manifest.parent.lstat())
                                  or is_link(args.manifest.lstat())):
            raise ValueError("cross-folder search requires a non-link root and manifest")
        spec = manifest(args.manifest)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"error": str(exc)}) if args.json else f"ERROR {exc}")
        return 2

    spellings, listed, directories = {}, set(), {}
    rows = [inspect(args.manifest.parent, name, spec, spellings, listed, directories,
                    summary=args.summary)
            for name in spec["files"]]
    if args.handoff:
        handoff(args.manifest.parent, rows, spec, directories, args.cross_folder)
    if args.require_start:
        for row in rows:
            if row["sample_rate"] is not None and row["start_samples"] is None:
                if args.summary or not row["errors"]:
                    record_failure(row, "start_unavailable", "start unavailable")
    failures = sum(bool(row["errors"]) for row in rows)
    if args.receipt:
        receipt_rows(rows, spec)
    summary = summarize(rows, args.require_start) if args.summary else None
    if args.json:
        expected = {k: v for k, v in spec.items() if k != "files"}
        if args.receipt and "channels" in expected:
            expected["channels"] = {k: v for k, v in spec["channels"].items() if portable(k)}
        report = dict(expected=expected, failed=failures, files=rows)
        if summary:
            report["summary"] = summary
        print(json.dumps(report, indent=2))
    else:
        if args.receipt:
            print("StemPack Check | Handoff receipt")
            print(f"Expected  {spec['sample_rate']} Hz | {spec['duration_frames']} frames "
                  f"| BWF start {spec['start_samples']} samples")
        for row in rows:
            outcome = ", ".join(
                f"{error} (expected {spec['sample_rate']} Hz, got {row['sample_rate']} Hz)"
                if error == "sample rate mismatch" else error
                for error in row["errors"]
            ) or "OK"
            name = json.dumps(row["path"], ensure_ascii="nonportable path" in row["errors"])
            print(f"{name}  {outcome}  alignment={row['alignment']}")
            if args.receipt:
                print_observed(row)
            if "handoff" in row:
                report = row["handoff"]
                if "source" in report:
                    source = json.dumps(report["source"], ensure_ascii=False)
                    print(f"  Possible rename (dry run)  {source} -> {name}")
                elif "count" in report:
                    print(f"  No rename proposed ({report['count']} candidates)")
                else:
                    print(f"  No rename proposed ({report['status']})")
        if summary:
            policy = "required" if summary["require_start"] else "optional"
            print(f"Failed checks  {summary['total_issues']}")
            for check, count in summary["by_check"].items():
                print(f"  {check}  {count}")
            print(f"Unknown starts in readable files  {summary['unknown_starts']} (start {policy})")
        print(f"{failures}/{len(rows)} failed")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
