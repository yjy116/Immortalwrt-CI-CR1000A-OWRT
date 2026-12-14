"""Replace only Vantage's hardware bridge collector, before package compilation."""

from pathlib import Path
import re
import sys


RTNL = "import * as rtnl from 'rtnl';"
IMPORT = "import { read_bridge_fdb } from 'vantage_bridge';"
DUMP = ("let fdb = rtnl.request(rtnl.const.RTM_GETNEIGH, rtnl.const.NLM_F_DUMP, "
        "{ family: rtnl.const.AF_BRIDGE });")
FDB_ENTRY_BYTES = 16  # struct __fdb_entry consumed by vantage_bridge.uc
READ = """\tlet fdb = read_bridge_fdb(NET, FDB_LIMIT, FDB_ENTRY);

\tif (fdb == null)
\t\treturn null;

"""
# Only match indented bodies of top-level functions, never another declaration.
BODY = r"(?:[ \t].*\n|\n)*"
COMMENTS = r"(?://.*\n)*"
WIRED = rf"^(?P<header>function wired\([^()\n]*\) \{{\n){BODY}^\}}$"


def replace_once(source, pattern, replacement):
    result, count = re.subn(pattern, replacement, source, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"expected one match for {pattern!r}, got {count}")
    return result


def code_only(source):
    return re.sub(r"//[^\n]*", "", source)


def check_input(code):
    if code.count("AF_BRIDGE") != 1 or "read_bridge_fdb" in code:
        raise ValueError("expected exactly one unmodified hardware bridge query")
    for name in ("FDB_LIMIT", "FDB_ENTRY", "MAX_HOSTS", "MAX_PER_PORT"):
        values = re.findall(rf"^const[ \t]+{name}[ \t]*=[ \t]*(\d+);", code, re.MULTILINE)
        if len(values) != 1 or not int(values[0]):
            raise ValueError(f"expected a single positive {name} declaration")
        if name == "FDB_ENTRY" and int(values[0]) != FDB_ENTRY_BYTES:
            raise ValueError("unsupported brforward record size")


def without_cache(source):
    for name in ("FDB_DUMP_S", "FDB_PARSE"):
        source = replace_once(source, rf"^const[ \t]+{name}[ \t]*=[ \t]*\d+;[ \t]*(?://.*)?\n", "")
    for name in ("fdb_last", "fdb_le"):
        source = replace_once(source, rf"^{COMMENTS}let {name} = null;\n\n?", "")
    return replace_once(source, rf"^{COMMENTS}function bridge_table\(\) \{{\n{BODY}^\}}\n\n?", "")


def software_wired(match):
    # The old cache policy varies by release. Keep the actual upstream host
    # filtering and projection, from the dump through the end of push(out).
    before, dump, after = match.group().partition("\t" + DUMP + "\n")
    if not dump or "let tb = bridge_table();" not in before:
        raise ValueError("wired(): unexpected bridge cache or AF_BRIDGE query")
    if code_only(match.group()).count("rtnl.request(") != 1:
        raise ValueError("wired(): unexpected additional netlink request")
    # Newer versions clear the cache on a failed dump. Keep the upstream
    # reply.unavailable and reply.truncated handling, not the cache state.
    after = re.sub(r"^\t\tfdb_last = null;\n", "", after, flags=re.MULTILINE)
    after = replace_once(after, r"^\n?(?:\t\t//.*\n)*\t\tlet a = .*fdb_le .*tb\.ages.*;\n"
                         r"\n\t\tif \(a && .*\) \{\n(?:\t\t\t.*\n|\n)*\t\t\}\n", "")
    after = replace_once(after, r"^\tfdb_last = .*;\n\n?", "")
    code = code_only(after)
    if re.search(r"\btb\b", code):
        raise ValueError("wired(): remaining reference to the old cache")
    for token in ("length(out) >= MAX_HOSTS", ">= MAX_PER_PORT", "push(out, {",
                  "port: n.dev", "bridge: n.master", "return out;"):
        if token not in code:
            raise ValueError(f"wired(): missing host handling: {token}")
    note = "// CR1000A: use brforward, not the cached hardware dump described above.\n"
    return note + match["header"] + READ + after


def transform(source):
    check_input(code_only(source))
    source = replace_once(source, "^" + re.escape(RTNL) + "$", RTNL + "\n" + IMPORT)
    source = without_cache(source)
    source = replace_once(source, WIRED, software_wired)
    obsolete = re.search(r"\b(AF_BRIDGE|bridge_table|fdb_last|fdb_le|FDB_DUMP_S|FDB_PARSE)\b",
                         code_only(source))
    if obsolete:
        raise ValueError(f"unexpected remaining bridge dependency: {obsolete.group()}")
    return source


if __name__ == "__main__":
    try:
        plugin = Path(sys.argv[1])
        result = transform(plugin.read_text(encoding="utf-8"))
        plugin.write_text(result, encoding="utf-8", newline="\n")
    except (OSError, ValueError) as error:
        raise SystemExit(f"Vantage: {error}") from None
