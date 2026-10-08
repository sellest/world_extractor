"""Start the World Index web dashboard: python main.py."""
from pathlib import Path
import os
import runpy


def main() -> None:
    # Prompts and other relative project paths should work from any launch folder.
    os.chdir(Path(__file__).resolve().parent)
    # NiceGUI re-executes the entry script for each browser connection. Running
    # the dashboard as that script avoids a cached import rendering an empty UI.
    runpy.run_module("extraction_pipeline.control.app", run_name="__main__", alter_sys=True)


if __name__ in {"__main__", "__mp_main__"}:
    main()
