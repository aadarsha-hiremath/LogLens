# LogLens

LogLens is a local Windows tool for backend developers investigating a failed request across two to five captured log files. Export the events you selected as a JSON handoff so another investigator can replay the selection against their own copies of the captures.

[Install](#install-and-launch) · [Try the checkout incident](#investigate-the-synthetic-checkout) · [Architecture](#architecture) · [Benchmarks](#performance)

![LogLens timeline and event inspector showing synthetic test captures](docs/assets/investigation.png)

## What you can do

- Search messages and follow an exact request or trace ID across JSON Lines and delimited text captures.
- Inspect the original record by byte range and read nearby events in context. Untimed records stay in a separate view.
- Review what goes into the handoff before exporting. Replay can detect a change anywhere in a source file, even outside a selected record.

## Install and launch

The verified environment for [v0.1.0](https://github.com/aadarsha-hiremath/LogLens/releases/tag/v0.1.0) is Windows 11 x64 with CPython 3.14.7. The desktop uses PySide6 Qt Widgets through PySide6-Essentials 6.12.1 and shiboken6 6.12.1. The engine and CLI use the Python standard library, including SQLite.

Download the release source and install [CPython 3.14.7](https://www.python.org/downloads/release/python-3147/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Run these commands from the extracted source directory in PowerShell. The installation was checked with uv 0.13.13.

```powershell
uv sync --locked --extra desktop --python 3.14.7 --no-python-downloads --no-editable
.\.venv\Scripts\loglens-desktop.exe
```

uv builds LogLens from source and installs the pinned desktop dependencies separately. Once installed, investigation and replay work offline. For CLI-only use, omit `--extra desktop` and run `.\.venv\Scripts\loglens.exe --help`.

## Investigate the synthetic checkout

1. Choose **Open files**, then **Add files**. Use [api.jsonl](examples/checkout/api.jsonl) as JSON Lines with alias `api` and [gateway.log](examples/checkout/gateway.log) as delimited text with alias `gateway`. Set both request namespaces to `checkout` and import.
2. Press **Ctrl+F**, type `Payment timed out`, and press **Enter**. Focus the result and press **Enter** to open **Event details**, then choose **Follow request**. Two rows match `req-17`. The concurrent `req-170` is a separate request.
3. Open the gateway event and use **Show original record** and **Surrounding context**. In the timeline, focus each match and press **Space** to select it. Choose **Review evidence**, then **Review export…**. Leave raw excerpts unchecked and choose **Confirm export…**.
4. Save the package in a private folder on a fixed local drive, away from the source files. In **Verify**, open the package and bind both captures. Choose **Run verification**. Expect two verified records.

## Run the same case from the CLI

From the project directory in PowerShell, create a separate local output folder and open the same captures through the CLI.

```powershell
$project = (Get-Location).Path
$demo = New-Item -ItemType Directory -Path (Join-Path $env:LOCALAPPDATA ("LogLensDemo-" + [guid]::NewGuid()))
Push-Location $demo.FullName
& "$project\.venv\Scripts\loglens.exe" investigate --sources "$project\examples\checkout\sources.json"
```

At the LogLens prompt, find the request and select both exact matches. Check the package preview before entering `confirm`. Enter `cancel` to decline.

```text
find "Payment timed out"
pivot request req-17 --namespace checkout --start 2026-01-18T00:00:01Z --end 2026-01-18T00:00:01Z
context gateway@0 --seconds 0 --lines 2
select api@0 gateway@0
export handoff.json
confirm
quit
```

Back in PowerShell, verify the package against the original captures.

```powershell
& "$project\.venv\Scripts\loglens.exe" verify handoff.json --bind api "$project\examples\checkout\api.jsonl" --bind gateway "$project\examples\checkout\gateway.log" --json
Pop-Location
```

Expect status `verified` with a count of two. The CLI reports exit code 0 for verification, 2 for invalid input, 3 for an unverified handoff, 4 for an operational error, and 130 for cancellation.

## Architecture

The desktop runs the shared Python engine on a Qt worker that owns the investigation session. The CLI invokes the same engine directly.

```mermaid
flowchart TD
    Desktop["PySide6 desktop"] --> Worker["Qt worker"]
    Worker --> Engine["Shared Python engine"]
    CLI["CLI"] --> Engine
    Engine --> Capture["Guard and frame local captures"]
    Capture --> SQLite["Private SQLite snapshot"]
    Capture --> Copy["Private capture copy when SQLite exceeds budget"]
    SQLite --> Query["Bounded query pages"]
    Copy --> Query
    Query --> Export["Preview and atomic JSON export"]
    Export --> Package["Evidence package"]
    Package --> Replay["Replay and verify"]
    Originals["Rebound original captures"] --> Replay
```

- [Capture](src/loglens/source.py) frames records in bytes before decoding. That preserves byte offsets and allows diagnostics for oversized lines without retaining the whole line in memory.
- [Queries](src/loglens/query.py) use UTC time, source alias, and byte offset for stable ordering. If a SQLite snapshot exceeds its disk budget, the engine can scan private raw copies under the same rules. The fallback lowers storage overhead at the cost of repeated parsing.
- [Publication](src/loglens/publication.py) stages the JSON beside its destination and replaces the destination in one operation. A failed or cancelled pre-commit export keeps any existing package intact.

## Performance

These are seeded desktop workloads on Windows 11 x64 with an Intel Core i7-14650HX, 16 GiB RAM, and an NTFS NVMe SSD.

| Metric | 256 MiB | 2 GiB |
| --- | ---: | ---: |
| Import to first usable result, median | 7.288 s | 43.449 s |
| Exact trace pivot, p95 | 199.732 ms | 151.019 ms |
| Scoped Find, p95 | 416.282 ms | 1,145.441 ms |
| Broad Find, median | 1.045 s | 9.989 s |
| Sum of process working-set peaks | 212.04 MiB | 213.85 MiB |

Import timing uses five fresh processes per workload and excludes fixture generation. The 2 GiB imports replaced a resident 256 MiB incident. Pivot and scoped Find use 20 warm runs each. Broad Find uses five trials. The working-set figures sum per-process peaks, which can occur at different times.

One diagnostic recorded a 699 ms first-use GUI text assignment. A separate supplemental run recorded a 1.038 s event-loop gap with no attributed cause. Cancellation acknowledgment met its separate budget. [Validation and measurement limits](docs/validation.md#performance)

## Security, privacy, and supported inputs

Review aliases, identifiers, and filters before sharing a package. The default export omits generated local paths and raw excerpts. Excerpts require an explicit choice. Replay checks source and record hashes against the declared selection in a trusted package. Authorship, completeness, and causality require other evidence.

LogLens keeps working data in private local storage. The recorded offline checks cover the traced process tree, providers, and observation interval. See the [validation scope](docs/validation.md) for the Windows access and network checks.

The tested platform is the Windows configuration above. Imports accept UTF-8 JSON Lines and delimited text captures on fixed local drives, up to 2 GiB combined. Each physical record is limited to 1 MiB including its line ending. Production parser fit and broader usability comparisons were deferred.

## Tests and verification

Run the regression suite from the project directory after installing the desktop environment. The release evidence records 76 passes under each Qt platform, plus separate checks with native file pickers.

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
$env:QT_QPA_PLATFORM = 'windows'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
Remove-Item Env:QT_QPA_PLATFORM
```

The checkout example also checks export and replay with a concrete expected result. See the [verification summary](docs/validation.md) for changed and missing input checks, clean-user installation, offline operation, and the owner’s Narrator results.

## License and support

Original LogLens material is offered under the [MIT License](LICENSE). The bundled IBM Plex fonts and separately obtained dependencies retain their own terms. [Third-party notices](THIRD_PARTY_NOTICES.md)

Use [GitHub Issues](https://github.com/aadarsha-hiremath/LogLens/issues) for bugs with synthetic examples. Follow the [security policy](SECURITY.md) for private reporting. Maintenance is best-effort.

AI assistance contributed to the implementation, synthetic fixtures, documentation, and verification tools.
