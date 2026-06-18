"""Retrieve seismic file paths from Pulse for jsub job arrays."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import click
from pulse_schemas.temporal import TimeScale, normalize_input_datetime
from pulse_sdk.client import PulseClient
from pulse_sdk.endpoints.base_seismic import BaseSeismicEndpoint

SeismicType = Literal["raw", "merge", "proc", "receiver"]

PULSE_PROJECT_MARKER = Path(".pulse") / "project.toml"

SEISMIC_ENDPOINTS: dict[SeismicType, str] = {
    "raw": "raw_seismic",
    "merge": "merge_seismic",
    "proc": "proc_seismic",
    "receiver": "receiver_file",
}


@dataclass(frozen=True)
class PulseConnection:
    host: str
    port: int
    project_name: str
    config_path: Path | None = None


def parse_trace_time(value: str, *, field_name: str) -> datetime:
    """Parse a CLI datetime string as UTC for Pulse trace-window queries."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return normalize_input_datetime(parsed, field_name=field_name, time_scale=TimeScale.UTC)


def find_pulse_project_toml(*, start: Path | None = None) -> Path | None:
    """Walk upward from *start* (default ``Path.cwd()``) for ``.pulse/project.toml``."""
    base = (start or Path.cwd()).resolve()
    for parent in [base, *base.parents]:
        candidate = parent / PULSE_PROJECT_MARKER
        if candidate.is_file():
            return candidate
    return None


def _connection_from_toml(path: Path, *, project_name: str | None) -> PulseConnection:
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    pulse = data.get("pulse")
    if not isinstance(pulse, dict):
        raise click.ClickException(f"{path}: [pulse] section is required")

    host = pulse.get("host")
    port = pulse.get("port")
    name = (project_name or pulse.get("project_name") or "").strip()
    if not host or port is None or not name:
        raise click.ClickException(
            f"{path}: [pulse] must define host, port, and project_name "
            "(or pass --pulse-project)."
        )
    return PulseConnection(
        host=str(host).strip(),
        port=int(port),
        project_name=name,
        config_path=path,
    )


def resolve_pulse_connection(
    *,
    project_name: str | None,
    host: str | None,
    port: int | None,
    pulse_toml: Path | None,
) -> PulseConnection:
    """Resolve Pulse API connection from CLI flags, TOML, or environment."""
    if pulse_toml is not None:
        return _connection_from_toml(pulse_toml, project_name=project_name)

    toml_path = find_pulse_project_toml()
    if toml_path is not None and (project_name is None and host is None and port is None):
        return _connection_from_toml(toml_path, project_name=project_name)

    from pulse_sdk.config import PulseSDKConfig

    env = PulseSDKConfig.from_environment()
    resolved_name = (project_name or env.project_name).strip()
    resolved_host = (host or env.host).strip()
    resolved_port = port if port is not None else env.port
    if not resolved_name:
        raise click.ClickException(
            "Pulse project name is required. Pass --pulse-project, set PULSE_PROJECT_NAME, "
            "or run from a directory with .pulse/project.toml."
        )
    return PulseConnection(
        host=resolved_host,
        port=resolved_port,
        project_name=resolved_name,
        config_path=toml_path,
    )


def open_pulse_client(connection: PulseConnection) -> PulseClient:
    return PulseClient(
        project_name=connection.project_name,
        host=connection.host,
        port=connection.port,
    )


def _seismic_endpoint(client: PulseClient, seismic_type: SeismicType) -> BaseSeismicEndpoint:
    attr = SEISMIC_ENDPOINTS[seismic_type]
    return getattr(client, attr)


def fetch_seismic_paths(
    client: PulseClient,
    *,
    seismic_type: SeismicType,
    trace_start_time_min: datetime,
    trace_start_time_max: datetime,
    status: str | None = None,
    sort_by: str = "trace_start_time",
) -> list[str]:
    """Return filesystem paths for seismic rows overlapping the trace window."""
    endpoint = _seismic_endpoint(client, seismic_type)
    filters = [
        endpoint._trace_window_overlap_filter(trace_start_time_min, trace_start_time_max)
    ]
    if status is not None:
        filters.append({"field": "status", "op": "eq", "value": status})

    sort = None
    if sort_by:
        direction = "desc" if sort_by.startswith("-") else "asc"
        field = sort_by.lstrip("-")
        sort = [{"field": field, "direction": direction}]

    paths: list[str] = []
    page = 1
    while True:
        result = endpoint.search(
            filters=filters,
            sort=sort,
            page_size=1000,
            page_number=page,
        )
        for item in result.data:
            path = getattr(item, "path", None)
            if path:
                paths.append(path)
        if not result.has_next_page:
            break
        page += 1

    if not paths:
        raise click.ClickException(
            f"No {seismic_type} seismic files found for trace window "
            f"{trace_start_time_min.isoformat()} .. {trace_start_time_max.isoformat()}"
            + (f" with status={status!r}" if status else "")
        )
    return paths


def write_filelist(paths: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(paths) + "\n", encoding="utf-8")
