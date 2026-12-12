# LogLens

LogLens follows a failed request across two to five captured log files. Find the event, correlate an exact request or trace ID, and inspect the original bytes. Export a small JSON handoff so a second investigator can replay the selected evidence against their own copies of the captures.

![LogLens timeline and event inspector showing synthetic test captures](docs/assets/investigation.png)

## Install and launch

The verified configuration for 0.1.0 is **Windows 11 x64, CPython 3.14.7, PySide6-Essentials 6.12.1, and shiboken6 6.12.1**. Install [CPython 3.14.7](https://www.python.org/downloads/release/python-3147/) and [uv](https://docs.astral.sh/uv/getting-started/installation/) separately. The commands below were checked with uv 0.13.13. From the source directory in PowerShell:

```powershell
uv sync --locked --extra desktop --python 3.14.7 --no-python-downloads --no-editable
.\.venv\Scripts\loglens-desktop.exe
```

uv builds LogLens locally from the source and resolves the pinned desktop dependencies from upstream. This source-only release contains no installer, Qt runtime, or dependency wheels. Once installed, investigation and replay work offline. For CLI-only use, omit `--extra desktop` and run `.\.venv\Scripts\loglens.exe --help`.

## Investigate the synthetic checkout

1. Choose **Open files**, then **Add files**. Use [api.jsonl](examples/checkout/api.jsonl) as JSON Lines with alias `api` and [gateway.log](examples/checkout/gateway.log) as delimited text with alias `gateway`. Set both request namespaces to `checkout` and import.
2. Press **Ctrl+F**, search for `Payment timed out`, then choose **Follow request** on the result. Two rows match `req-17`. The concurrent `req-170` is a separate request.
3. Inspect the original gateway record and its surrounding context. Select the two exact matches with **Space**, then choose **Review evidence** and **Review export**. Keep raw excerpts off for this handoff.
4. Save the JSON in a private folder separate from the original files. In **Verify**, open the package and bind both originals. It verifies two records. Editing even an unselected byte in a copy causes replay to reject that source.

## Verify from the CLI

Start in the project directory. Use a separate local output folder so the evidence package stays apart from the captures.

```powershell
$project = (Get-Location).Path
$demo = New-Item -ItemType Directory -Path (Join-Path $env:LOCALAPPDATA ("LogLensDemo-" + [guid]::NewGuid()))
Push-Location $demo.FullName
& "$project\.venv\Scripts\loglens.exe" investigate --sources "$project\examples\checkout\sources.json"
```

In the LogLens prompt, review the preview before typing `confirm`. Enter `cancel` instead to decline.

```text
find "Payment timed out"
pivot request req-17 --namespace checkout --start 2026-01-18T00:00:01Z --end 2026-01-18T00:00:01Z
context gateway@0 --seconds 0 --lines 2
select api@0 gateway@0
export handoff.json
confirm
quit
```

```powershell
& "$project\.venv\Scripts\loglens.exe" verify handoff.json --bind api "$project\examples\checkout\api.jsonl" --bind gateway "$project\examples\checkout\gateway.log" --json
Pop-Location
```

Expect status `verified` with a count of two. The CLI reports exit code 0 for verification, 2 for invalid input, 3 for an unverified handoff, 4 for an operational error, and 130 for cancellation.

## Design and limits

- Guarded, bounded binary reads preserve source identity and physical byte offsets. Import supports up to 2 GiB across UTF-8 JSON Lines and delimited text using the [documented example mapping](examples/checkout/sources.json). The maximum physical record is 1 MiB including line endings.
- The desktop and CLI share the same engine. It orders by UTC, source alias, and byte offset, and keeps untimed rows separately. An indexed private SQLite store serves normal captures. Dense captures can fall back to a bounded private copy that uses the same query rules.
- Export previews the exact shareable payload. Packages omit generated local paths and raw excerpts by default. Inspect aliases, identifiers and filters before sharing them. A recipient needs the original captures separately.
- Replay checks the bytes and selection against a trusted package. Authorship, completeness and causality require other evidence. The app works on captured local files with the specified parser profiles.

The seeded 256 MiB and 2 GiB desktop imports reached the first usable result in medians of 7.29 s and 43.45 s on the verified reference machine. [Validation and measurement limits](docs/validation.md)

## Tests and support

From the installed desktop environment in PowerShell:

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
$env:QT_QPA_PLATFORM = 'windows'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
Remove-Item Env:QT_QPA_PLATFORM
```

Use [GitHub Issues](https://github.com/aadarsha-hiremath/LogLens/issues) for bugs with synthetic examples. See the [security policy](SECURITY.md) for private reporting. Maintenance is best-effort.

Original LogLens material is offered under the [MIT License](LICENSE). The bundled IBM Plex fonts and separately obtained dependencies retain their own terms. [Third-party notices](THIRD_PARTY_NOTICES.md)

AI assistance contributed to implementation, synthetic fixtures, documentation, and verification tools.
