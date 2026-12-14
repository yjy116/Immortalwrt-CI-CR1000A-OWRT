"""Exercise DAED releases and per-run Honk main snapshots."""

import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml


REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "Scripts/ReleaseSource.py"
COMMIT = "a" * 40
TAG_OBJECT = "b" * 40
PROVIDER = "kenzok8/openwrt-daede"
HONK = "kenzok8/openwrt-honk"
HONK_REF = f"repos/{HONK}/git/ref/heads/main"
TAG = "v2026.10.30-example"
TIMEOUT = 60


def release_fixture():
    return {
        "id": 42, "tag_name": TAG, "target_commitish": "main",
        "draft": False, "prerelease": False,
        "published_at": "2026-10-31T13:38:23Z",
        "html_url": f"https://github.com/{PROVIDER}/releases/tag/{TAG}",
    }


def selection_fixture(commit=COMMIT):
    return {
        "repository": PROVIDER, "tag": TAG, "commit": commit,
        "release_id": 42, "published_at": "2026-10-31T13:38:23Z",
        "url": f"https://github.com/{PROVIDER}/releases/tag/{TAG}",
    }


def honk_selection(commit):
    return {"repository": HONK, "branch": "main", "commit": commit}


class ReleaseSourceTests(unittest.TestCase):
    def load(self):
        self.assertTrue(SCRIPT.is_file(), "Formal release resolver is missing")
        spec = importlib.util.spec_from_file_location("release_source", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def resolve(self, module, *, release=None, annotated=False):
        base = f"repos/{PROVIDER}"
        responses = {
            f"{base}/releases?per_page={module.RELEASE_PAGE_SIZE}&page=1":
                [release or release_fixture()],
            f"{base}/git/ref/tags/{TAG}": {
                "ref": f"refs/tags/{TAG}",
                "object": {"type": "tag" if annotated else "commit",
                           "sha": TAG_OBJECT if annotated else COMMIT},
            },
            f"{base}/git/tags/{TAG_OBJECT}": {"object": {"type": "commit", "sha": COMMIT}},
        }
        return module.resolve_release(PROVIDER, responses.__getitem__)

    def test_lightweight_tag_resolves_commit_not_target_branch(self):
        self.assertEqual(selection_fixture(), self.resolve(self.load()))

    def test_annotated_tag_resolves_to_commit_not_tag_object(self):
        self.assertEqual(COMMIT, self.resolve(self.load(), annotated=True)["commit"])

    def test_shared_resolution_uses_daede_release_and_honk_head_without_tags(self):
        module = self.load()
        honk_head = "c" * 40
        responses = {
            f"repos/{PROVIDER}/releases?per_page={module.RELEASE_PAGE_SIZE}&page=1":
                [release_fixture()],
            f"repos/{PROVIDER}/git/ref/tags/{TAG}": {
                "ref": f"refs/tags/{TAG}", "object": {"type": "commit", "sha": COMMIT}},
            HONK_REF: {"ref": "refs/heads/main", "object": {"type": "commit", "sha": honk_head}},
        }
        # A duplicate lookup or a request for the Honk releases list fails.
        selected = module.resolve_sources(responses.pop)
        self.assertEqual({}, responses)
        self.assertEqual({"daede": selection_fixture(), "honk": honk_selection(honk_head)}, selected)

    def test_honk_rejects_mismatched_ref_non_commit_and_malformed_sha(self):
        module = self.load()
        for ref, kind, sha in (("refs/heads/linux66", "commit", COMMIT),
                               ("refs/heads/main", "tag", COMMIT),
                               ("refs/heads/main", "commit", "main")):
            result = {"ref": ref, "object": {"sha": sha, "type": kind}}
            with self.subTest(result=result), self.assertRaises(ValueError):
                module.resolve_honk({HONK_REF: result}.__getitem__)

    def test_honk_lookup_error_is_not_replaced_by_a_release(self):
        def unavailable(path):
            self.assertEqual(HONK_REF, path)
            raise RuntimeError("main ref unavailable")

        with self.assertRaisesRegex(RuntimeError, "main ref unavailable"):
            self.load().resolve_honk(unavailable)

    def test_honk_checkout_rejects_old_or_mixed_release_metadata(self):
        module = self.load()
        old = {**selection_fixture(), "repository": HONK, "url": f"https://github.com/{HONK}/releases/tag/{TAG}"}
        for value in (old, {**old, "branch": "main"}, honk_selection("main"),
                      {**honk_selection(COMMIT), "branch": "linux66"},
                      {**honk_selection(COMMIT), "repository": PROVIDER}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                module.validate_selection("honk", value)

    def test_honk_main_advances_only_between_runs_not_between_variants(self):
        module = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            upstream = root / "upstream"
            upstream.mkdir()
            git(upstream, "init", "--quiet", "-b", "main")
            identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")

            def fetch(path):
                self.assertEqual(HONK_REF, path)
                head = git(upstream, "rev-parse", "refs/heads/main").strip()
                return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": head}}

            git(upstream, *identity, "commit", "--allow-empty", "-qm", "First")
            snapshot = module.resolve_honk(fetch)
            environment = {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{upstream.as_uri()}.insteadOf",
                "GIT_CONFIG_VALUE_0": f"https://github.com/{HONK}.git",
            }
            with patch.dict(os.environ, environment):
                module.checkout("honk", root / "YES", {"honk": snapshot})
                git(upstream, *identity, "commit", "--allow-empty", "-qm", "Next")
                module.checkout("honk", root / "NO", {"honk": snapshot})
            for variant in ("YES", "NO"):
                self.assertEqual(snapshot["commit"], git(root / variant, "rev-parse", "HEAD").strip())
            self.assertNotEqual(snapshot, module.resolve_honk(fetch))

    def test_nonformal_or_malformed_release_is_rejected(self):
        module = self.load()
        changes = ({"draft": True}, {"prerelease": True}, {"draft": None},
                   {"tag_name": "daed-src"}, {"tag_name": "candidate-r123"},
                   {"tag_name": "v1\ninjected=value"}, {"id": "42"},
                   {"published_at": None}, {"published_at": "invalid"},
                   {"html_url": "https://example.invalid/release"})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.resolve(module, release={**release_fixture(), **change})

    def test_api_failure_is_exposed_without_branch_fallback(self):
        module = self.load()
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            module.resolve_release(PROVIDER, lambda _: (_ for _ in ()).throw(
                RuntimeError("rate limited")))

    def test_invalid_tag_target_and_cycles_are_rejected(self):
        module = self.load()
        for target in ({"type": "tree", "sha": COMMIT},
                       {"type": "commit", "sha": "main"},
                       {"type": "tag", "sha": TAG_OBJECT}):
            def fetch(path):
                if "/releases?" in path:
                    return [release_fixture()]
                return {"ref": f"refs/tags/{TAG}", "object": target}
            with self.subTest(target=target), self.assertRaises(ValueError):
                module.resolve_release(PROVIDER, fetch)

    def test_selection_rejects_wrong_provider_and_bad_sha(self):
        module = self.load()
        for change in ({"repository": "attacker/repository"}, {"commit": "main"},
                       {"tag": "source-123"}, {"commit": "a" * 40 + "\n"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                module.validate_selection("daede", {**selection_fixture(), **change})

    def test_checkout_keeps_release_commit_when_main_has_advanced(self):
        module = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            upstream = root / "upstream"
            upstream.mkdir()
            git(upstream, "init", "--quiet")
            git(upstream, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--allow-empty", "-qm", "Release")
            released = git(upstream, "rev-parse", "HEAD").strip()
            git(upstream, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--allow-empty", "-qm", "Unreleased change")
            destination = root / "prepared"
            selection = selection_fixture(released)
            # Redirect only Git's network transport; checkout and SHA checks remain real.
            environment = {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{upstream.as_uri()}.insteadOf",
                "GIT_CONFIG_VALUE_0": f"https://github.com/{PROVIDER}.git",
            }
            with patch.dict(os.environ, environment):
                module.checkout("daede", destination, {"daede": selection})
            self.assertEqual(released, git(destination, "rev-parse", "HEAD").strip())
            record = (destination / "ci/RELEASE-SOURCE.txt").read_text()
            self.assertIn(f"PACKAGING_COMMIT={released}\n", record)
            self.assertIn(f"PACKAGING_TAG={TAG}\n", record)
            self.assertIn("PACKAGING_RELEASE_ID=42\n", record)

    def test_checkout_mismatch_does_not_write_success_record(self):
        module = self.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.CompletedProcess([], 0, stdout="c" * 40 + "\n")
            with patch.object(module.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(ValueError, "commit"):
                    module.checkout("daede", root, {"daede": selection_fixture()})
            self.assertFalse((root / "ci/RELEASE-SOURCE.txt").exists())


def git(directory, *arguments):
    return subprocess.run(["git", "-C", str(directory), *arguments], check=True,
                          text=True, capture_output=True, timeout=TIMEOUT).stdout


class ReleaseWorkflowTests(unittest.TestCase):
    def test_both_matrices_consume_one_shared_release_resolution(self):
        for name in ("CR1000A.yml", "CR1000A-TEST.yml"):
            workflow = yaml.safe_load((REPO / ".github/workflows" / name).read_text(encoding="utf-8"))
            jobs = workflow["jobs"]
            with self.subTest(name=name):
                self.assertIn("proxy-releases", jobs, "Release lookup must precede both variants")
                self.assertEqual("./.github/workflows/PROXY-RELEASES.yml",
                                 jobs["proxy-releases"]["uses"])
                self.assertEqual("proxy-releases", jobs["config"]["needs"])
                self.assertEqual("${{needs.proxy-releases.outputs.releases}}",
                                 jobs["config"]["with"]["WRT_PROXY_RELEASES"])

    def test_resolution_is_passed_to_package_scripts(self):
        workflow = yaml.safe_load((REPO / ".github/workflows/WRT-CORE.yml").read_text(encoding="utf-8"))
        self.assertEqual("${{inputs.WRT_PROXY_RELEASES}}", workflow["env"].get("WRT_PROXY_RELEASES"))
        self.assertTrue(workflow[True]["workflow_call"]["inputs"]["WRT_PROXY_RELEASES"]["required"])


if __name__ == "__main__":
    unittest.main()
