"""Tiny weekly scheduler for the refresh job (the "refresh-scheduler" compose service).

Runs `python -m refresh.pipeline` once a week at [refresh] schedule / timezone from
config/mappings.toml (default "sun 03:00" America/Toronto). Env REFRESH_SCHEDULE ("sun 03:00")
and REFRESH_TZ override the file. No cron daemon needed: it sleeps until the next slot,
runs the pipeline in a child process, and writes DATA_DIR/refresh/scheduler.json
({schedule, timezone, next_run, last_exit}) so you can see what it will do next.

    python -m refresh.scheduler            # forever
    python -m refresh.scheduler --print    # show the next run time and exit
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app.config import data_dir, data_path, load_config  # noqa: E402

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def settings() -> tuple[int, int, int, ZoneInfo, str]:
    """(weekday 0=Mon, hour, minute, tz, text). Raises ValueError on a bad setting."""
    load_config.cache_clear()
    cfg = load_config().get("refresh", {})
    text = (os.environ.get("REFRESH_SCHEDULE") or cfg.get("schedule") or "sun 03:00").strip().lower()
    tzname = os.environ.get("REFRESH_TZ") or cfg.get("timezone") or "America/Toronto"
    parts = text.split()
    if len(parts) != 2 or parts[0][:3] not in DAYS or ":" not in parts[1]:
        raise ValueError(f"bad refresh schedule {text!r}; expected e.g. 'sun 03:00'")
    hh, mm = (int(x) for x in parts[1].split(":", 1))
    if not (0 <= hh < 24 and 0 <= mm < 60):
        raise ValueError(f"bad time in refresh schedule {text!r}")
    return DAYS.index(parts[0][:3]), hh, mm, ZoneInfo(tzname), f"{parts[0][:3]} {hh:02d}:{mm:02d} {tzname}"


def next_run(now: dt.datetime, weekday: int, hh: int, mm: int, tz: ZoneInfo) -> dt.datetime:
    """Next local wall-clock slot strictly after `now` (DST-safe: built from the local date)."""
    local = now.astimezone(tz)
    for add in range(0, 8):
        d = local.date() + dt.timedelta(days=add)
        if d.weekday() != weekday:
            continue
        cand = dt.datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)
        if cand > local:
            return cand
    raise AssertionError("unreachable")


def _state(**kw) -> None:
    p = data_dir() / "refresh" / "scheduler.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    old = json.loads(p.read_text()) if p.exists() else {}
    old.update(kw)
    p.write_text(json.dumps(old, indent=1))


def run_pipeline() -> int:
    print(f"[scheduler] {dt.datetime.now().isoformat(timespec='seconds')} starting refresh", flush=True)
    rc = subprocess.call([sys.executable, "-m", "refresh.pipeline"], cwd=REPO)
    print(f"[scheduler] refresh exited with {rc}", flush=True)
    _state(last_run=dt.datetime.now().isoformat(timespec="seconds"), last_exit=rc)
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print", action="store_true", help="print the next run and exit")
    a = ap.parse_args(argv)
    wd, hh, mm, tz, text = settings()
    if a.print:
        print(f"schedule: {text}; next run: {next_run(dt.datetime.now(dt.timezone.utc), wd, hh, mm, tz).isoformat()}")
        return 0
    snap = data_path("holdings_snapshot")
    if load_config().get("refresh", {}).get("run_on_start_if_empty", True) and not (snap and snap.exists()):
        print("[scheduler] no holdings snapshot yet -> running the first build now", flush=True)
        run_pipeline()
    while True:
        try:
            wd, hh, mm, tz, text = settings()   # re-read each cycle so edits apply without a restart
        except ValueError as e:
            print(f"[scheduler] {e}; keeping the previous setting", flush=True)
        nxt = next_run(dt.datetime.now(dt.timezone.utc), wd, hh, mm, tz)
        _state(schedule=text, next_run=nxt.isoformat())
        print(f"[scheduler] schedule {text}; next refresh {nxt.isoformat()}", flush=True)
        while True:
            left = (nxt - dt.datetime.now(dt.timezone.utc)).total_seconds()
            if left <= 0:
                break
            time.sleep(min(left, 300))
        run_pipeline()


if __name__ == "__main__":
    sys.exit(main())
