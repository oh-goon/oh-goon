"""Synthetic Pi package for CLI selection and bundle identity tests."""

import json
from pathlib import Path


def pi_release(package: Path) -> Path:
    bundle = package / "dist/bundle"
    (bundle / "chunks").mkdir(parents=True)
    (package / "package.json").write_text(
        json.dumps({"name": "@earendil-works/pi-coding-agent", "version": "1.4.0"})
    )
    (bundle / "cli-runtime.js").write_text('import "./chunks/runtime.js";')
    (bundle / "chunks/runtime.js").write_text("export const value = 1;")
    program = bundle / "cli.js"
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    return program
