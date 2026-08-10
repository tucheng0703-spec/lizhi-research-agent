from __future__ import annotations

import argparse
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import Error, sync_playwright


def now() -> str:
    return datetime.now(UTC).isoformat()


def write_state(path: Path, payload: dict[str, object]) -> None:
    payload["updated_at"] = now()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def safe_name(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:160] or "download.pdf").rstrip(" .")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--candidate-id", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--profile-dir", required=True)
    parser.add_argument("--download-dir", required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--stop-file", required=True)
    args = parser.parse_args()

    profile_dir = Path(args.profile_dir).resolve()
    download_dir = Path(args.download_dir).resolve()
    state_file = Path(args.state_file).resolve()
    stop_file = Path(args.stop_file).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    download_dir.mkdir(parents=True, exist_ok=True)
    state: dict[str, object] = {
        "id": args.session_id,
        "candidate_id": args.candidate_id,
        "status": "starting",
        "landing_url": args.url,
        "current_url": args.url,
        "downloads": [],
        "error": "",
        "started_at": now(),
    }
    write_state(state_file, state)

    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(profile_dir),
                channel="chrome",
                headless=False,
                accept_downloads=True,
                downloads_path=str(download_dir),
                no_viewport=True,
                args=["--start-maximized"],
            )

            def handle_download(download) -> None:
                filename = safe_name(download.suggested_filename)
                if not filename.lower().endswith(".pdf"):
                    filename += ".pdf"
                target = download_dir / f"{int(time.time())}-{filename}"
                try:
                    download.save_as(target)
                    artifact = {
                        "file_name": target.name,
                        "local_path": str(target),
                        "source_url": download.url,
                        "size_bytes": target.stat().st_size,
                        "detected_at": now(),
                    }
                    downloads = list(state.get("downloads", []))
                    downloads.append(artifact)
                    state["downloads"] = downloads
                    state["status"] = "download_detected"
                    write_state(state_file, state)
                except Exception as exc:
                    state["error"] = f"下载保存失败：{type(exc).__name__}: {exc}"
                    write_state(state_file, state)

            context.on("page", lambda page: page.on("download", handle_download))
            page = context.pages[0] if context.pages else context.new_page()
            page.on("download", handle_download)
            page.goto(args.url, wait_until="domcontentloaded", timeout=60000)
            state["status"] = "awaiting_user"
            state["current_url"] = page.url
            write_state(state_file, state)

            while not stop_file.exists():
                if not context.pages:
                    break
                active = context.pages[-1]
                state["current_url"] = active.url
                write_state(state_file, state)
                active.wait_for_timeout(800)
            context.close()
        state["status"] = "closed"
        write_state(state_file, state)
        return 0
    except Error as exc:
        state["status"] = "failed"
        state["error"] = f"PlaywrightError: {exc}"
        write_state(state_file, state)
        return 1
    except Exception as exc:
        state["status"] = "failed"
        state["error"] = f"{type(exc).__name__}: {exc}"
        write_state(state_file, state)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
