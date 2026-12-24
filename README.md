# StemPack Check

Check a folder of integer PCM or 32-bit float WAV stems before handing it off. The CLI
reads local manifests and headers without editing media or contacting a service.
It prints to stdout by default. Python 3.10+ and the standard library are sufficient.

## One-minute demo · Compare two deliveries

**Turn two saved receipts into one offline HTML report that shows which checks
changed and exactly how far each Broadcast Wave start is from target.**

From the repository root, run this with the included synthetic JSON receipts.
No WAVs are needed. On Windows, use `python` in place of `python3`.

```sh
python3 stempack_check.py --compare examples/receipts/before.json examples/receipts/after.json --html handoff.html
```

Open `handoff.html` in a browser. Both deliveries have two failures, but the
second has a different problem.

| Check | Before | After | Result |
| --- | --- | --- | --- |
| Lead vocal rate | 44,100 Hz | 48,000 Hz | Resolved |
| Lead vocal duration | 50 ms short | 50 ms short | Persistent |
| Lead vocal BWF start | On target | One sample late (+1/48 ms) | New |
| Room pair BWF start | On target | Unknown | Unverified |

**Exit 1 is expected** because issues remain. Add `--json` to keep stdout
machine-readable. Incompatible receipts exit 2 without creating a report.
Use a fresh output name each time. Existing files are never overwritten.
Keep `handoff_html.py` beside the CLI for export. The finished HTML stands
alone, contains relative filenames and measurements, and needs no scripts
or network access. Review filenames before sharing.

## Quickstart

From the repository root, use a fresh `demo` folder.
Only the example builder writes fixtures. It refuses to replace a directory.
On Windows, use `python` in place of `python3` throughout if
`python --version` reports Python 3.10 or newer. Keep forward slashes in manifests.

```sh
python3 examples/make.py demo
python3 stempack_check.py demo/pass.json
python3 stempack_check.py demo/pass.json --json
python3 -m unittest -v
python3 stempack_check.py demo/fail.json
```

The passing check exits 0 and prints

```text
"ref.wav"  OK  alignment=match
"plain.wav"  OK  alignment=unknown
0/2 failed
```

The last command intentionally exits 1 and prints

```text
"wrong.wav"  sample rate mismatch (expected 48000 Hz, got 44100 Hz), duration mismatch, start mismatch  alignment=mismatch
"missing.wav"  missing file  alignment=unknown
"../outside.wav"  nonportable path  alignment=unknown
3/3 failed
```

## Check your files

Place a UTF-8 JSON manifest in the stem folder and run
`python3 stempack_check.py /path/to/pack/manifest.json --json`.
The four required fields below set shared timing and rate targets.

```json
{
  "sample_rate": 48000,
  "duration_frames": 4800,
  "start_samples": 48000,
  "files": ["ref.wav", "room/plain.wav"]
}
```

- Give the rate in Hz and duration in sample frames per channel. Both are
  positive integers. Here each stem should last 0.1 seconds.
- Give the first sample's position since midnight in samples at the target
  rate. Here the target is one second. Duration and start are compared as
  exact times, even when a file has the wrong rate. A one-sample difference fails.
- Use forward slashes and relative names with exact case. Each component may
  contain Unicode letters, combining marks, decimal digits, ordinary spaces,
  periods, underscores, hyphens or parentheses, up to 255 UTF-8 bytes.
  For example, `Room A/Café 02.wav` is valid. Use the exact spelling on disk.
  Names that collide after Unicode case folding and NFC normalization fail.
  Trailing spaces or periods, Windows device names, duplicate paths and
  symlinks below the root fail. Unlisted files
  are ignored by default. The check does not guarantee platform-specific path length limits.

### Catch a mono export in a stereo slot

Add an optional top-level field such as
`"channels": {"ref.wav": 1, "room/plain.wav": 2}` to the manifest above.
Keys must match listed paths exactly. Omit a path to skip its count check.
JSON reports each file’s observed `channels` even without a target, or null
when unreadable. A mismatch fails with the expected and actual counts.
Two channels alone cannot establish speaker order or distinguish stereo
from dual mono.

After the quickstart, run `python3 stempack_check.py demo/channels.json`.
This manifest requests two channels for the mono fixture. The command exits 1.

```text
"plain.wav"  channel count mismatch (expected 2, got 1)  alignment=unknown
1/1 failed
```

JSON on stdout includes `expected`, a count of failed files in `failed`, and
ordered `files` with observed values at each file's own rate, `alignment` and
`errors`. Unavailable measurements are null. Exit 0 means no known errors,
1 means one or more files failed, and 2 means invocation or manifest error.
Manifest errors with `--json` produce an object with an `error` string.

### Find a possible rename without moving files

After the quickstart, run the following commands. Both exit 1 because
the manifest still requires `Lead.wav`.

```sh
python3 stempack_check.py demo/handoff.json --handoff
python3 stempack_check.py demo/handoff.json --handoff --json
```

```text
"Lead.wav"  missing file  alignment=unknown
  Possible rename (dry run)  "ref.wav" -> "Lead.wav"
"plain.wav"  OK  alignment=unknown
1/2 failed
```

By default, `--handoff` scans the missing file's own directory for unlisted, portable
regular WAV, WAVE, BWF or RF64 files. A proposal requires matching sample rate,
duration, verified BWF start and any specified channel count. An otherwise
matching file with unknown start blocks a unique proposal. Multiple candidates,
a source shared by two targets, and conflicting manifest names also block it.
Each missing JSON row gains a `handoff.status`, with `source` only for a
suggestion. The row's `path` is the target. Review the source yourself.
Metadata cannot prove which take it contains. No files are moved or written.

### Look across folders in a single project

After the quickstart, compare these two dry runs. The first checks only the
expected folder. The second finds `ref.wav` as a possible source for
`Delivery/Lead.wav` even though the delivery folder is missing. Both exit 1.

```sh
python3 stempack_check.py demo/cross-folder.json --handoff
python3 stempack_check.py demo/cross-folder.json --handoff --cross-folder --json
```

Use `--cross-folder` only with a manifest in a dedicated project directory.
The search starts at that directory and includes its portable subfolders.
It skips symlinks and Windows reparse points. A linked manifest or root is
refused. Matching files in other folders count toward ambiguity even if
there is a local match. A filesystem error during the scan suppresses all
proposals with `project scan incomplete`. Suggested paths are relative to the
manifest directory. No directories are created.

### Share an offline receipt

**StemPack Check compares WAV deliveries with a manifest and reports exact
Broadcast Wave timing differences offline, in text or CI-ready JSON.**

[ParaMix’s stem checker](https://paramix.space/pages/stem-checker) runs in
a browser, offers a copyable report and checks signals such as peaks and
leading silence. This CLI uses declared targets and file headers. BWF start
is a timestamp, so it cannot tell you when the first audible sound occurs.

After the quickstart, use the failing and passing manifests as a before
and after example. They select different silent fixtures in the same folder. The first command exits 1. The second exits 0. Neither
command repairs files. Redirect stdout to save the receipt locally.

```sh
python3 stempack_check.py demo/fail.json --receipt
python3 stempack_check.py demo/pass.json --receipt
python3 stempack_check.py demo/pass.json --receipt --json > receipt.json
```

The failing example gives the following comparison for `wrong.wav`.

```text
Expected  48000 Hz | 4800 frames | BWF start 48000 samples
  Observed  44100 Hz | 2205 frames (-50 ms) | BWF start 88200 samples (+1000 ms)
```

In the passing example, `ref.wav` has zero differences and `plain.wav` has
an unknown start. Use `--require-start` to fail on that missing evidence.
Combine with `--handoff` to include possible renames.

JSON adds `duration_delta_ms` and `start_delta_ms` per file. These are exact
millisecond strings (for example `"-50"` or `"1/48"`) or null when unavailable.
The checker subtracts expected time from observed time using each rate.
Positive means longer or later. The report follows manifest order, omits
machine paths and replaces rejected nonportable names with numbered labels.
Review relative names before sharing. They can identify a project.

### Count independent failures

After the quickstart, run these examples. Both exit 1. `--summary` includes
the receipt and groups failures by check. Without it, the report is unchanged.

```sh
python3 stempack_check.py demo/fail.json --summary
python3 stempack_check.py demo/channels.json --summary --require-start --json
```

The first receipt ends with five failed checks across three manifest entries.
`wrong.wav` alone fails rate, duration and start. A missing file and an unsafe
path each contribute one failure because their headers cannot be assessed.

```text
Failed checks  5
  duration_frames  1
  missing_file  1
  path  1
  sample_rate  1
  start_samples  1
Unknown starts in readable files  0 (start optional)
3/3 failed
```

In the second example, `plain.wav` has two `failed_checks` entries,
`channels` and `start_unavailable`. With strict start enabled, the summary
records unavailable timing even on a file that already failed another check.
The top-level `failed` count stays at 1. Use `summary.by_check` for counts by
category and `summary.total_issues` for their sum. `summary.unknown_starts`
counts readable files without a usable timestamp, regardless of the
`summary.require_start` policy. An optional unknown start adds no failure.

### Compare two delivery revisions offline

Run this example from the repository root with a fresh `revisions` folder.
The example builder uses temporary silent stems and leaves only two saved
JSON summaries. Both comparisons exit 1 because issues remain.

```sh
python3 examples/revisions.py revisions
python3 stempack_check.py --compare revisions/before.json revisions/after.json
python3 stempack_check.py --compare revisions/before.json revisions/after.json --json
```

```text
Resolved  1
  "ref.wav"  sample_rate
Persistent  1
  "ref.wav"  duration_frames
New  1
  "ref.wav"  start_samples
Unverified  0
```

Both revisions failed two checks. The second corrected the sample rate,
remained too short and introduced a one-sample start error. The comparison
matches exact relative paths and check names, regardless of row order.
Persistent means the same check still fails, even if the measured value changed.

For your own deliveries, save each run with `--summary --json` and the same
`--require-start` policy. For example, run
`python3 stempack_check.py demo/pass.json --summary --json > first.json`.
A validation exit of 1 still produces a usable summary. Plain `--receipt`
output lacks the check identifiers and policy needed for comparison.

- `--compare` reads only the two JSON files. It never opens paths inside them.
  JSON output groups `path` and `check` pairs under the four lowercase headings.
- A lost measurement cannot prove a fix. If a stem becomes unreadable, its
  previous metadata failures become unverified. A previously verified start
  that becomes unknown is also unverified when timestamps are optional.
- Exit 0 means no persistent, new or unverified checks. Exit 1 means at least
  one remains. Exit 2 signals invalid or incompatible inputs. Different target
  values, channel requirements, path sets or start policies prevent comparison.
  Duplicate or redacted filenames and inconsistent summaries also prevent it.
  An incompatible comparison returns an error without issue groups.

### Strict handoff

Run `python3 stempack_check.py demo/pass.json --require-start` to require
evidence for every start. The same example now exits 1. Add `--json` for CI.

```text
"ref.wav"  OK  alignment=match
"plain.wav"  start unavailable  alignment=unknown
1/2 failed
```

An absent timestamp stays unknown even when the target is midnight.

## Limits

- Supports little-endian RIFF or RF64 WAVE with one format chunk and one data chunk.
  Classic and [extensible](https://learn.microsoft.com/en-us/windows/win32/api/mmreg/ns-mmreg-waveformatextensible)
  headers can declare integer PCM (8/16/24/32-bit containers) or 32-bit IEEE
  float. Classic float accepts a 16-byte format or 18 bytes with zero extra size.
  64-bit float and compressed WAV are unsupported.
- For float WAVs, a nonzero `fact` frame count must agree with the data length.
  Missing or zero counts leave the data length authoritative. RF64 may use
  `0xFFFFFFFF` in `fact` to refer to `ds64`. Short or duplicate `fact` chunks fail.
- [RF64](https://tech.ebu.ch/docs/tech/tech3306v1_1.pdf#page=8) requires a
  leading 28-byte `ds64` chunk and `0xFFFFFFFF` file and data size markers.
  The checker verifies file bounds and any nonzero frame count, skipping audio
  by seeking. Additional size tables and BW64 are unsupported.
- Extensible headers require a recognized subtype and consistent extension size.
  Integer precision can range from 1 bit to the container width, including
  24 valid bits in 32. Float requires 32 valid bits. A zero speaker mask leaves
  positions unspecified. Other masks must use one standard position per channel
  (bits 0–17). Duration comes from data bytes and frame width. The checker
  skips sample data and cannot detect clipping, NaNs or other signal issues.
- Start comes only from one structurally usable Broadcast Wave `bext` chunk
  (versions 0–2, at least 602 bytes). See [EBU Tech 3285](https://tech.ebu.ch/docs/tech/tech3285.pdf#page=11).
  Missing, short, duplicate, unsupported or out-of-day references yield
  `unknown`. Unknown starts pass by default and fail with `--require-start`.
  Explicit zero means midnight. Verify
  that your exporter writes meaningful references and uses the same clock.
  The checker cannot detect placeholder timestamps, different dates, leading
  silence or audible sync problems.
- Use a trusted, stationary folder. Path checks do not protect against
  concurrent filesystem changes. The test suite uses temporary silent fixtures.

MIT licensed. No third-party code is bundled.
