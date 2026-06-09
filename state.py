"""
Shared runtime state for the job agent.
Imported by main.py (API) and pipeline.py (worker) to coordinate stop/status signals.
"""
from __future__ import annotations

stop_requested: bool = False
pipeline_running: bool = False
pipeline_mode: str = ""  # "dry_run" | "live" | ""
