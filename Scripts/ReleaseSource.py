#!/usr/bin/env python3
"""Resolve the DAED release and Honk main once, then check out exact commits."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote
from urllib.request import Request, urlopen


PROVIDERS = {"daede": "kenzok8/openwrt-daede", "honk": "kenzok8/openwrt-honk"}
HONK_BRANCH = "main"
API_ROOT = "https://api.github.com/"
API_TIMEOUT_SECONDS = 30
RELEASE_PAGE_SIZE = 100
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
RELEASE_PATTERN = re.compile(r"v[0-9][A-Za-z0-9._+-]*")


def fetch_json(path):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "CR1000A-CI"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(API_ROOT + path, headers=headers)
    with urlopen(request, timeout=API_TIMEOUT_SECONDS) as response:
        return json.load(response)


def validate_release_fields(repository, value):
    tag = value["tag"]
    if not isinstance(tag, str) or not RELEASE_PATTERN.fullmatch(tag):
        raise ValueError("Expected a formal v* release tag, not a source/candidate tag")
    if type(value["release_id"]) is not int or value["release_id"] <= 0:
        raise ValueError("Invalid release ID")
    published = value["published_at"]
    if not isinstance(published, str) or not published.endswith("Z"):
        raise ValueError("Missing release publication timestamp")
    datetime.fromisoformat(published.replace("Z", "+00:00"))
    if value["url"] != f"https://github.com/{repository}/releases/tag/{tag}":
        raise ValueError("Release URL does not match its provider and tag")


def resolve_commit(repository, target, fetch):
    seen = set()
    while True:
        sha = target["sha"]
        if not isinstance(sha, str) or not COMMIT_PATTERN.fullmatch(sha):
            raise ValueError("Invalid release commit SHA")
        if target["type"] == "commit":
            return sha
        if target["type"] != "tag" or sha in seen:
            raise ValueError("Release tag does not resolve to a commit")
        seen.add(sha)
        target = fetch(f"repos/{repository}/git/tags/{sha}")["object"]


def formal_releases(repository, fetch):
    page = 1
    excluded = 0
    while True:
        releases = fetch(f"repos/{repository}/releases?per_page={RELEASE_PAGE_SIZE}&page={page}")
        if not isinstance(releases, list):
            raise ValueError(f"Invalid release list for {repository}")
        for release in releases:
            tag = release["tag_name"]
            eligible = (release["draft"] is False and release["prerelease"] is False
                        and isinstance(tag, str) and RELEASE_PATTERN.fullmatch(tag))
            if not eligible:
                excluded += 1
                continue
            selected = {
                "repository": repository, "tag": tag,
                "release_id": release["id"], "published_at": release["published_at"],
                "url": release["html_url"],
            }
            validate_release_fields(repository, selected)
            yield selected
        if len(releases) < RELEASE_PAGE_SIZE:
            break
        page += 1
    print(f"{repository}: excluded {excluded} releases outside the formal v* channel",
          file=sys.stderr)


def publication_order(selected):
    published = datetime.fromisoformat(selected["published_at"].replace("Z", "+00:00"))
    return published, selected["release_id"]


def resolve_release(repository, fetch):
    # GitHub's global latest marker can point at an independent experimental lane.
    selected = max(formal_releases(repository, fetch), key=publication_order, default=None)
    if selected is None:
        raise ValueError(f"No published formal v* release found for {repository}")
    tag = selected["tag"]
    ref = fetch(f"repos/{repository}/git/ref/tags/{quote(tag, safe='')}")
    if ref["ref"] != f"refs/tags/{tag}":
        raise ValueError("Git tag response does not match the release")
    commit = resolve_commit(repository, ref["object"], fetch)
    print(f"{repository}: selected {tag} published {selected['published_at']} ({commit})",
          file=sys.stderr)
    return {**selected, "commit": commit}


def resolve_honk(fetch):
    repository = PROVIDERS["honk"]
    ref = fetch(f"repos/{repository}/git/ref/heads/{HONK_BRANCH}")
    if not isinstance(ref, dict) or ref.get("ref") != f"refs/heads/{HONK_BRANCH}":
        raise ValueError("Honk Git ref does not match the packaging branch")
    target = ref.get("object")
    if not isinstance(target, dict) or target.get("type") != "commit":
        raise ValueError("Honk packaging branch must point directly to a commit")
    selected = {"repository": repository, "branch": HONK_BRANCH, "commit": target.get("sha")}
    validate_selection("honk", selected)
    print(f"{repository}: selected branch {HONK_BRANCH} ({selected['commit']})", file=sys.stderr)
    return selected


def resolve_sources(fetch):
    return {"daede": resolve_release(PROVIDERS["daede"], fetch), "honk": resolve_honk(fetch)}


def validate_selection(package, selected):
    if not isinstance(selected, dict) or selected.get("repository") != PROVIDERS[package]:
        raise ValueError("Unexpected package provider")
    commit = selected.get("commit")
    if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
        raise ValueError("Expected an exact packaging commit SHA")
    if package == "honk":
        if set(selected) != {"repository", "branch", "commit"} or selected["branch"] != HONK_BRANCH:
            raise ValueError("Expected a Honk main snapshot without release metadata")
    else:
        validate_release_fields(PROVIDERS[package], selected)


def source_record(package, selected):
    url = f"https://github.com/{selected['repository']}"
    commit = selected["commit"]
    record = {"PACKAGING_REPO": f"{url}.git", "PACKAGING_COMMIT": commit}
    if package == "honk":
        return {**record, "PACKAGING_BRANCH": selected["branch"],
                "PACKAGING_COMMIT_URL": f"{url}/commit/{commit}"}
    return {**record, "PACKAGING_TAG": selected["tag"], "PACKAGING_RELEASE_ID": selected["release_id"],
            "PACKAGING_RELEASE_URL": selected["url"], "PACKAGING_PUBLISHED_AT": selected["published_at"]}


def checkout(package, destination, selections):
    selected = selections[package]
    validate_selection(package, selected)
    destination = Path(destination)
    record = source_record(package, selected)
    repository = record["PACKAGING_REPO"]
    commit = selected["commit"]
    subprocess.run(["git", "init", str(destination)], check=True)
    command = ["git", "-C", str(destination)]
    subprocess.run([*command, "fetch", "--depth=1", repository, commit], check=True)
    subprocess.run([*command, "-c", "core.autocrlf=false", "checkout", "--detach", "FETCH_HEAD"],
                   check=True)
    actual = subprocess.run([*command, "rev-parse", "HEAD"], check=True,
                            text=True, capture_output=True).stdout.strip()
    if actual != commit:
        raise ValueError("Checked-out commit differs from the selected packaging commit")
    path = destination / "ci/RELEASE-SOURCE.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{key}={value}\n" for key, value in record.items()), encoding="utf-8")
    ref = selected["branch"] if package == "honk" else selected["tag"]
    print(f"Selected {package}: {ref} ({actual})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("resolve")
    source = actions.add_parser("checkout")
    source.add_argument("package", choices=PROVIDERS)
    source.add_argument("destination", type=Path)
    arguments = parser.parse_args()
    if arguments.action == "resolve":
        print(json.dumps(resolve_sources(fetch_json), separators=(",", ":")))
    else:
        selections = json.loads(os.environ["WRT_PROXY_RELEASES"])
        checkout(arguments.package, arguments.destination, selections)


if __name__ == "__main__":
    main()
