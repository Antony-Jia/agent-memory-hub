from __future__ import annotations

import argparse
from pathlib import Path

from adapters.antigravity.hook_installer import install_hooks


def main() -> int:
    parser = argparse.ArgumentParser(description="Merge AMH read-only hooks into Antigravity hooks.json")
    parser.add_argument("--config", default=str(Path.home() / ".gemini" / "config" / "hooks.json"))
    parser.add_argument("--command", default="amh-hook", help="absolute command path recommended for production")
    args = parser.parse_args()
    path = install_hooks(args.config, args.command)
    print(f"installed hooks: {path}")
    print("existing config was backed up next to the original file when present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
