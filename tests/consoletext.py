"""The console text of a stage without the one local path that belongs there: the result.json that the run wrote."""
from pathlib import Path


def without_result_path(console: str, out, stage: str) -> str:
    """`console` without the ` -> <out>/<stage>/result.json` at the end of a summary line. The same path in any other
    place stays, so a test that looks for local paths still finds it there."""
    return console.replace(f"  -> {Path(out) / stage.replace('-', '_') / 'result.json'}\n", "\n")
