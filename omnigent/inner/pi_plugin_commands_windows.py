"""Windows Pi plugin commands: one generated extension instead of prompt files.

Pi names a prompt template after its file, and ``plugin:command`` is not a legal Windows
file name. On Windows each Claude plugin command is recorded as a small JSON file, and a
generated Pi extension registers every one under its exact ``plugin:command`` name.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from omnigent.inner.windows_private_path import protect_private_path
from omnigent.spec.parser import _FRONTMATTER_RE
from omnigent.spec.skill_sources import _quote_description_with_colon

_logger = logging.getLogger(__name__)

# Under the generated plugin dir, not ``extensions/``, which Pi auto-discovers and may
# hold the user's own linked extensions.
EXTENSION_DIR = "command-extension"
EXTENSION_FILE = "claude-plugin-commands.js"
_RECORD_SUFFIX = ".json"
_DESCRIPTION_CHARS = 60

# Pi's own template argument handling (parseCommandArgs and substituteArgs), so the
# command body expands like the prompt file upstream writes.
_EXTENSION_SOURCE = """\
const COMMANDS = __COMMANDS__;

function parseArgs(text) {
  const args = [];
  let current = "";
  let quote = null;
  for (const char of text) {
    if (quote) {
      if (char === quote) quote = null;
      else current += char;
    } else if (char === '"' || char === "'") {
      quote = char;
    } else if (/\\s/.test(char)) {
      if (current) {
        args.push(current);
        current = "";
      }
    } else {
      current += char;
    }
  }
  if (current) args.push(current);
  return args;
}

function substitute(content, args) {
  const all = args.join(" ");
  const pattern =
    /\\$\\{(\\d+|ARGUMENTS|@):-([^}]*)\\}|\\$\\{@:(\\d+)(?::(\\d+))?\\}|\\$(ARGUMENTS|@|\\d+)/g;
  return content.replace(pattern, (_m, target, fallback, from, length, simple) => {
    if (target) {
      const whole = target === "@" || target === "ARGUMENTS";
      const value = whole ? all : args[parseInt(target, 10) - 1];
      return value ? value : fallback;
    }
    if (from) {
      const start = Math.max(parseInt(from, 10) - 1, 0);
      const end = length ? start + parseInt(length, 10) : undefined;
      return args.slice(start, end).join(" ");
    }
    if (simple === "ARGUMENTS" || simple === "@") return all;
    return args[parseInt(simple, 10) - 1] ?? "";
  });
}

export default function (pi) {
  for (const command of COMMANDS) {
    pi.registerCommand(command.name, {
      description: command.description,
      handler: async (args, ctx) => {
        const text = substitute(command.body, parseArgs(args));
        await pi.sendUserMessage(text, ctx.isIdle() ? undefined : { deliverAs: "followUp" });
      },
    });
  }
}
"""


def _split_template(text: str) -> tuple[dict[str, Any], str]:
    """Frontmatter mapping and body of a command file, as Pi reads a prompt template.

    CRLF checkouts are normalized so their frontmatter is still recognized.
    """
    text = text.replace("\r\n", "\n")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    try:
        frontmatter = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        try:
            frontmatter = yaml.safe_load(_quote_description_with_colon(match.group(1)))
        except yaml.YAMLError:
            frontmatter = None
    return (frontmatter if isinstance(frontmatter, dict) else {}), match.group(2)


def command_description(frontmatter: dict[str, Any], body: str) -> str:
    """Pi's template description: frontmatter, else the body's first line cut to 60 chars.

    An ``argument-hint`` leads the description, since extension commands have no hint field.
    """
    description = frontmatter.get("description")
    text = description.strip() if isinstance(description, str) else ""
    if not text:
        first = next((line for line in body.split("\n") if line.strip()), "")
        text = first[:_DESCRIPTION_CHARS] + ("..." if len(first) > _DESCRIPTION_CHARS else "")
    hint = frontmatter.get("argument-hint")
    return f"{hint.strip()} {text}".strip() if isinstance(hint, str) and hint.strip() else text


def write_command(
    name: str,
    root: Path,
    suffix: str,
    text: str,
    prompts_dir: Path,
    *,
    plugin_root_variable: str,
) -> bool:
    """Record one command ``<plugin>:<suffix>`` as JSON; returns ``False`` if skipped.

    Mirrors the upstream prompt writer: the first plugin to claim a command name wins.
    """
    command = f"{name}:{suffix}"
    target = prompts_dir / (hashlib.sha256(command.encode()).hexdigest() + _RECORD_SUFFIX)
    frontmatter, body = _split_template(text.replace(plugin_root_variable, str(root)))
    record = {"name": command, "description": command_description(frontmatter, body), "body": body}
    try:
        if target.exists():
            _logger.info("Skipping Claude command %s: name already provided", command)
            return False
        prompts_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(record), encoding="utf-8")
    except (OSError, RuntimeError, ValueError) as exc:
        _logger.warning("Skipping Claude command %s: %s", command, exc)
        return False
    return True


def build_extension(records_dir: Path) -> str | None:
    """Pi extension source registering every recorded command, or ``None`` without any."""
    commands: list[dict[str, str]] = []
    for path in sorted(records_dir.glob(f"*{_RECORD_SUFFIX}")):
        try:
            commands.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            _logger.warning("Skipping unreadable Claude command record %s", path)
    if not commands:
        return None
    # Commands are data, never code: JSON is a valid JavaScript expression.
    return _EXTENSION_SOURCE.replace("__COMMANDS__", json.dumps(commands, indent=2))


def wrap_add_claude_plugin_resources(
    module: Any, original: Callable[..., dict[str, object]]
) -> Callable[..., dict[str, object]]:
    """Swap the generated prompts directory for the command extension on Windows."""

    def add_claude_plugin_resources(
        settings: dict[str, object], managed_dir: Path
    ) -> dict[str, object]:
        # The original clears this generated dir first, so stale commands never survive.
        generated = managed_dir / module.PI_CLAUDE_PLUGIN_RESOURCES_DIR
        updated = original(settings, managed_dir)
        extension_dir = generated / EXTENSION_DIR
        records = generated / "prompts"
        source = build_extension(records) if records.is_dir() else None
        if source is None:
            return updated
        # The prompts entry only existed to point at the records, which Pi must not load.
        updated = dict(updated)
        if "prompts" in settings:
            updated["prompts"] = settings["prompts"]
        else:
            updated.pop("prompts", None)
        try:
            extension_dir.mkdir(parents=True, exist_ok=True)
            protect_private_path(extension_dir, directory=True)
            target = extension_dir / EXTENSION_FILE
            target.write_text(source, encoding="utf-8")
            protect_private_path(target, directory=False)
        except OSError as exc:
            _logger.warning("Not exposing Claude plugin commands to Pi: %s", exc)
            return updated
        added = module._append_unclaimed(settings.get("extensions"), [str(target)])
        if added is not None:
            updated["extensions"] = added
        return updated

    add_claude_plugin_resources.__doc__ = original.__doc__
    return add_claude_plugin_resources


def wrap_write_command(module: Any, original: Callable[..., bool]) -> Callable[..., bool]:
    """Record commands as JSON on Windows, where the prompt file name is illegal."""
    del original

    def _write_command(name: str, root: Path, suffix: str, text: str, prompts_dir: Path) -> bool:
        variable = module._PLUGIN_ROOT_VARIABLE
        return write_command(name, root, suffix, text, prompts_dir, plugin_root_variable=variable)

    return _write_command


def proxy_os(real_os: Any) -> Any:
    """Return an ``os`` stand-in whose ``name`` lets upstream record plugin commands.

    Upstream skips commands on Windows because their prompt file names are illegal;
    the wrapped ``_write_command`` records them as JSON for the extension instead.
    """
    from omnigent.native.windows_mux_shim import _ModuleProxy

    return _ModuleProxy(real_os, {"name": "posix"})
