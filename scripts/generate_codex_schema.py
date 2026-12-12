from __future__ import annotations

import subprocess
from pathlib import Path


def main() -> int:
    out = Path("schemas/codex")
    out.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["codex", "app-server", "generate-json-schema", "--out", str(out)],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
