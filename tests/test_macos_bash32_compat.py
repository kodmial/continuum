"""macOS runners execute ``run:`` scripts with /bin/bash 3.2.

Bash 4-only syntax fails the step with "bad substitution" (for example
``${TASK_REPO,,}``) before any agent work starts. Every job that can run
on macOS must therefore stay within the bash 3.2 feature set.
"""
import re
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
ACTIONS = ROOT / ".github/actions"
MACOS_SCRIPTS = (
    ROOT / ".github/scripts/continuum_pr_staging.sh",
    ROOT / ".github/scripts/opencode_429_wrapper.sh",
    ROOT / ".github/actions/agent-toolchain/bootstrap.sh",
    ROOT / ".github/actions/agent-toolchain/resolve.sh",
)

BASH4_PATTERNS = (
    ("lowercase expansion", re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?,{1,2}\}")),
    ("uppercase expansion", re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\^{1,2}\}")),
    ("associative array", re.compile(r"\b(?:declare|local|typeset)\s+-[A-Za-z]*A\b")),
    ("mapfile/readarray", re.compile(r"\b(?:mapfile|readarray)\b")),
    ("test -v", re.compile(r"\[\[\s+-v\s")),
    ("append redirect", re.compile(r"&>>")),
    ("wait -n", re.compile(r"\bwait\s+-n\b")),
    ("parameter transformation", re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*@[A-Za-z]\}")),
    ("case fallthrough", re.compile(r";;&")),
    ("coproc", re.compile(r"\bcoproc\b")),
    ("globstar", re.compile(r"shopt\s+-s\s+globstar")),
    ("negative array index", re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\[-[0-9]+\]")),
)
# ${var:offset:length} is bash 3.2-compatible (bash 2.0+) and is not listed.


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


def _find_offenders(origin, scripts):
    offenders = []
    for script in scripts:
        for number, line in enumerate(script.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for label, pattern in BASH4_PATTERNS:
                match = pattern.search(line)
                if match:
                    offenders.append(
                        f"{origin}:{number}: {label}: {match.group(0)}"
                    )
    return offenders


class MacOSBash32CompatibilityTests(unittest.TestCase):
    def test_macos_capable_jobs_avoid_bash4_only_syntax(self):
        offenders = []
        checked = []
        for path in sorted(WORKFLOWS.glob("*.yml")):
            data = yaml.safe_load(path.read_text())
            for name, job in (data.get("jobs") or {}).items():
                if not isinstance(job, dict):
                    continue
                if not _is_macos_capable(job.get("runs-on")):
                    continue
                checked.append(f"{path.name}:{name}")
                scripts = []
                _collect_runs(job, scripts)
                offenders.extend(
                    _find_offenders(f"{path.name}:{name}", scripts)
                )
        # Guard against the check silently covering nothing.
        self.assertIn("continuum-opencode.yml:opencode", checked)
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_macos_composite_actions_avoid_bash4_only_syntax(self):
        offenders = []
        checked = []
        for path in sorted(ACTIONS.glob("*/action.yml")):
            data = yaml.safe_load(path.read_text())
            runs = []
            _collect_runs(data.get("runs"), runs)
            if not runs:
                continue
            checked.append(path.parent.name)
            offenders.extend(_find_offenders(path.parent.name, runs))
        self.assertIn("agent-toolchain", checked)
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_macos_sourced_helper_scripts_avoid_bash4_only_syntax(self):
        scripts = [path.read_text() for path in MACOS_SCRIPTS]
        offenders = _find_offenders("scripts", scripts)
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_detects_the_reported_bad_substitution(self):
        offenders = _find_offenders(
            "fixture", ['[[ "${TASK_REPO,,}" == "${GITHUB_REPOSITORY,,}" ]]']
        )
        self.assertTrue(offenders)
        self.assertTrue(any("lowercase expansion" in item for item in offenders))


if __name__ == "__main__":
    unittest.main()
