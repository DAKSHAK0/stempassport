# StemPack Check

Check a folder of integer PCM or 32-bit float WAV stems before handing it off. One local Python script
reads the manifest and file headers. It never edits media, creates reports on
disk or contacts a service. Python 3.10+ with the standard library is sufficient.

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

From the quickstart folder, run the following commands. Both exit 1 because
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

Only `--handoff` scans the missing file's own directory for unlisted, portable
regular WAV, WAVE, BWF or RF64 files. A proposal requires matching sample rate,
duration, verified BWF start and any specified channel count. An otherwise
matching file with unknown start blocks a unique proposal. Multiple candidates,
a source shared by two targets, and conflicting manifest names also block it.
Each missing JSON row gains a `handoff.status`, with `source` only for a
suggestion. The row's `path` is the target. Review the source yourself.
Metadata cannot prove which take it contains. No files are moved or written.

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
