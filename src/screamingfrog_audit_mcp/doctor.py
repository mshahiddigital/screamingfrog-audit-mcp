"""Preflight diagnostics: `screamingfrog-audit-mcp --doctor`.

An MCP server talks over stdio, so when it fails to start the user sees
nothing useful — the client just reports a dead server with no reason. This
runs the same checks in a normal terminal and says exactly what is wrong,
then prints a ready-to-paste client config.

Every check is non-destructive and read-only.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .finder import ENV_BINARY, LICENCE_FILE, candidates, find_binary, is_licensed

PASS, FAIL, WARN = "PASS", "FAIL", "WARN"

ENV_AUDIT_DIR = "SF_MCP_AUDIT_DIR"
ENV_ALLOWED = "SF_ALLOWED_DOMAINS"


def _default_audit_root() -> Path:
    return Path(
        os.environ.get(ENV_AUDIT_DIR) or (Path.home() / ".screamingfrog-audit-mcp" / "audits")
    ).expanduser()


def _check_python() -> tuple[str, str, str]:
    v = sys.version_info
    ok = v >= (3, 10)
    return (
        PASS if ok else FAIL,
        f"Python {v.major}.{v.minor}.{v.micro} on {platform.system()}",
        "" if ok else "Python 3.10 or newer is required.",
    )


def _check_sdk() -> tuple[str, str, str]:
    try:
        import mcp  # noqa: F401
    except ImportError:
        return FAIL, "MCP SDK not installed", "pip install mcp"
    try:
        import importlib.metadata as md
        version = md.version("mcp")
    except Exception:
        version = "unknown"
    try:
        from mcp.server.mcpserver import MCPServer  # noqa: F401
        flavour = "MCPServer (mcp 2.x)"
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP  # noqa: F401
            flavour = "FastMCP (mcp 1.x)"
        except ImportError:
            return (FAIL, f"MCP SDK {version} exposes neither MCPServer nor FastMCP",
                    "Reinstall the SDK: pip install -U mcp")
    return PASS, f"MCP SDK {version}, using {flavour}", ""


def _check_binary() -> tuple[str, str, str]:
    binary = find_binary()
    if binary is None:
        looked = "\n".join(f"      {c}" for c in candidates())
        return (
            FAIL,
            "Screaming Frog SEO Spider not found",
            "Install it from https://www.screamingfrog.co.uk/seo-spider/ ,\n"
            f"    or set {ENV_BINARY} to the executable.\n"
            f"    Looked in:\n{looked}",
        )
    override = " (from " + ENV_BINARY + ")" if os.environ.get(ENV_BINARY) else ""
    return PASS, f"Screaming Frog found{override}: {binary}", ""


def _check_binary_runs() -> tuple[str, str, str]:
    binary = find_binary()
    if binary is None:
        return WARN, "Skipped: no binary to run", ""
    try:
        proc = subprocess.run(
            [str(binary), "--help", "export-tabs"],
            capture_output=True, text=True, timeout=180,
            encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return (WARN, "The binary did not answer --help within 180s",
                "It may still work; a first launch can be slow.")
    except OSError as e:
        return FAIL, f"Could not execute the binary: {e}", "Check file permissions."

    names = [ln.strip() for ln in proc.stdout.splitlines()
             if ln.strip() and not ln.startswith((" ", "\t", "The option"))]
    if not names:
        return (FAIL, "The binary ran but listed no export filters",
                "This build may be too old. Update the SEO Spider.")
    return PASS, f"Binary responds: {len(names)} export filters available", ""


def _check_flags() -> tuple[str, str, str]:
    """Screaming Frog aborts a whole crawl on an unrecognised option, and the
    option set differs between versions, so this is checked, never assumed."""
    from .crawler import OPTIONAL_FLAGS, missing_essentials, supported_flags

    flags = supported_flags()
    if not flags:
        return (WARN, "Could not read the binary's option list",
                "Optional flags will be omitted, which is safe.")
    gone = missing_essentials()
    if gone:
        return (FAIL, f"Missing essential options: {', '.join(gone)}",
                "This Screaming Frog build is too old or too unusual to drive.")
    unsupported = [f for f in OPTIONAL_FLAGS if f not in flags]
    if unsupported:
        return (PASS, f"{len(flags)} options detected; "
                      f"skipping unsupported {', '.join(unsupported)}",
                "Those are optional. They are omitted automatically rather than\n"
                "    passed and crashing the crawl.")
    return PASS, f"{len(flags)} command-line options detected, all needed ones present", ""


def _check_licence() -> tuple[str, str, str]:
    if is_licensed():
        return PASS, f"Licensed (found {LICENCE_FILE})", ""
    return (
        WARN,
        "No licence file: running on the free tier",
        "Fine, and fully supported. Headless crawling, every export and every\n"
        "    report work unlicensed. The limit is 500 URLs per invocation, so\n"
        "    use full=true on larger sites. Config files are unavailable.",
    )


def _check_audit_dir() -> tuple[str, str, str]:
    root = _default_audit_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".doctor-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        return (FAIL, f"Audit folder not writable: {root}",
                f"{e}\n    Set {ENV_AUDIT_DIR} to a folder you can write to.")
    return PASS, f"Audit folder writable: {root}", ""


def _check_allowlist() -> tuple[str, str, str]:
    raw = os.environ.get(ENV_ALLOWED, "").strip()
    if not raw:
        return (WARN, "No crawl allowlist: this server may crawl any host",
                f"Fine for personal use. For unattended or shared setups set\n"
                f"    {ENV_ALLOWED}=example.com,acme.co.uk so an agent cannot point\n"
                "    the crawler at internal addresses or third parties.")
    domains = [d.strip() for d in raw.split(",") if d.strip()]
    return PASS, f"Crawl allowlist active: {', '.join(domains)}", ""


def _is_ephemeral(path: str) -> bool:
    """True for a uv/pipx cache path that will not survive an upgrade.

    `uvx` runs the package from a content-addressed cache directory whose name
    changes on every version. Pasting it into a client config gives you a setup
    that works today and dies silently the next time the cache is cleaned.
    """
    # Normalise separators by hand rather than via Path: a Windows path
    # inspected on POSIX is treated as one long segment, so as_posix() leaves
    # the backslashes alone and every check silently misses.
    p = str(path).replace("\\", "/").lower()
    return "/.cache/uv/" in p or "/uv/archive-" in p or "/pipx/" in p


def _uvx_path() -> str:
    """Absolute path to uvx, because GUI clients do not inherit the shell PATH.

    Claude Desktop and friends launch with the bare system PATH, so a plain
    "uvx" is simply not found and the client reports a dead server with no
    reason. An absolute path removes the whole class of failure.
    """
    found = shutil.which("uvx")
    if found:
        return found
    guess = Path.home() / ".local" / "bin" / "uvx"
    return str(guess) if guess.exists() else "uvx"


def _client_config() -> str:
    """The exact snippet to paste, matching how this copy was installed."""
    argv0 = sys.argv[0]
    if _is_ephemeral(argv0) or _is_ephemeral(sys.executable):
        # Running from a throwaway cache: hand back the durable uvx form.
        command, args = _uvx_path(), ["screamingfrog-audit-mcp"]
    elif Path(argv0).name.startswith("screamingfrog-audit-mcp"):
        command, args = str(Path(argv0).resolve()), []
    else:
        command, args = sys.executable, ["-m", "screamingfrog_audit_mcp"]
    # json.dumps, never string formatting: a Windows path is full of
    # backslashes and hand-built JSON emits them raw, so the snippet the user
    # pastes is invalid JSON and the client refuses the whole config file.
    return json.dumps(
        {"mcpServers": {"screaming-frog": {"command": command, "args": args}}},
        indent=2,
    )


def run() -> int:
    checks = [
        ("Python", _check_python),
        ("MCP SDK", _check_sdk),
        ("SEO Spider", _check_binary),
        ("Spider runs", _check_binary_runs),
        ("CLI options", _check_flags),
        ("Licence", _check_licence),
        ("Audit folder", _check_audit_dir),
        ("Allowlist", _check_allowlist),
    ]

    print(f"screamingfrog-audit-mcp {__version__} — preflight check\n")
    failures = 0
    for label, fn in checks:
        status, message, hint = fn()
        if status == FAIL:
            failures += 1
        print(f"  [{status}] {label}: {message}")
        if hint:
            print(f"    {hint}")

    print()
    if failures:
        print(f"{failures} check(s) failed. Fix those before adding the server to")
        print("your MCP client, or it will fail to start with no visible error.")
        return 1

    print("All checks passed. Client config for this install:\n")
    print(_client_config())
    print("\nClaude Desktop (macOS): ~/Library/Application Support/Claude/claude_desktop_config.json")
    print("Claude Desktop (Windows): %APPDATA%\\Claude\\claude_desktop_config.json")
    print("Cursor: ~/.cursor/mcp.json")
    print("Claude Code: claude mcp add screaming-frog -- <command> <args>")
    return 0
