"""CLI: query Slurm accounting for job arrays and list failed tasks."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass

import click

# Primary array-task rows only (exclude .batch, .extern, etc.)
ARRAY_TASK_ID = re.compile(r"^\d+_\d+$")


@dataclass(frozen=True)
class SacctRow:
    job_id: str
    job_name: str
    state: str
    exit_code: str
    elapsed: str


def row_failed(state: str, exit_code: str) -> bool:
    if state != "COMPLETED":
        return True
    left, sep, right = exit_code.partition(":")
    if not sep:
        return exit_code not in ("0", "0:0")
    if left != "0":
        return True
    if right != "0":
        return True
    return False


def parse_sacct_stdout(text: str) -> list[SacctRow]:
    rows: list[SacctRow] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("|")
        if len(parts) < 4:
            continue
        elapsed = parts[4] if len(parts) > 4 else ""
        rows.append(
            SacctRow(
                job_id=parts[0],
                job_name=parts[1],
                state=parts[2],
                exit_code=parts[3],
                elapsed=elapsed,
            )
        )
    return rows


def filter_array_tasks(rows: list[SacctRow]) -> list[SacctRow]:
    """Keep one row per array index (exclude Slurm step suffixes like .batch)."""
    return [r for r in rows if ARRAY_TASK_ID.fullmatch(r.job_id)]


def run_sacct(argv: list[str]) -> str:
    result = subprocess.run(
        ["sacct", *argv],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        raise click.ClickException(f"sacct failed ({result.returncode}): {err}")
    return result.stdout


def sacct_for_job(job_id: str) -> list[SacctRow]:
    out = run_sacct(
        [
            "-j",
            job_id,
            "-n",
            "-P",
            "-o",
            "JobID,JobName,State,ExitCode,Elapsed",
        ]
    )
    return filter_array_tasks(parse_sacct_stdout(out))


def sacct_for_name(*, job_name: str, since: str, user: str | None) -> list[SacctRow]:
    args: list[str] = [
        "-n",
        "-P",
        "--name",
        job_name,
        "-S",
        since,
        "-o",
        "JobID,JobName,State,ExitCode,Elapsed",
    ]
    if user:
        args[:0] = ["-u", user]
    out = run_sacct(args)
    return filter_array_tasks(parse_sacct_stdout(out))


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--job-id",
    "job_id",
    default=None,
    metavar="ID",
    help="Slurm job or array id (e.g. 12345 or 12345_7); passed to sacct -j",
)
@click.option(
    "--job-name",
    "job_name",
    default=None,
    metavar="NAME",
    help="Match sacct JobName (requires --since)",
)
@click.option(
    "--since",
    default=None,
    metavar="TIME",
    help="sacct -S start time when using --job-name (e.g. today, yesterday, 2026-04-01)",
)
@click.option(
    "--user",
    "-u",
    "slurm_user",
    default=None,
    metavar="USER",
    help="sacct -u filter when using --job-name",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print machine-readable JSON instead of a text report",
)
@click.option(
    "--strict",
    is_flag=True,
    help="Exit with code 1 if any array task failed or was not COMPLETED/0:0",
)
def cli(
    job_id: str | None,
    job_name: str | None,
    since: str | None,
    slurm_user: str | None,
    as_json: bool,
    strict: bool,
) -> None:
    """Report Slurm array task status from sacct (failed / non-zero exit)."""
    if bool(job_id) == bool(job_name):
        raise click.ClickException("Specify exactly one of --job-id or --job-name.")

    if job_name is not None:
        if not since:
            raise click.ClickException("--since is required with --job-name (sacct -S).")
        rows = sacct_for_name(job_name=job_name, since=since, user=slurm_user)
    else:
        rows = sacct_for_job(job_id or "")

    if not rows:
        raise click.ClickException(
            "No array task rows found (expected JobIDs like 12345_0). "
            "Check the id, or accounting delay if the job just finished."
        )

    failed = [r for r in rows if row_failed(r.state, r.exit_code)]
    ok_n = len(rows) - len(failed)

    if as_json:
        payload = {
            "total_tasks": len(rows),
            "failed_count": len(failed),
            "ok_count": ok_n,
            "failed": [
                {
                    "job_id": r.job_id,
                    "job_name": r.job_name,
                    "state": r.state,
                    "exit_code": r.exit_code,
                    "elapsed": r.elapsed,
                }
                for r in failed
            ],
        }
        click.echo(json.dumps(payload, indent=2))
    else:
        click.echo(f"Array tasks (from sacct): {len(rows)} total, {ok_n} ok, {len(failed)} failed.")
        if failed:
            click.echo("")
            click.echo(f"{'JobID':<18} {'State':<14} {'ExitCode':<10} {'Elapsed':<12} JobName")
            for r in sorted(failed, key=lambda x: x.job_id):
                click.echo(
                    f"{r.job_id:<18} {r.state:<14} {r.exit_code:<10} {r.elapsed:<12} {r.job_name}"
                )

    if strict and failed:
        sys.exit(1)


def main() -> None:
    """Entry point for uv tool wrappers that call ``main()``."""
    cli()


if __name__ == "__main__":
    cli()
