"""What the Mininet backend's doctor says about k6, without Mininet: fake binaries on PATH."""

import pytest

from nasma.environment.backends.mininet import MininetBackend


@pytest.mark.parametrize(
    ('content', 'available', 'detail'),
    [
        ('#!/bin/sh\necho k6 v2.4.0\n', True, 'available'),
        # Bytes the kernel cannot execute, as an amd64 binary is on an arm64 machine.
        ('\x7fELF not for this machine\n', False, 'cannot run here'),
        ('#!/bin/sh\necho broken; exit 3\n', False, '`k6 version` failed: broken'),
    ],
)
async def test_doctor_reports_k6_only_when_it_runs(tmp_path, monkeypatch, content, available, detail):
    k6 = tmp_path / 'k6'
    k6.write_text(content)
    k6.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path))
    check = next(c for c in await MininetBackend().doctor() if c.name == 'k6')
    assert check.ok is available
    assert detail in check.detail


async def test_doctor_reports_whether_frr_is_installed(tmp_path, monkeypatch):
    from nasma.environment.backends.linux import frr

    monkeypatch.setenv('PATH', str(tmp_path))
    monkeypatch.setattr(frr, 'available', lambda: False)
    check = next(c for c in await MininetBackend().doctor() if c.name == 'frr')
    assert not check.ok and not check.required and 'FRR is not installed' in check.detail
