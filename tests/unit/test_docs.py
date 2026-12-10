import re
import subprocess
import sys

from ..conftest import ROOT, needs_git


def test_the_generated_reference_is_up_to_date():
    result = subprocess.run(
        [sys.executable, 'scripts/reference.py', '--check'], cwd=ROOT, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_every_flag_in_the_cli_reference_is_accepted():
    """The page is generated, so check it against the parser itself: a flag it lists must parse."""
    import re

    import typer.main

    from nasma.runner.cli import app

    group = typer.main.get_command(app)
    context = type(group.make_context('nasma', [], resilient_parsing=True))
    page = (ROOT / 'docs' / 'reference' / 'cli.md').read_text()
    checked = 0
    for section in re.split(r'^## ', page, flags=re.M)[1:]:
        words = section.split('`')[1].split()  # `nasma` or `nasma <command>`
        command = group.commands[words[1]] if len(words) > 1 else group
        parser = command.make_parser(context(command, info_name=words[-1]))
        for row in re.findall(r'^\| (`-.*?) \|', section, flags=re.M):
            for flag in re.findall(r'`(-[^`]+)`', row):
                parser.parse_args([flag, 'x'])  # NoSuchOption if the command does not take it
                checked += 1
    assert checked >= 15


def test_the_fault_kind_example_in_extending_md_is_admitted(tmp_path):
    """The guide's files, saved as it says, run with its command (one repeat, output kept out of runs/)."""
    import re

    section = (ROOT / 'docs' / 'guides' / 'extending.md').read_text().split('## A fault kind')[1].split('\n## ')[0]
    blocks = re.findall(r'```(\w+)\n(.*?)```', section, flags=re.S)
    (code, scenario, experiment, command) = (text for _, text in blocks)
    mine, checkout = tmp_path / 'mine', tmp_path / 'checkout'
    mine.mkdir()
    checkout.mkdir()
    (checkout / 'configs').symlink_to(ROOT / 'configs')
    (mine / 'web_drop.py').write_text(code)
    (mine / 'web-drop.yaml').write_text(scenario)
    (mine / 'web-drop-sim.yaml').write_text(experiment)
    argv = command.split()
    assert argv[:2] == ['uv', 'run']
    result = subprocess.run(
        [sys.executable, *argv[3:], '--repeats', '1', '--output', str(tmp_path / 'out')],
        cwd=checkout,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'web-drop: admitted' in result.stdout


@needs_git
def test_every_relative_link_outside_docs_resolves():
    """The viewer's tests check the links in docs/; these files are read on GitHub and by agents."""
    pages = [ROOT / name for name in ('README.md', 'CONTRIBUTING.md', 'AGENTS.md')]
    pages += sorted((ROOT / '.agents').rglob('*.md'))
    broken = []
    for page in pages:
        text = re.sub(r'```.*?```', '', page.read_text(), flags=re.DOTALL)  # not the code blocks
        for target in re.findall(r'\]\(([^)\s]+)\)', text):
            path = target.split('#')[0]
            if path and not re.match(r'[a-z]+:', path) and not (page.parent / path).exists():
                broken.append(f'{page.relative_to(ROOT)}: {target}')
    assert not broken, broken
