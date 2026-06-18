"""Generate per-job scripts from a template and submit a Slurm job array.

Default array resources match production ``swarm`` on the **DevTest** partition
(1 GPU, 28 CPUs per task, 58G mem per GPU). Resource directives live in the
generated ``array_master.sh`` so per-task templates need not repeat them.

Input file list sources:

- ``--filelist`` — text file with one path per line (classic mode)
- ``--since`` / ``--until`` — query Pulse for seismic paths in a trace window

Template substitution tokens (use these in your template):
    {INPUT_FILE}   — path to the input file for this task
    {FILE_ID}      — substring derived from the input basename (see --file-id-regex)
    {FILE_DATE}    — date portion of {FILE_ID} (before the first ``_``)
    {FILE_TIME}    — time portion of {FILE_ID} (after the first ``_``)
    {JOB_INDEX}    — 0-based index of this task (matches $SLURM_ARRAY_TASK_ID)
    {JOB_NAME}     — job name passed via --job-name
    {OUTPUT_DIR}   — output directory passed via --output-dir (required if used in template)
"""

from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

import click

# Classic file-list mode: first seven-digit + six-digit substring in the basename.
DEFAULT_FILE_ID_RE = re.compile(r"\d{7}_\d{6}")
# Pulse / seismic basenames typically use YYMMDD_HHMMSS.
PULSE_FILE_ID_RE = re.compile(r"\d{6}_\d{6}")

# Aligned with swarm ``swarm.py`` DevTest branch (L4).
DEFAULT_PARTITION = "DevTest"
DEFAULT_GPUS = 1
DEFAULT_CPUS_PER_TASK = 28
DEFAULT_MEM_PER_GPU = "58G"

TEMPLATE_TOKENS_EPILOG = (
    "\b\n"
    "Template substitution tokens (plain string replace in --template):\n"
    "  {INPUT_FILE}   Input path for this array task\n"
    "  {FILE_ID}      Substring from input basename (see --file-id-regex)\n"
    "  {FILE_DATE}    Date portion of {FILE_ID} (before the first _)\n"
    "  {FILE_TIME}    Time portion of {FILE_ID} (after the first _)\n"
    "  {JOB_INDEX}    0-based task index (matches $SLURM_ARRAY_TASK_ID)\n"
    "  {JOB_NAME}     Value of --job-name\n"
    "  {OUTPUT_DIR}   Value of --output-dir (omit flag to use job working directory)\n"
    "\n"
    "{FILE_ID}, {FILE_DATE}, and {FILE_TIME} are substituted only when present.\n"
    "{FILE_DATE}/{FILE_TIME} are derived by splitting {FILE_ID} on the first _.\n"
    "{OUTPUT_DIR} requires --output-dir when used in the template.\n"
    "Without --output-dir, Slurm stdout/stderr go to the job working directory.\n"
    "Default regex: \\d{7}_\\d{6} with --filelist, \\d{6}_\\d{6} in Pulse mode.\n"
    "\n"
    "#SBATCH directives belong in the generated array_master.sh, not the template body."
)


def read_filelist(path: str) -> list[str]:
    """Read non-empty, non-comment lines from the file list."""
    files: list[str] = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                files.append(line)
    if not files:
        raise click.ClickException(f"No input files found in {path}")
    return files


def read_template(path: str) -> str:
    with open(path) as fh:
        return fh.read()


def render_script(template: str, substitutions: dict[str, object]) -> str:
    result = template
    for token, value in substitutions.items():
        result = result.replace(token, str(value))
    return result


def compile_file_id_regex(pattern: str | None) -> re.Pattern[str] | None:
    """Return None to use DEFAULT_FILE_ID_RE; otherwise compile user regex."""
    if pattern is None:
        return None
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise click.ClickException(f"Invalid --file-id-regex: {exc}") from exc


def extract_file_id(
    input_path: str,
    user_pattern: re.Pattern[str] | None,
    *,
    default_pattern: re.Pattern[str] | None = None,
) -> str:
    """
    Derive FILE_ID from the file basename.

    With --file-id-regex: first capturing group is used if the pattern defines
    any groups; otherwise the full regex match is used.

    Default: first ``\\d{7}_\\d{6}`` substring in the basename (or *default_pattern*).
    """
    name = Path(input_path).name
    pat = user_pattern or default_pattern or DEFAULT_FILE_ID_RE
    match = pat.search(name)
    if not match:
        mode = "custom --file-id-regex" if user_pattern else r"default \d{7}_\d{6}"
        raise click.ClickException(
            f"Could not derive {{FILE_ID}} ({mode}) from basename {name!r} "
            f"(input {input_path!r})"
        )
    if match.lastindex:
        return match.group(1)
    return match.group(0)


def split_file_id(file_id: str) -> tuple[str, str]:
    """Split ``FILE_ID`` into date and time parts at the first underscore."""
    if "_" not in file_id:
        raise click.ClickException(
            f"Cannot derive {{FILE_DATE}}/{{FILE_TIME}} from FILE_ID {file_id!r} "
            "(expected DATE_TIME with an underscore separator)"
        )
    file_date, file_time = file_id.split("_", 1)
    if not file_date or not file_time:
        raise click.ClickException(
            f"Cannot derive {{FILE_DATE}}/{{FILE_TIME}} from FILE_ID {file_id!r} "
            "(expected non-empty date and time parts)"
        )
    return file_date, file_time


def file_id_substitutions(
    input_path: str,
    template_body: str,
    file_id_pattern: re.Pattern[str] | None,
    *,
    default_pattern: re.Pattern[str] | None = None,
) -> dict[str, str]:
    """Build {FILE_ID}, {FILE_DATE}, and {FILE_TIME} subs present in *template_body*."""
    tokens = ("{FILE_ID}", "{FILE_DATE}", "{FILE_TIME}")
    if not any(token in template_body for token in tokens):
        return {}

    file_id = extract_file_id(
        input_path,
        file_id_pattern,
        default_pattern=default_pattern,
    )
    subs: dict[str, str] = {}
    if "{FILE_ID}" in template_body:
        subs["{FILE_ID}"] = file_id
    if "{FILE_DATE}" in template_body or "{FILE_TIME}" in template_body:
        file_date, file_time = split_file_id(file_id)
        if "{FILE_DATE}" in template_body:
            subs["{FILE_DATE}"] = file_date
        if "{FILE_TIME}" in template_body:
            subs["{FILE_TIME}"] = file_time
    return subs


def write_script(content: str, path: Path) -> None:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)


def build_array_spec(n: int, max_concurrent: int | None) -> str:
    spec = f"0-{n - 1}"
    if max_concurrent:
        spec += f"%{max_concurrent}"
    return spec


def write_master_submission_script(
    *,
    job_name: str,
    partition: str,
    time_limit: str,
    gpus: int,
    cpus_per_task: int,
    mem_per_gpu: str,
    scripts_dir: Path,
    script_paths: list[Path],
    array_spec: str,
    output_dir: Path | None,
) -> Path:
    """
    Write a thin wrapper that sbatch submits as an array.
    Each task index dispatches to its pre-rendered per-job script.
    """
    script_list = "\n".join(f'  [{i}]="{p}"' for i, p in enumerate(script_paths))

    output_directives = ""
    if output_dir is not None:
        output_directives = (
            f"#SBATCH --output={output_dir}/{job_name}_%A_%a.out\n"
            f"#SBATCH --error={output_dir}/{job_name}_%A_%a.err\n"
        )

    content = f"""#!/bin/bash
#SBATCH --job-name={job_name}
#SBATCH --array={array_spec}
{output_directives}#SBATCH --time={time_limit}
#SBATCH --partition={partition}
#SBATCH --gpus={gpus}
#SBATCH --cpus-per-task={cpus_per_task}
#SBATCH --mem-per-gpu={mem_per_gpu}

# Map task index -> per-job script
declare -A SCRIPTS=(
{script_list}
)

SCRIPT="${{SCRIPTS[$SLURM_ARRAY_TASK_ID]}}"

if [[ -z "$SCRIPT" ]]; then
    echo "ERROR: No script for task index $SLURM_ARRAY_TASK_ID" >&2
    exit 1
fi

echo "Task $SLURM_ARRAY_TASK_ID running: $SCRIPT"
bash "$SCRIPT"
"""
    out_path = scripts_dir / "array_master.sh"
    write_script(content, out_path)
    return out_path


def resolve_input_files(
    *,
    filelist: str | None,
    since: str | None,
    until: str | None,
    seismic_type: str,
    pulse_project: str | None,
    pulse_host: str | None,
    pulse_port: int | None,
    pulse_toml: str | None,
    pulse_status: str | None,
    pulse_sort: str,
    write_filelist: str | None,
) -> list[str]:
    if filelist:
        if since or until:
            raise click.ClickException("Use either --filelist or Pulse time range options, not both.")
        return read_filelist(filelist)

    if not since or not until:
        raise click.ClickException(
            "Provide --filelist or both --since and --until to query Pulse for input paths."
        )

    try:
        from jsub.pulse_source import (
            fetch_seismic_paths,
            open_pulse_client,
            parse_trace_time,
            resolve_pulse_connection,
            write_filelist as persist_filelist,
        )
    except ImportError as exc:
        raise click.ClickException(
            "Pulse mode requires pulse-sdk. Install with: uv sync --extra pulse"
        ) from exc

    trace_min = parse_trace_time(since, field_name="since")
    trace_max = parse_trace_time(until, field_name="until")
    if trace_min > trace_max:
        raise click.ClickException("--since must be less than or equal to --until.")

    connection = resolve_pulse_connection(
        project_name=pulse_project,
        host=pulse_host,
        port=pulse_port,
        pulse_toml=Path(pulse_toml) if pulse_toml else None,
    )
    click.echo(
        f"Querying Pulse ({connection.project_name} @ {connection.host}:{connection.port}) "
        f"for {seismic_type} files overlapping {trace_min.isoformat()} .. {trace_max.isoformat()}."
    )

    with open_pulse_client(connection) as client:
        input_files = fetch_seismic_paths(
            client,
            seismic_type=seismic_type,  # type: ignore[arg-type]
            trace_start_time_min=trace_min,
            trace_start_time_max=trace_max,
            status=pulse_status,
            sort_by=pulse_sort,
        )

    if write_filelist:
        out = Path(write_filelist)
        persist_filelist(input_files, out)
        click.echo(f"Wrote {len(input_files)} path(s) to {out}")

    return input_files


def run_submit(
    *,
    input_files: list[str],
    template: str,
    scripts_dir: str,
    output_dir: str | None,
    job_name: str,
    partition: str,
    time_limit: str,
    gpus: int,
    cpus_per_task: int,
    mem_per_gpu: str,
    dry_run: bool,
    max_concurrent: int | None,
    file_id_regex: str | None,
    default_file_id_re: re.Pattern[str] | None = None,
) -> None:
    template_body = read_template(template)
    file_id_pattern = compile_file_id_regex(file_id_regex)
    if "{OUTPUT_DIR}" in template_body and output_dir is None:
        raise click.ClickException(
            "Template uses {OUTPUT_DIR} but --output-dir was not supplied."
        )

    scripts_path = Path(scripts_dir)
    output_path = Path(output_dir) if output_dir is not None else None
    scripts_path.mkdir(parents=True, exist_ok=True)
    if output_path is not None:
        output_path.mkdir(parents=True, exist_ok=True)

    click.echo(f"Found {len(input_files)} input file(s).")

    script_paths: list[Path] = []
    for i, input_file in enumerate(input_files):
        subs: dict[str, object] = {
            "{INPUT_FILE}": input_file,
            "{JOB_INDEX}": i,
            "{JOB_NAME}": job_name,
        }
        if output_path is not None:
            subs["{OUTPUT_DIR}"] = str(output_path)
        subs.update(
            file_id_substitutions(
                input_file,
                template_body,
                file_id_pattern,
                default_pattern=default_file_id_re,
            )
        )
        rendered = render_script(template_body, subs)
        out_path = scripts_path / f"job_{i:04d}.sh"
        write_script(rendered, out_path)
        script_paths.append(out_path)

    array_spec = build_array_spec(len(input_files), max_concurrent)
    master_script = write_master_submission_script(
        job_name=job_name,
        partition=partition,
        time_limit=time_limit,
        gpus=gpus,
        cpus_per_task=cpus_per_task,
        mem_per_gpu=mem_per_gpu,
        scripts_dir=scripts_path,
        script_paths=script_paths,
        array_spec=array_spec,
        output_dir=output_path,
    )

    click.echo(f"Generated {len(script_paths)} job script(s) in '{scripts_path}/'")
    click.echo(f"Master submission script: {master_script}")

    if dry_run:
        click.echo("Dry run — skipping sbatch submission.")
        click.echo(f"To submit manually: sbatch {master_script}")
        return

    result = subprocess.run(
        ["sbatch", str(master_script)], capture_output=True, text=True
    )
    if result.returncode == 0:
        click.echo(f"Submitted: {result.stdout.strip()}")
    else:
        click.echo(f"sbatch failed:\n{result.stderr}", err=True)
        raise click.exceptions.Exit(result.returncode)


@click.command(
    context_settings={"help_option_names": ["-h", "--help"]},
    epilog=TEMPLATE_TOKENS_EPILOG,
)
@click.option(
    "--filelist",
    required=False,
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    help="Text file with one input path per line (omit when using --since/--until)",
)
@click.option(
    "--template",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    help="Master Slurm script template",
)
@click.option(
    "--scripts-dir",
    default="job_scripts",
    show_default=True,
    help="Directory for generated per-job scripts",
)
@click.option(
    "--output-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=str),
    help=(
        "Directory for Slurm stdout/stderr. "
        "If omitted, Slurm writes logs to the job working directory."
    ),
)
@click.option(
    "--job-name",
    default="array_job",
    show_default=True,
    help="Slurm job name",
)
@click.option(
    "--partition",
    default=DEFAULT_PARTITION,
    show_default=True,
    help="Slurm partition (default: DevTest, matching swarm)",
)
@click.option(
    "--time",
    "time_limit",
    default="01:00:00",
    show_default=True,
    help="Wall-clock time limit",
)
@click.option(
    "--gpus",
    default=DEFAULT_GPUS,
    show_default=True,
    type=int,
    help="GPUs per array task (swarm DevTest: 1)",
)
@click.option(
    "--cpus-per-task",
    default=DEFAULT_CPUS_PER_TASK,
    show_default=True,
    type=int,
    help="CPUs per task (swarm DevTest: 28)",
)
@click.option(
    "--mem-per-gpu",
    default=DEFAULT_MEM_PER_GPU,
    show_default=True,
    help="Memory per GPU (swarm DevTest: 58G)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Generate scripts but do not submit",
)
@click.option(
    "--max-concurrent",
    default=None,
    type=int,
    help="Max simultaneously running tasks (Slurm array concurrent cap)",
)
@click.option(
    "--file-id-regex",
    default=None,
    metavar="REGEX",
    help=(
        "Python regex to derive {FILE_ID} from each input basename. "
        "If the pattern has a capturing group, group 1 is FILE_ID; else the full "
        "match is used. Default: first (\\d{7}_\\d{6}) for --filelist, "
        "(\\d{6}_\\d{6}) for Pulse mode."
    ),
)
@click.option(
    "--since",
    default=None,
    metavar="DATETIME",
    help="Pulse trace-window start (ISO-8601, UTC). Requires --until.",
)
@click.option(
    "--until",
    default=None,
    metavar="DATETIME",
    help="Pulse trace-window end (ISO-8601, UTC). Requires --since.",
)
@click.option(
    "--seismic-type",
    "seismic_type",
    type=click.Choice(["raw", "merge", "proc", "receiver"], case_sensitive=False),
    default="merge",
    show_default=True,
    help="Pulse seismic table to query when using --since/--until.",
)
@click.option(
    "--pulse-project",
    default=None,
    help="Pulse project name (default: .pulse/project.toml or PULSE_PROJECT_NAME).",
)
@click.option(
    "--pulse-host",
    default=None,
    help="Pulse API host (default: .pulse/project.toml or PULSE_HOST).",
)
@click.option(
    "--pulse-port",
    default=None,
    type=int,
    help="Pulse API port (default: .pulse/project.toml or PULSE_PORT).",
)
@click.option(
    "--pulse-toml",
    default=None,
    type=click.Path(exists=True, dir_okay=False, path_type=str),
    help="Path to .pulse/project.toml (default: walk up from cwd).",
)
@click.option(
    "--pulse-status",
    default=None,
    help="Optional Pulse status filter (e.g. active, pending).",
)
@click.option(
    "--pulse-sort",
    default="trace_start_time",
    show_default=True,
    help="Sort column for Pulse results (prefix with '-' for descending).",
)
@click.option(
    "--write-filelist",
    default=None,
    type=click.Path(dir_okay=False, path_type=str),
    help="When querying Pulse, write retrieved paths to this file.",
)
def cli(
    filelist: str | None,
    template: str,
    scripts_dir: str,
    output_dir: str | None,
    job_name: str,
    partition: str,
    time_limit: str,
    gpus: int,
    cpus_per_task: int,
    mem_per_gpu: str,
    dry_run: bool,
    max_concurrent: int | None,
    file_id_regex: str | None,
    since: str | None,
    until: str | None,
    seismic_type: str,
    pulse_project: str | None,
    pulse_host: str | None,
    pulse_port: int | None,
    pulse_toml: str | None,
    pulse_status: str | None,
    pulse_sort: str,
    write_filelist: str | None,
) -> None:
    """Submit a Slurm job array from a file list or Pulse query + template.

    Input paths come from --filelist or from --since/--until (Pulse trace window).
    """
    pulse_mode = bool(since or until)
    input_files = resolve_input_files(
        filelist=filelist,
        since=since,
        until=until,
        seismic_type=seismic_type,
        pulse_project=pulse_project,
        pulse_host=pulse_host,
        pulse_port=pulse_port,
        pulse_toml=pulse_toml,
        pulse_status=pulse_status,
        pulse_sort=pulse_sort,
        write_filelist=write_filelist,
    )
    run_submit(
        input_files=input_files,
        template=template,
        scripts_dir=scripts_dir,
        output_dir=output_dir,
        job_name=job_name,
        partition=partition,
        time_limit=time_limit,
        gpus=gpus,
        cpus_per_task=cpus_per_task,
        mem_per_gpu=mem_per_gpu,
        dry_run=dry_run,
        max_concurrent=max_concurrent,
        file_id_regex=file_id_regex,
        default_file_id_re=PULSE_FILE_ID_RE if pulse_mode and file_id_regex is None else None,
    )
