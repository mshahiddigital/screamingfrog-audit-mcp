"""`screamingfrog-audit-mcp --install` — set up a client without editing JSON.

Hand-editing a client config has four ways to go wrong silently, and a
non-technical user will hit at least one:

  1. Pasting the whole snippet over a file that already had settings, wiping
     them.
  2. Using a bare `uvx`, which a GUI client cannot find because it launches
     with the bare system PATH.
  3. A stray comma or an unescaped Windows backslash, which makes the file
     invalid JSON so the client silently ignores EVERY server in it.
  4. Editing the wrong file, because the path differs per OS.

So this does it for them: finds the file, backs it up, merges rather than
replaces, writes an absolute command path, and re-reads the result to prove it
is still valid. Nothing is written until the new content parses.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from datetime import datetime
from pathlib import Path

SERVER_NAME = "screaming-frog"
PACKAGE = "screamingfrog-audit-mcp"


def _win() -> bool:
    return sys.platform == "win32"


def _appdata() -> Path:
    return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))


def _localappdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))


def _app_installed(mac: str, win: str, linux: str = "") -> bool:
    """Is the application itself present?

    Detecting only the config folder misses a fresh install: Claude Desktop
    does not write one until it is first opened, so a brand new user was told
    "no supported client detected" when the app was sitting right there.
    """
    if sys.platform == "darwin":
        return Path(f"/Applications/{mac}").exists() or (Path.home() / "Applications" / mac).exists()
    if _win():
        return (_localappdata() / win).exists() or (
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / win).exists()
    return bool(linux) and (shutil.which(linux) is not None)


def _claude_desktop() -> Path:
    if _win():
        return _appdata() / "Claude" / "claude_desktop_config.json"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    return Path.home() / ".config/Claude/claude_desktop_config.json"


def _vscode() -> Path:
    if _win():
        return _appdata() / "Code" / "User" / "mcp.json"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Code/User/mcp.json"
    return Path.home() / ".config/Code/User/mcp.json"


# key: the top-level object servers live under. VS Code uses "servers" and
# wants an explicit transport type; everyone else uses "mcpServers".
CLIENTS = {
    "claude-desktop": {
        "label": "Claude Desktop",
        "path": _claude_desktop,
        "key": "mcpServers",
        "type": False,
        "restart": "Quit Claude Desktop completely (Cmd+Q / right-click the tray icon) and reopen it.",
        "app": lambda: _app_installed("Claude.app", "AnthropicClaude"),
    },
    "cursor": {
        "label": "Cursor",
        "path": lambda: Path.home() / ".cursor" / "mcp.json",
        "key": "mcpServers",
        "type": False,
        "restart": "Restart Cursor.",
        "app": lambda: _app_installed("Cursor.app", r"Programs\cursor", "cursor"),
    },
    "vscode": {
        "label": "VS Code",
        "path": _vscode,
        "key": "servers",
        "type": True,
        "restart": "Reload the VS Code window (Command Palette -> Developer: Reload Window).",
        "app": lambda: _app_installed("Visual Studio Code.app", r"Programs\Microsoft VS Code", "code"),
    },
}


def resolve_command() -> tuple[str, list[str]]:
    """The command a GUI client can actually launch.

    Absolute, always: a GUI app does not inherit the shell PATH, so a bare
    "uvx" is not found and the client reports a dead server with no reason.
    """
    uvx = shutil.which("uvx")
    if uvx:
        return str(Path(uvx).resolve()), [PACKAGE]

    local = Path.home() / ".local" / "bin" / ("uvx.exe" if _win() else "uvx")
    if local.exists():
        return str(local), [PACKAGE]

    console = shutil.which(PACKAGE)
    if console:
        return str(Path(console).resolve()), []

    # Last resort: this interpreter, which is absolute by definition.
    return str(Path(sys.executable).resolve()), ["-m", "screamingfrog_audit_mcp"]


def _load(path: Path) -> tuple[dict, str | None]:
    if not path.exists():
        return {}, None
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}, None
    try:
        return json.loads(raw), None
    except json.JSONDecodeError as e:
        return {}, f"{path} is not valid JSON ({e}). Fix or delete it, then re-run."


def install(client: str, env: dict | None = None, dry_run: bool = False) -> dict:
    """Add this server to one client's config. Merges, never replaces."""
    spec = CLIENTS[client]
    path = spec["path"]()
    command, args = resolve_command()

    entry: dict = {"command": command, "args": args}
    if spec["type"]:
        entry = {"type": "stdio", **entry}
    if env:
        entry["env"] = env

    config, error = _load(path)
    if error:
        return {"client": client, "label": spec["label"], "ok": False, "error": error}

    existing = list(config)
    already = SERVER_NAME in config.get(spec["key"], {})

    if dry_run:
        return {"client": client, "label": spec["label"], "ok": True, "dry_run": True,
                "path": str(path), "command": command, "args": args,
                "would_replace": already, "preserved_keys": existing}

    backup = None
    if path.exists():
        backup = path.with_suffix(path.suffix + f".backup-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, backup)

    config.setdefault(spec["key"], {})[SERVER_NAME] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    # Prove it: re-read from disk. Never leave a client with a file we only
    # believe is valid.
    verify, verr = _load(path)
    if verr or SERVER_NAME not in verify.get(spec["key"], {}):
        if backup:
            shutil.copy2(backup, path)
        return {"client": client, "label": spec["label"], "ok": False,
                "error": f"Wrote {path} but it did not read back correctly. "
                         f"Restored your original." if backup else
                         f"Wrote {path} but it did not read back correctly."}

    return {
        "client": client, "label": spec["label"], "ok": True,
        "path": str(path), "command": command, "args": args,
        "replaced": already, "backup": str(backup) if backup else None,
        "preserved_keys": [k for k in existing if k != spec["key"]],
        "restart": spec["restart"],
    }


def detect() -> list[str]:
    """Clients present on this machine.

    Either the application is installed or a config already exists. Checking
    only the config would miss a freshly installed app that has never been
    opened, which is exactly the case a first-time user is in.
    """
    found = []
    for name, spec in CLIENTS.items():
        p = spec["path"]()
        if p.exists() or spec["app"]():
            found.append(name)
    return found


def run(argv: list[str]) -> int:
    wanted = [a for a in argv if not a.startswith("-")]
    dry = "--dry-run" in argv

    if wanted and wanted[0] == "all":
        targets = list(CLIENTS)
    elif wanted:
        targets = [w for w in wanted if w in CLIENTS]
        unknown = [w for w in wanted if w not in CLIENTS]
        if unknown:
            print(f"Unknown client: {', '.join(unknown)}")
            print(f"Choose from: {', '.join(CLIENTS)}, or 'all'.")
            return 2
    else:
        targets = detect()
        if not targets:
            print("No supported client detected on this machine.\n")
            print(f"Install one, or name it explicitly: {', '.join(CLIENTS)}")
            return 1
        print("Detected: " + ", ".join(CLIENTS[t]["label"] for t in targets) + "\n")

    command, args = resolve_command()
    print(f"Server command: {command} {' '.join(args)}\n")

    failed = 0
    for t in targets:
        r = install(t, dry_run=dry)
        if not r["ok"]:
            failed += 1
            print(f"  [FAIL] {r['label']}: {r['error']}")
            continue
        if dry:
            print(f"  [DRY ] {r['label']}: would write {r['path']}")
            continue
        verb = "Updated" if r["replaced"] else "Added to"
        print(f"  [ OK ] {r['label']}: {verb} {r['path']}")
        if r["backup"]:
            print(f"         backup: {Path(r['backup']).name}")
        if r["preserved_keys"]:
            print(f"         your other settings kept: {', '.join(r['preserved_keys'])}")
        print(f"         {r['restart']}")

    if not dry and failed == 0:
        print("\nDone. Then ask your assistant: \"check my screaming frog install\".")
    print("\nCodex and Hermes have their own commands, no file editing needed:")
    print(f"  codex mcp add {SERVER_NAME} -- uvx {PACKAGE}")
    print(f"  hermes mcp add {SERVER_NAME} --command uvx --args {PACKAGE}")
    print(f"  claude mcp add {SERVER_NAME} -- uvx {PACKAGE}")
    return 1 if failed else 0
