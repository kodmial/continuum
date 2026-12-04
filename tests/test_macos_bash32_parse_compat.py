"""Guard the bash 3.2 parser bug that breaks macOS ``run:`` scripts.

macOS runners execute embedded workflow scripts with /bin/bash 3.2. That
parser mis-tracks quotes while it scans a here-document that sits inside a
command substitution: an apostrophe in the here-document body makes it look
for a closing ``'`` and the step dies with::

    unexpected EOF while looking for matching `''

before the script runs at all. Moving the here-document into a function (and
calling the function from ``$(...)``) keeps the construct out of the
substitution, so bash 3.2 parses it. Every macOS-capable job must stay clear
of a here-document inside a command substitution.
"""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"

# ``$(cat <<EOF``, ``$(some_cmd <<'EOF'``; here-strings (``<<<``) do not match.
HEREDOC_IN_SUBSTITUTION = re.compile(
    r"\$\([^)]*<<-?\s*['\"]?(?P<delimiter>[A-Za-z_][A-Za-z0-9_]*)['\"]?"
)


def _is_macos_capable(runs_on):
    if isinstance(runs_on, list):
        return any(_is_macos_capable(item) for item in runs_on)
    if not isinstance(runs_on, str):
        return False
    return "${{" in runs_on or runs_on.startswith("macos-")


def _collect_runs(node, out):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "run" and isinstance(value, str):
                out.append(value)
            else:
                _collect_runs(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_runs(item, out)


def _macos_scripts():
    """Yield (origin, script) for every run: body in a macOS-capable job."""
    for path in sorted(WORKFLOWS.glob("*.yml")):
        data = yaml.safe_load(path.read_text())
        for name, job in (data.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            if not _is_macos_capable(job.get("runs-on")):
                continue
            scripts = []
            _collect_runs(job, scripts)
            for script in scripts:
                yield f"{path.name}:{name}", script


def _heredoc_substitution_offenders(origin, script):
    """Flag here-documents inside ``$(...)`` whose body contains an apostrophe.

    bash 3.2 scans the here-document body while looking for the closing
    ``)`` and treats an apostrophe as the start of a single-quoted region,
    so the step dies before it runs. A here-document body without an
    apostrophe parses, but the pairing is still fragile, hence the rule.
    """
    lines = script.splitlines()
    offenders = []
    index = 0
    while index < len(lines):
        line = lines[index]
        match = None if line.lstrip().startswith("#") else HEREDOC_IN_SUBSTITUTION.search(line)
        if not match:
            index += 1
            continue
        delimiter = match.group("delimiter")
        body = []
        cursor = index + 1
        while cursor < len(lines) and lines[cursor].strip() != delimiter:
            body.append(lines[cursor])
            cursor += 1
        if "'" in "\n".join(body):
            offenders.append(
                f"{origin}:{index + 1}: {match.group(0).strip()}"
            )
        index = cursor + 1
    return offenders


def _bash_version():
    result = subprocess.run(
        ["/bin/bash", "-c", "printf '%s' \"$BASH_VERSION\""],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def _parse_with_bash32(script):
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as handle:
        handle.write(script)
        path = handle.name
    try:
        return subprocess.run(
            ["/bin/bash", "-n", path], capture_output=True, text=True, check=False
        )
    finally:
        Path(path).unlink(missing_ok=True)


class MacOSBash32ParseCompatibilityTests(unittest.TestCase):
    def test_macos_embedded_scripts_avoid_heredoc_in_command_substitution(self):
        offenders = []
        checked = []
        for origin, script in _macos_scripts():
            checked.append(origin)
            offenders.extend(_heredoc_substitution_offenders(origin, script))
        # Guard against the check silently covering nothing.
        self.assertIn("continuum-opencode.yml:opencode", checked)
        self.assertEqual(offenders, [], "\n".join(offenders))

    @unittest.skipUnless(
        _bash_version().startswith("3.2."),
        "the bash 3.2 parser bug only reproduces on bash 3.2",
    )
    def test_macos_embedded_scripts_parse_under_bash32(self):
        failures = []
        checked = 0
        for origin, script in _macos_scripts():
            checked += 1
            result = _parse_with_bash32(script)
            if result.returncode != 0:
                first = (result.stderr.strip().splitlines() or ["parse failed"])[0]
                failures.append(f"{origin}: {first}")
        self.assertGreater(checked, 0)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_detector_flags_the_reported_heredoc_substitution(self):
        script = (
            'VERIFIER_PROMPT="$(cat <<EOF\n'
            "- Check the repository's existing contracts.\n"
            "EOF\n"
            ')"\n'
        )
        offenders = _heredoc_substitution_offenders("fixture", script)
        self.assertEqual(len(offenders), 1)
        self.assertIn("$(cat <<EOF", offenders[0])

    def test_detector_allows_a_heredoc_body_without_apostrophes(self):
        script = (
            'identity="$(python3 - <<PY\n'
            'print("no quote marks here")\n'
            "PY\n"
            ')"\n'
        )
        self.assertEqual(_heredoc_substitution_offenders("fixture", script), [])

    def test_detector_ignores_here_strings(self):
        script = 'title="$(sed -n 1p <<<"$body")"\n'
        self.assertEqual(_heredoc_substitution_offenders("fixture", script), [])


if __name__ == "__main__":
    unittest.main()
