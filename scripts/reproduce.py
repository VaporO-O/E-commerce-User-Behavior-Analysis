"""Run the project from its raw sample (or reuse the published SQL snapshot)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    print(">", sys.executable, *args, flush=True)
    subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-snapshot", action="store_true", help="Verify the shipped SQL outputs and skip MySQL")
    args = parser.parse_args()
    sample = ROOT / "data/sample/user_behavior_sample.csv"
    if not sample.is_file():
        run("scripts/download_sample.py")
    if not args.from_snapshot:
        run("scripts/rebuild_analysis.py", "--sample", sample)
    run("scripts/validate_snapshot.py")
    run("scripts/analyze_churn.py")
    run("scripts/refresh_powerbi.py")
    # Retain the before/after comparison if the SQL rollback snapshot exists.
    manifest = json.loads((ROOT / "reports/sql_outputs/manifest.json").read_text(encoding="utf-8"))
    baseline = ROOT / "reports/snapshot_history" / manifest["run_id"]
    run("scripts/sync_analysis.py", *(["--baseline-dir", baseline] if baseline.is_dir() else []))
    import nbformat
    from nbclient import NotebookClient
    from jupyter_client.kernelspec import KernelSpecManager
    from tempfile import TemporaryDirectory

    # Execute notebooks with the same interpreter and dependencies as this CLI.
    with TemporaryDirectory() as temporary:
        kernel = Path(temporary) / "project"
        kernel.mkdir()
        (kernel / "kernel.json").write_text(json.dumps({"argv": [sys.executable, "-m", "ipykernel_launcher",
            "-f", "{connection_file}"], "display_name": "Project Python", "language": "python"}), encoding="utf-8")
        from jupyter_client import AsyncKernelManager
        for name in ("notebooks/module1_behavior.ipynb", "ab_test/module3_ab_simulation.ipynb"):
            path = ROOT / name
            notebook = nbformat.read(path, as_version=4)
            manager = AsyncKernelManager(kernel_name="project", kernel_spec_manager=KernelSpecManager(kernel_dirs=[temporary]))
            client = NotebookClient(notebook, km=manager, timeout=240, resources={"metadata": {"path": str(ROOT)}})
            client.execute(cleanup_kc=True)
            nbformat.write(notebook, path)
            print("Executed", name, flush=True)
    run("-m", "unittest", "discover", "-s", "tests")
    run("scripts/evaluate_agent.py")
    run("scripts/evaluate_agent.py", "--suite", "sql")


if __name__ == "__main__":
    main()
