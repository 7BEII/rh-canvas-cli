from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.project_store import ProjectStore
from server.prompt_completer import complete_missing_prompts_in_snapshot
from server.settings_store import SettingsStore


def process_one(project_id: str, projects: ProjectStore, config: dict, data_root: Path) -> tuple[str, str, int, int, str]:
    rec = projects.get(project_id)
    name = str(rec.get("name") or project_id)
    snapshot = rec.get("snapshot")
    if not isinstance(snapshot, dict):
        return project_id, name, 0, 0, "no snapshot"
    res = complete_missing_prompts_in_snapshot(
        snapshot=snapshot,
        project_name=name,
        config=config,
        data_root=data_root,
    )
    if res["updated_count"] > 0:
        projects.update(project_id, snapshot=snapshot)
    err_msg = "; ".join(f"{e['name']}: {e['error']}" for e in res["errors"]) if res["errors"] else ""
    return project_id, name, res["updated_count"], res["error_count"], err_msg


def main() -> None:
    parser = argparse.ArgumentParser(description="Batch AI-complete missing prompts across canvases.")
    parser.add_argument("--workers", type=int, default=6, help="Concurrent worker count")
    parser.add_argument("--stage", type=str, default="", help="Filter stage: online | test")
    args = parser.parse_args()

    data_root = ROOT / "data"
    projects = ProjectStore(data_root / "projects")
    config = SettingsStore(data_root / "settings.json", data_root / "outputs").load()

    targets: list[tuple[int, str, str]] = []
    for meta in projects.list():
        if args.stage and meta.get("stage") != args.stage:
            continue
        rec = projects.get(meta["id"])
        cards = ((rec.get("snapshot") or {}).get("canvas") or {}).get("cards") or []
        missing = [c for c in cards if isinstance(c, dict) and c.get("type") in ("image", "video") and not str(c.get("prompt") or "").strip()]
        if missing:
            # Smaller canvases first so regular templates finish fastest
            priority = 0 if "新中式-30" in str(meta.get("name") or "") else len(missing)
            targets.append((priority, meta["id"], str(meta.get("name") or meta["id"])))

    targets.sort(key=lambda x: x[0])
    print(f"Found {len(targets)} canvases with missing prompts. Starting with {args.workers} workers...", flush=True)
    if not targets:
        return

    t0 = time.time()
    total_updated = 0
    total_errors = 0
    done_count = 0

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(process_one, pid, projects, config, data_root): (pid, name) for _, pid, name in targets}
        for fut in as_completed(futs):
            pid, name = futs[fut]
            done_count += 1
            try:
                _, cname, upd, err_c, err_msg = fut.result()
                total_updated += upd
                total_errors += err_c
                status = f"+{upd} prompts" + (f" (ERR {err_c}: {err_msg[:120]})" if err_c else "")
                print(f"[{done_count}/{len(targets)}] {cname}: {status}", flush=True)
            except Exception as exc:
                total_errors += 1
                print(f"[{done_count}/{len(targets)}] {name}: EXCEPTION {exc}", flush=True)

    print(
        f"Batch complete in {time.time() - t0:.1f}s: {len(targets)} canvases, {total_updated} prompts filled, {total_errors} errors.",
        flush=True,
    )


if __name__ == "__main__":
    main()
