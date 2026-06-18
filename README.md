# jsub

Slurm job-array CLI: generate per-task scripts from a template and submit a Slurm array (`jsub`).

## Install as a uv tool

From a clone of this repository:

```bash
uv tool install .
```

**With Pulse file discovery** (query seismic paths by trace window):

```bash
uv tool install ".[pulse]"
```

**Editable install** (changes under `src/` are picked up without reinstalling the tool):

```bash
uv tool install --editable .
# short form:
uv tool install -e .
```

Then run `jsub` from your PATH.

## Development

```bash
uv sync --extra dev
uv run jsub --help
uv run pytest
```

## Usage

### Classic file list

```bash
jsub \
  --filelist files.lst \
  --template workflow/jobs/templates/pset_only.sh \
  --job-name pset3c_dh \
  --scripts-dir job_scripts
```

Omit `--output-dir` to leave Slurm stdout/stderr in the job working directory. Pass `--output-dir` to redirect logs (and to use `{OUTPUT_DIR}` in templates).

### Pulse-aware (query files by trace window)

Requires `pulse-sdk` and a Pulse API reachable from the submit host. Connection resolves from, in order:

1. `--pulse-project`, `--pulse-host`, `--pulse-port`, or `--pulse-toml`
2. `.pulse/project.toml` found by walking up from the current directory
3. `PULSE_PROJECT_NAME`, `PULSE_HOST`, `PULSE_PORT` environment variables

```bash
jsub \
  --since 2025-06-01T00:00:00Z \
  --until 2025-06-02T00:00:00Z \
  --seismic-type merge \
  --template workflow/jobs/templates/pset_only.sh \
  --job-name pset3c_dh \
  --write-filelist retrieved_files.lst \
  --dry-run
```

Options:

| Flag | Purpose |
|------|---------|
| `--since` / `--until` | Trace-window span (ISO-8601, UTC) |
| `--seismic-type` | `raw`, `merge`, `proc`, or `receiver` (default: `merge`) |
| `--pulse-status` | Optional Pulse status filter |
| `--pulse-sort` | Sort column (default: `trace_start_time`) |
| `--write-filelist` | Save retrieved paths for reproducibility |

Pulse mode defaults `{FILE_ID}` extraction to `YYMMDD_HHMMSS` (`\d{6}_\d{6}`). Override with `--file-id-regex` if needed.

After submission, inspect failures with `jsub-status`:

```bash
jsub-status --job-id 12345 --strict
```
