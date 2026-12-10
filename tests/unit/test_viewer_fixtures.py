import importlib.util
import json
import subprocess
import sys

from nasma.telemetry import report

from ..conftest import ROOT, needs_viewer


@needs_viewer
def test_the_runner_still_writes_what_the_viewer_fixtures_hold():
    """A field the viewer's recorded episodes have, and a fresh run lacks, was renamed or removed."""
    result = subprocess.run(
        [sys.executable, 'scripts/viewer_fixtures.py', '--check'], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@needs_viewer
def test_the_report_leaves_out_what_the_viewer_leaves_out():
    """`viewer/src/data/index.test.ts` reads the same folder and expects the same counts."""
    folder = ROOT / 'viewer' / 'src' / 'data' / '__fixtures__' / 'planned'
    inside, outside = report.load_planned(folder)
    (row,) = report.table(inside, ('experiment',))
    expected = json.loads((folder / 'expected.json').read_text())
    assert {'episodes': row['episodes'], 'recovered': row['recovered'], 'left_out': len(outside)} == {
        k: expected[k] for k in ('episodes', 'recovered', 'left_out')
    }
    assert row['recovery_rate'] == expected['recovered'] / expected['scored']


def test_the_shape_holds_the_fields_of_the_event_itself():
    spec = importlib.util.spec_from_file_location('viewer_fixtures', ROOT / 'scripts' / 'viewer_fixtures.py')
    fixtures = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixtures)
    shape = fixtures.shape('{"type": "x", "subject": null, "t": 1, "data": {"a": 1}}\n', '{}')
    assert {'x', 'x.subject', 'x.t', 'x.data.a'} <= shape
