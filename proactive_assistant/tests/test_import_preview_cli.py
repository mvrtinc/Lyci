"""Subprocess tests for scripts/preview_memory_import.py (no DB/models/network)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts' / 'preview_memory_import.py'


def _run(args, timeout=15):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        timeout=timeout,
    )


def test_help_returns_zero():
    proc = _run(['--help'])
    assert proc.returncode == 0
    assert '--legacy' in proc.stdout.decode('utf-8', 'replace')


def test_invalid_zip_nonzero_no_report_input_unchanged(tmp_path):
    bad_zip = tmp_path / 'bad.zip'
    payload = b'not a zip PRIVATE_MARKER_XYZ'
    bad_zip.write_bytes(payload)
    destination = tmp_path / 'report.json'

    proc = _run(['--legacy', str(bad_zip), '--destination', str(destination)])

    assert proc.returncode != 0
    combined = (proc.stdout + proc.stderr).decode('utf-8', 'replace')
    assert 'Traceback' not in combined
    assert 'PRIVATE_MARKER_XYZ' not in combined
    assert not destination.exists()
    assert bad_zip.read_bytes() == payload


def test_existing_destination_rejected_bytes_unchanged(tmp_path):
    destination = tmp_path / 'report.json'
    original = b'{"existing": true}'
    destination.write_bytes(original)

    proc = _run(
        ['--legacy', str(tmp_path / 'missing.zip'), '--destination', str(destination)]
    )

    assert proc.returncode != 0
    assert 'Traceback' not in (proc.stdout + proc.stderr).decode('utf-8', 'replace')
    assert destination.read_bytes() == original
