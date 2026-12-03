"""Work Lock #68: pinned, standalone, credential-free GitHub cache bootstrap contract."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/agent-toolchain"


class ToolchainCacheContractTests(unittest.TestCase):
    def test_manifest_pins_exact_releases(self):
        data = json.loads((ACTION / "toolchain.json").read_text())
        self.assertRegex(data["opencode_version"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(data["pr_agent_version"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(data["cache_epoch"], r"^[a-zA-Z0-9-]+$")

    def test_cache_requires_actual_binary_hash_version_and_release_digest(self):
        action = (ACTION / "action.yml").read_text()
        shell = (ACTION / "bootstrap.sh").read_text()
        self.assertIn("actions/cache@5a3ec84eff668545956fd18022155c47e93e2684", action)
        self.assertIn("sha256sum -c", shell)
        self.assertIn("Missing verified GitHub release-asset digest", shell)
        self.assertIn("SHA256 mismatch", shell)
        self.assertNotIn("image-digest", shell)
        self.assertNotIn("TAP_PAT", action)
        self.assertNotIn("secrets.", action)

    def test_sums_file_is_optional_for_historical_rollbacks(self):
        # v1.18.34 and v1.19.3 have no SHA256SUMS asset; an override must still
        # be installable using the authenticated release-asset digest alone.
        shell = (ACTION / "bootstrap.sh").read_text()
        self.assertIn("publishes no SHA256SUMS", shell)
        self.assertNotIn("Failed to fetch OpenCode release SHA256SUMS", shell)

    def test_pr_agent_wheel_pin_and_authenticated_metadata(self):
        manifest = json.loads((ACTION / "toolchain.json").read_text())
        wheel_hash = manifest["pr_agent_wheel_sha256"][manifest["pr_agent_version"]]
        self.assertRegex(wheel_hash, r"^[0-9a-f]{64}$")
        shell = (ACTION / "bootstrap.sh").read_text()
        action = (ACTION / "action.yml").read_text()
        self.assertIn("pr_agent-$CONTINUUM_PR_AGENT_VERSION", shell)
        self.assertIn("pip download", shell)
        self.assertIn("PR-Agent official PyPI wheel SHA256 mismatch", shell)
        self.assertIn("sha256sum -c -", shell)
        self.assertIn('Authorization: Bearer $CONTINUUM_GITHUB_TOKEN', shell)
        self.assertIn("CONTINUUM_GITHUB_TOKEN: ${{ github.token }}", action)
        self.assertNotIn("curl -fSL --retry 3 --retry-delay 2 \"$release\"", shell)

    def run_resolve(self, components="opencode", version="",
                    os_name="Linux", arch="X64"):
        with tempfile.TemporaryDirectory() as d:
            output = Path(d) / "out"
            env = dict(os.environ, GITHUB_ACTION_PATH=str(ACTION),
                       GITHUB_OUTPUT=str(output), RUNNER_OS=os_name,
                       RUNNER_ARCH=arch,
                       CONTINUUM_COMPONENTS=components,
                       CONTINUUM_OPENCODE_VERSION_OVERRIDE=version,
                       CONTINUUM_PR_AGENT_VERSION_OVERRIDE="")
            result = subprocess.run(["bash", str(ACTION / "resolve.sh")], env=env,
                                    capture_output=True, text=True)
            return result, output.read_text() if output.exists() else ""

    def test_version_config_and_cache_key(self):
        result, out = self.run_resolve()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = json.loads((ACTION / "toolchain.json").read_text())["opencode_version"]
        self.assertIn(f"opencode_version={expected}", out)
        self.assertIn("Linux-X64", out)
        self.assertIn("cache_key=", out)

    def test_invalid_version_fails_closed(self):
        result, _ = self.run_resolve(version="latest")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid exact SemVer", result.stderr)

    def test_macos_arm64_resolves_with_distinct_cache_key(self):
        # GitHub Actions sets RUNNER_OS=macOS, not the uname-style "Darwin".
        result, out = self.run_resolve(os_name="macOS", arch="ARM64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("macOS-ARM64", out)
        self.assertIn("cache_key=", out)
        linux, linux_out = self.run_resolve(os_name="Linux", arch="X64")
        self.assertEqual(linux.returncode, 0, linux.stderr)
        linux_key = next(
            line.split("=", 1)[1] for line in linux_out.splitlines()
            if line.startswith("cache_key=")
        )
        macos_key = next(
            line.split("=", 1)[1] for line in out.splitlines()
            if line.startswith("cache_key=")
        )
        self.assertNotEqual(linux_key, macos_key)

    def test_invalid_component_fails_closed(self):
        result, _ = self.run_resolve(components="unknown")
        self.assertNotEqual(result.returncode, 0)

    def test_review_bootstrap_selects_supported_python_before_cache(self):
        # Regression: AA PR-Agent run 40146315087 hit Python 3.14 on
        # ubuntu-latest and failed before review (venv requires 3.12).
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/continuum-pr-agent.yml").read_text()
        )
        steps = workflow["jobs"]["pr_agent"]["steps"]
        python_step = next(
            step for step in steps
            if step.get("name") == "Set up Python 3.12 for PR-Agent venv"
        )
        bootstrap_step = next(
            step for step in steps
            if step.get("name") == "Restore verified cached PR-Agent and OpenCode"
        )
        self.assertLess(steps.index(python_step), steps.index(bootstrap_step))
        self.assertEqual(python_step["if"], bootstrap_step["if"])
        self.assertEqual(
            python_step["uses"],
            "actions/setup-python@82c7e631bb3cdc910f68e0081d67478d79c6982d",
        )
        self.assertEqual(python_step["with"]["python-version"], "3.12")
        self.assertIn(
            "PR-Agent venv requires Python 3.12",
            (ACTION / "resolve.sh").read_text(),
        )

    def test_retry_state_handler_requires_runtime_policy_bundle(self):
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/continuum-pr-agent.yml").read_text()
        )
        steps = workflow["jobs"]["pr_agent"]["steps"]
        state_step = next(
            step for step in steps
            if step.get("name") == "Update persistent PR-Agent retry controller state"
        )
        self.assertIn("steps.runtime.outcome == 'success'", str(state_step.get("if", "")))

    def test_no_cached_user_or_secret_data(self):
        action = (ACTION / "action.yml").read_text()
        self.assertIn("~/.cache/continuum/toolchains", action)
        self.assertNotIn("~/.config/opencode", action)
        self.assertNotIn("~/.local/share/opencode", action)
        self.assertNotIn("~/.aws", action)


if __name__ == "__main__":
    unittest.main()
