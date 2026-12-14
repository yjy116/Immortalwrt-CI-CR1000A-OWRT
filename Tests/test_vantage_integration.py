"""Exercise the package transform, including its upstream-drift failure path."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

from test_compatibility import REPO, run_bash

SOURCE = Path(os.environ["WRT_VANTAGE_CHECK"])
PLUGIN = Path("luci-app-vantage/root/usr/share/rpcd/ucode/luci.vantage")
MODULE = Path("luci-app-vantage/root/usr/share/ucode/vantage_bridge.uc")
BRIDGE_IMPORT = "import { read_bridge_fdb } from 'vantage_bridge';"
PYTHON = 'python3() { "$TEST_PYTHON" "$@"; }; export -f python3\n'


def run_transform(root, code=None):
    command = code or f'bash "{REPO.as_posix()}/Scripts/Vantage.sh" "$PWD"'
    return run_bash("set -e\n" + PYTHON + command, root, {
        "GITHUB_WORKSPACE": root.as_posix(), "TEST_PYTHON": Path(sys.executable).as_posix(),
    })


class VantageIntegrationTests(unittest.TestCase):
    def test_shared_workflow_installs_collector_without_changing_other_package_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "wrt/package/luci-theme-vantage"
            shutil.copytree(SOURCE / "luci-app-vantage", package / "luci-app-vantage")
            original = {p.relative_to(package): p.read_bytes()
                        for p in package.rglob("*") if p.is_file()}
            scripts = root / "Scripts"
            scripts.mkdir()
            for name in ("Packages.sh", "Handles.sh", "UpnpSource.sh"):
                path = scripts / name
                path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                path.chmod(0o755)
            for path in (REPO / "Scripts").glob("Vantage.*"):
                shutil.copyfile(path, scripts / path.name)
            shutil.copytree(REPO / "Patches/vantage", root / "Patches/vantage")
            workflow = yaml.safe_load((REPO / ".github/workflows/WRT-CORE.yml").read_text(encoding="utf-8"))
            steps = next(job["steps"] for job in workflow["jobs"].values() if "steps" in job)
            code = next(step["run"] for step in steps if step.get("name") == "Custom Packages")
            try:
                run_transform(root, code)
            except subprocess.CalledProcessError as error:
                self.fail(error.stdout + error.stderr)
            self.assertEqual((REPO / "Patches/vantage/vantage_bridge.uc").read_bytes(),
                             (package / MODULE).read_bytes())
            self.assertNotEqual(original[PLUGIN], (package / PLUGIN).read_bytes())
            self.assert_software_only_collector(
                original[PLUGIN].decode("utf-8").replace("\r\n", "\n"),
                (package / PLUGIN).read_text(encoding="utf-8"))
            self.assertEqual(set(original) | {MODULE},
                             {p.relative_to(package) for p in package.rglob("*") if p.is_file()})
            for path, data in original.items():
                if path != PLUGIN:
                    self.assertEqual(data, (package / path).read_bytes(), str(path))

    def assert_software_only_collector(self, original, actual):
        self.assertEqual(actual.count(BRIDGE_IMPORT), 1)
        self.assertIn("read_bridge_fdb(NET, FDB_LIMIT, FDB_ENTRY)", actual)
        before = [line for line in original.splitlines() if line.startswith("import ")]
        after = [line for line in actual.splitlines()
                 if line.startswith("import ") and line != BRIDGE_IMPORT]
        self.assertEqual(before, after)
        code = re.sub(r"//[^\n]*", "", actual)
        for obsolete in ("AF_BRIDGE", "bridge_table", "fdb_last",
                         "fdb_le", "FDB_DUMP_S", "FDB_PARSE"):
            self.assertNotIn(obsolete, code)
        # Keep newer upstream wireless, aliases, quiet clients and thermal code.
        first, last = "function norm_mac(v)", "function netdev(v)"
        self.assertEqual(original[original.index(first):original.index(last)],
                         actual[actual.index(first):actual.index(last)])
        # Preserve IPv4/IPv6 neighbours and route lookup after the wired collector.
        signature = next(line for line in original.splitlines() if line.startswith("function wired("))
        self.assertEqual(actual.splitlines().count(signature), 1)
        before_wired, after_wired = (text.split(signature, 1)[1] for text in (original, actual))
        collector, suffix = after_wired.split("\n}\n", 1)
        self.assertNotIn("RTM_GETNEIGH", collector)
        # Only the cache reset may disappear from the upstream error path.
        start = before_wired.index("let out = [], per = {};")
        end = before_wired.index("\n\t\t});", before_wired.index("push(out, {", start))
        expected = before_wired[start:end].replace("\t\tfdb_last = null;\n", "")
        self.assertIn(expected, collector)
        self.assertEqual(before_wired.split("\n}\n", 1)[1], suffix)
        for line in original.splitlines():
            if line.startswith("const NEIGH_FRESH_S "):
                self.assertIn(line, actual.splitlines())

    def test_unrelated_import_order_does_not_break_collector_adaptation(self):
        source = (SOURCE / PLUGIN).read_text(encoding="utf-8")
        imports = [line for line in source.splitlines() if line.startswith("import ")]
        self.check_adaptation(source.replace("\n".join(imports), "\n".join(reversed(imports))))

    def test_cache_policy_and_comment_changes_do_not_break_adaptation(self):
        source = (SOURCE / PLUGIN).read_text(encoding="utf-8")
        source = re.sub(r"(?m)^[ \t]*//.*\n", "", source)
        changed = source.replace("if (fdb_last &&", "if (fdb_last && tb.sig !== null &&")
        self.assertNotEqual(source, changed)
        self.check_adaptation(changed)

    def test_unrelated_local_variable_is_preserved(self):
        source = (SOURCE / PLUGIN).read_text(encoding="utf-8")
        self.check_adaptation(source + "\nfunction other() { let tb = {}; return tb; }\n")

    def test_wired_reply_contract_survives_cache_removal(self):
        source = (SOURCE / PLUGIN).read_text(encoding="utf-8")
        # Exercise the reply contract even when testing an older checkout.
        if "function wired()" in source:
            source = source.replace("function wired()", "function wired(reply)")
            source = source.replace("hosts = wired()", "reply = {}, hosts = wired(reply)")
            source = source.replace("let reply = (hosts == null) ? { hosts: [], crowded: true } : { hosts };",
                                    "reply.hosts = hosts ?? [];\n\t\t\tif (hosts == null) reply.crowded = true;")
            source = source.replace("let out = [], per = {};\n", """let out = [], per = {};
\tif (type(fdb) != 'array') {
\t\tfdb_last = null;
\t\treply.unavailable = true;
\t\treturn out;
\t}
""", 1)
        else:
            source = source.replace("function wired(reply)", "function wired( reply )")
        self.check_adaptation(source)

    def test_unexpected_cache_read_rejected_before_install(self):
        self.assert_upstream_drift_rejected("let out = [], per = {};",
                                            "let out = [], per = {};\n\tif (fdb_last) return [];")

    def check_adaptation(self, original):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = root / PLUGIN
            plugin.parent.mkdir(parents=True)
            source = (SOURCE / PLUGIN).read_text(encoding="utf-8")
            self.assertNotEqual(source, original)
            plugin.write_text(original, encoding="utf-8")
            run_transform(root)
            self.assert_software_only_collector(original, plugin.read_text(encoding="utf-8"))

    def test_changed_upstream_query_fails_before_modifying_package(self):
        self.assert_upstream_drift_rejected(
            "{ family: rtnl.const.AF_BRIDGE }", "{ family: upstream_bridge_family }")

    def test_missing_netlink_import_fails_before_modifying_package(self):
        self.assert_upstream_drift_rejected("import * as rtnl from 'rtnl';", "")

    def test_duplicate_hardware_query_rejected_even_inside_removed_cache(self):
        query = "rtnl.request(rtnl.const.RTM_GETNEIGH, rtnl.const.NLM_F_DUMP, { family: rtnl.const.AF_BRIDGE });"
        self.assert_upstream_drift_rejected("function bridge_table() {",
                                            "function bridge_table() {\n\t" + query)

    def test_incompatible_record_layout_fails_before_install(self):
        self.assert_upstream_drift_rejected("const FDB_ENTRY = 16;", "const FDB_ENTRY = 32;")

    def test_missing_per_port_limit_fails_before_install(self):
        self.assert_upstream_drift_rejected(">= MAX_PER_PORT", ">= another_limit")

    def test_missing_flood_budget_fails_before_install(self):
        self.assert_upstream_drift_rejected("const FDB_LIMIT =", "const other_limit =")

    def test_duplicate_fdb_constant_fails_before_modifying_package(self):
        self.assert_upstream_drift_rejected("const FDB_PARSE =",
                                            "const FDB_PARSE = 1;\nconst FDB_PARSE =")

    def assert_upstream_drift_rejected(self, old, new):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = root / PLUGIN
            plugin.parent.mkdir(parents=True)
            source = (SOURCE / PLUGIN).read_text(encoding="utf-8")
            self.assertIn(old, source)
            original = source.replace(old, new)
            plugin.write_text(original, encoding="utf-8")
            with self.assertRaises(subprocess.CalledProcessError):
                run_transform(root)
            self.assertEqual(original, plugin.read_text(encoding="utf-8"))
            self.assertFalse((root / MODULE).exists())


if __name__ == "__main__":
    unittest.main()
