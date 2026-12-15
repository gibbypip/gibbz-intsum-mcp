#!/usr/bin/env python3
"""Build the Claude Desktop extension (.mcpb) for gibbz-intsum-mcp.

  mcpb_build.py [--version X.Y.Z] [--out DIR] [--local]

The extension uses the MCPB "uv" server type: it carries no Python code of its own beyond a
three-line entry point, and the host installs gibbz-intsum-mcp==<version> from PyPI into its own
environment. So build only versions that are already published (the default is the version in
mcp/pyproject.toml).

The manifest is generated here, not kept by hand: its version, the pinned package and the tool list
(asked of the published package over stdio) can't drift from what ships. Needs uv and npx; the
mcpb CLI comes from npm (@anthropic-ai/mcpb) and validates and packs the bundle.
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, tomllib

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The site repo keeps the package under mcp/; the standalone package repo has it at the root.
PKG = os.path.join(REPO, "mcp") if os.path.isdir(os.path.join(REPO, "mcp", "mcpb")) else REPO
SRC = os.path.join(PKG, "mcpb")
MCPB = "@anthropic-ai/mcpb@2"
LONG = (
    "gib.bz INTSUM is a daily open-source cyber intelligence summary. This extension reads its public "
    "JSON API and nothing else: the latest issue and any earlier one, the hunts with their Sigma, SPL and "
    "KQL, the judgment scorecard, per-topic and per-country trackers, and the country briefs for the 14 "
    "states the geopolitics desk follows.\n\n"
    "`affected_by` and `patch_queue` match your product list on your machine; the names are never sent "
    "to gib.bz. Content is CC BY 4.0 and TLP:CLEAR: credit \"gib.bz INTSUM\" and link the issue when you "
    "pass it on."
)


def package_version():
    with open(os.path.join(PKG, "pyproject.toml"), "rb") as f:
        return tomllib.load(f)["project"]["version"]


def published_tools(version, local=False):
    # local: ask the checked-out source instead of PyPI (CI on every push, before a version exists)
    src = ["--with-editable", PKG] if local else ["--with", f"gibbz-intsum-mcp=={version}"]
    out = subprocess.run(["uv", "run", "--isolated", "--no-project", *src,
                          "python", os.path.join(REPO, "tools", "mcpb_tools.py")],
                         check=True, capture_output=True, text=True, encoding="utf-8").stdout
    tools = json.loads(out.strip().splitlines()[-1])
    # Desktop shows these in a list: the first sentence is the summary, the server has the rest.
    return [{"name": t["name"], "description": re.split(r"(?<=\.)\s", t["description"].strip(), maxsplit=1)[0]}
            for t in tools]


def manifest(version, tools):
    return {
        "manifest_version": "0.4",
        "name": "gibbz-intsum",
        "display_name": "gib.bz INTSUM",
        "version": version,
        "description": "Daily open-source cyber intelligence from gib.bz INTSUM: issues, hunts, scorecard and country briefs.",
        "long_description": LONG,
        "author": {"name": "gibbypip", "url": "https://gib.bz"},
        "repository": {"type": "git", "url": "https://github.com/gibbypip/gibbz-intsum-mcp"},
        "homepage": "https://gib.bz/intsum",
        "documentation": "https://github.com/gibbypip/gibbz-intsum-mcp#readme",
        "support": "https://github.com/gibbypip/gibbz-intsum-mcp/security/policy",
        "icon": "icon.png",
        "server": {
            "type": "uv",
            "entry_point": "src/server.py",
            "mcp_config": {"command": "uv", "args": ["run", "--directory", "${__dirname}", "src/server.py"]},
        },
        "tools": tools,
        "tools_generated": False,
        "keywords": ["threat-intelligence", "cti", "cve", "sigma", "intsum"],
        "license": "MIT",
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": ">=3.10"}},
    }


def npx(*args):
    exe = shutil.which("npx") or shutil.which("npx.cmd")
    if not exe:
        sys.exit("npx not found: install Node.js")
    subprocess.run([exe, "-y", MCPB, *args], check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default=None)
    ap.add_argument("--out", default=os.path.join(PKG, "dist"))
    ap.add_argument("--local", action="store_true",
                    help="list tools from the checked-out source, not PyPI: proves the bundle builds and "
                         "validates before a release (the pin in the bundle still names --version)")
    a = ap.parse_args()
    version = a.version or package_version()
    tools = published_tools(version, a.local)
    with tempfile.TemporaryDirectory(prefix="mcpb-") as tmp:
        stage = os.path.join(tmp, "gibbz-intsum")
        shutil.copytree(SRC, stage)
        py = os.path.join(stage, "pyproject.toml")
        with open(py, encoding="utf-8") as f:
            text = f.read().replace('version = "0.0.0"', f'version = "{version}"') \
                           .replace("gibbz-intsum-mcp==0.0.0", f"gibbz-intsum-mcp=={version}")
        with open(py, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        with open(os.path.join(stage, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(manifest(version, tools), f, indent=2, ensure_ascii=False)
            f.write("\n")
        npx("validate", os.path.join(stage, "manifest.json"))
        os.makedirs(a.out, exist_ok=True)
        dest = os.path.join(a.out, f"gibbz-intsum-{version}.mcpb")
        npx("pack", stage, dest)
    print(f"{dest} ({len(tools)} tools, gibbz-intsum-mcp=={version})")


if __name__ == "__main__":
    main()
