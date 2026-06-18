from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from jsub.pulse_source import (
    PulseConnection,
    fetch_seismic_paths,
    find_pulse_project_toml,
    parse_trace_time,
    resolve_pulse_connection,
    write_filelist,
)


def test_parse_trace_time_accepts_z_suffix() -> None:
    parsed = parse_trace_time("2025-06-01T12:00:00Z", field_name="since")
    assert parsed.tzinfo is not None
    assert parsed.year == 2025


def test_find_pulse_project_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project_root = tmp_path / "workflow"
    toml = project_root / ".pulse" / "project.toml"
    toml.parent.mkdir(parents=True)
    toml.write_text("[pulse]\nhost='h'\nport=8000\nproject_name='p'\n")
    monkeypatch.chdir(project_root)
    assert find_pulse_project_toml() == toml


def test_resolve_pulse_connection_from_toml(tmp_path: Path) -> None:
    toml = tmp_path / ".pulse" / "project.toml"
    toml.parent.mkdir(parents=True)
    toml.write_text(
        "[pulse]\nhost='pulse.local'\nport=9001\nproject_name='brown-pelican'\n"
    )
    conn = resolve_pulse_connection(
        project_name=None,
        host=None,
        port=None,
        pulse_toml=toml,
    )
    assert conn == PulseConnection(
        host="pulse.local",
        port=9001,
        project_name="brown-pelican",
        config_path=toml,
    )


def test_fetch_seismic_paths_paginates() -> None:
    item_a = MagicMock(path="/data/a.pset")
    item_b = MagicMock(path="/data/b.pset")
    page1 = MagicMock(data=[item_a], has_next_page=True)
    page2 = MagicMock(data=[item_b], has_next_page=False)

    endpoint = MagicMock()
    endpoint.search.side_effect = [page1, page2]
    endpoint._trace_window_overlap_filter.return_value = {"field": "trace_window"}

    client = MagicMock()
    client.merge_seismic = endpoint

    t0 = datetime(2025, 1, 1, tzinfo=UTC)
    t1 = datetime(2025, 1, 2, tzinfo=UTC)
    paths = fetch_seismic_paths(
        client,
        seismic_type="merge",
        trace_start_time_min=t0,
        trace_start_time_max=t1,
    )
    assert paths == ["/data/a.pset", "/data/b.pset"]
    assert endpoint.search.call_count == 2


def test_write_filelist(tmp_path: Path) -> None:
    out = tmp_path / "files.lst"
    write_filelist(["/a", "/b"], out)
    assert out.read_text() == "/a\n/b\n"
