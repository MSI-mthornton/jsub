from __future__ import annotations

from pathlib import Path

import pytest

from jsub.submit_array import (
    PULSE_FILE_ID_RE,
    build_array_spec,
    extract_file_id,
    file_id_substitutions,
    render_script,
    resolve_input_files,
    split_file_id,
    write_master_submission_script,
)


def test_build_array_spec_with_cap() -> None:
    assert build_array_spec(3, None) == "0-2"
    assert build_array_spec(3, 10) == "0-2%10"


def test_render_script_replaces_tokens() -> None:
    rendered = render_script(
        "IN={INPUT_FILE} ID={FILE_ID}",
        {"{INPUT_FILE}": "/data/a.pset", "{FILE_ID}": "250101_120000"},
    )
    assert rendered == "IN=/data/a.pset ID=250101_120000"


def test_extract_file_id_pulse_default() -> None:
    file_id = extract_file_id(
        "/data/proc/OXY_BP_250101_120000.pset",
        None,
        default_pattern=PULSE_FILE_ID_RE,
    )
    assert file_id == "250101_120000"


def test_split_file_id() -> None:
    assert split_file_id("250101_120000") == ("250101", "120000")


def test_file_id_substitutions_includes_date_and_time_only() -> None:
    subs = file_id_substitutions(
        "/data/proc/OXY_BP_250101_120000.pset",
        "DATE={FILE_DATE} TIME={FILE_TIME}",
        None,
        default_pattern=PULSE_FILE_ID_RE,
    )
    assert subs == {"{FILE_DATE}": "250101", "{FILE_TIME}": "120000"}


def test_file_id_substitutions_includes_all_tokens() -> None:
    subs = file_id_substitutions(
        "/data/proc/OXY_BP_250101_120000.pset",
        "ID={FILE_ID} DATE={FILE_DATE} TIME={FILE_TIME}",
        None,
        default_pattern=PULSE_FILE_ID_RE,
    )
    assert subs == {
        "{FILE_ID}": "250101_120000",
        "{FILE_DATE}": "250101",
        "{FILE_TIME}": "120000",
    }


def test_master_script_omits_output_directives_without_output_dir(tmp_path: Path) -> None:
    script_path = tmp_path / "job_0000.sh"
    script_path.write_text("#!/bin/bash\n")
    master = write_master_submission_script(
        job_name="test_job",
        partition="DevTest",
        time_limit="01:00:00",
        gpus=1,
        cpus_per_task=28,
        mem_per_gpu="58G",
        scripts_dir=tmp_path,
        script_paths=[script_path],
        array_spec="0-0",
        output_dir=None,
    )
    content = master.read_text()
    assert "#SBATCH --output=" not in content
    assert "#SBATCH --error=" not in content


def test_master_script_includes_output_directives_with_output_dir(tmp_path: Path) -> None:
    script_path = tmp_path / "job_0000.sh"
    script_path.write_text("#!/bin/bash\n")
    out_dir = tmp_path / "logs"
    master = write_master_submission_script(
        job_name="test_job",
        partition="DevTest",
        time_limit="01:00:00",
        gpus=1,
        cpus_per_task=28,
        mem_per_gpu="58G",
        scripts_dir=tmp_path,
        script_paths=[script_path],
        array_spec="0-0",
        output_dir=out_dir,
    )
    content = master.read_text()
    assert f"#SBATCH --output={out_dir}/test_job_%A_%a.out" in content
    assert f"#SBATCH --error={out_dir}/test_job_%A_%a.err" in content


def test_resolve_input_files_requires_source(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="Provide --filelist or both --since and --until"):
        resolve_input_files(
            filelist=None,
            since=None,
            until=None,
            seismic_type="merge",
            pulse_project=None,
            pulse_host=None,
            pulse_port=None,
            pulse_toml=None,
            pulse_status=None,
            pulse_sort="trace_start_time",
            write_filelist=None,
        )


def test_resolve_input_files_from_filelist(tmp_path: Path) -> None:
    filelist = tmp_path / "files.lst"
    filelist.write_text("/data/a.pset\n/data/b.pset\n")
    paths = resolve_input_files(
        filelist=str(filelist),
        since=None,
        until=None,
        seismic_type="merge",
        pulse_project=None,
        pulse_host=None,
        pulse_port=None,
        pulse_toml=None,
        pulse_status=None,
        pulse_sort="trace_start_time",
        write_filelist=None,
    )
    assert paths == ["/data/a.pset", "/data/b.pset"]


def test_resolve_input_files_rejects_both_sources(tmp_path: Path) -> None:
    filelist = tmp_path / "files.lst"
    filelist.write_text("/data/a.pset\n")
    with pytest.raises(Exception, match="not both"):
        resolve_input_files(
            filelist=str(filelist),
            since="2025-01-01T00:00:00+00:00",
            until="2025-01-02T00:00:00+00:00",
            seismic_type="merge",
            pulse_project=None,
            pulse_host=None,
            pulse_port=None,
            pulse_toml=None,
            pulse_status=None,
            pulse_sort="trace_start_time",
            write_filelist=None,
        )
