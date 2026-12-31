#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "playwright==1.66.1",
# ]
# ///
"""Fetch CodeWeavers CrossOver Mac ratings via local Chrome without manual DevTools steps.

Launches installed Google Chrome off-screen without Chrome's automation flag so
CodeWeavers' automatic browser check clears on its own, then runs same-origin
fetches inside that browser context and writes JSON consumable by:
    go run . -apply-ratings data/crossover-ratings.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
CODEWEAVERS_BASE = "https://www.codeweavers.com"

FETCH_SCRIPT = """async ({ slugs, concurrency, delayMs }) => {
  const results = {};
  const queue = [...slugs];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const clean = (s) => (s || "").replace(/\\s+/g, " ").trim();

  const checkOne = async (slug) => {
    const path = `/compatibility/crossover/${encodeURIComponent(slug)}`;
    const fullUrl = location.origin + path;
    let res = await fetch(path, { credentials: "include" });
    if (res.status !== 200) {
      await sleep(1000);
      res = await fetch(path, { credentials: "include" });
    }
    if (res.status !== 200) {
      return { slug, error: `HTTP ${res.status}`, url: fullUrl };
    }
    const html = await res.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const pageTitle = clean(doc.title);

    if (/^404 Not Found/i.test(pageTitle)) {
      return { slug, found: false, rating: null, title: "", url: fullUrl };
    }

    const h1 = clean(doc.querySelector("h1")?.textContent);
    const title = h1 || pageTitle.replace(/\\s*\\|\\s*CodeWeavers$/, "").trim();
    const macBlock = doc.querySelector("#appRating .os_Mac");
    let rating = clean(macBlock?.querySelector(".txt_yellow")?.textContent) || null;
    const stars = macBlock
      ? macBlock.querySelectorAll("ul.star-rating-table li.active").length
      : 0;
    const lastTested = clean(macBlock?.querySelector(".text-muted")?.textContent)
      .replace(/^Last Tested:\\s*/i, "")
      .trim();

    if (!rating) {
      const bodyText = doc.body?.textContent || "";
      const match = bodyText.match(/Mac Rating\\s+([A-Za-z ,]+)/);
      if (match) rating = clean(match[1]);
    }

    return { slug, found: true, rating, stars, lastTested, title, url: fullUrl };
  };

  const worker = async () => {
    while (queue.length) {
      const slug = queue.shift();
      try {
        results[slug] = await checkOne(slug);
      } catch (err) {
        results[slug] = { slug, error: String(err) };
      }
      await sleep(delayMs);
    }
  };

  await Promise.all(Array.from({ length: concurrency }, worker));
  return slugs.map((s) => results[s]).filter(Boolean);
}"""


def chrome_executable() -> str:
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    ):
        if Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("Google Chrome not found.")


def cw_slug_from_url(raw_url: str) -> str:
    parsed = urlsplit(raw_url or "")
    if parsed.hostname not in {"www.codeweavers.com", "codeweavers.com"}:
        return ""
    prefix = "/compatibility/crossover/"
    if not parsed.path.startswith(prefix):
        return ""
    slug = parsed.path[len(prefix) :].strip("/")
    return "" if "/" in slug else slug


def slugs_from_snapshot(snapshot_path: Path) -> list[str]:
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    seen: set[str] = set()
    ordered: list[str] = []
    for game in snap.get("Top", []) + snap.get("Trending", []):
        slug = cw_slug_from_url((game.get("Compat") or {}).get("URL") or "")
        if slug and slug.lower() not in seen:
            seen.add(slug.lower())
            ordered.append(slug)
    return sorted(ordered, key=str.lower)


def build_payload(results: list[dict[str, Any]], checked_at: str) -> dict[str, Any]:
    ratings_count: dict[str, int] = {}
    for row in results:
        rating = row.get("rating")
        if rating:
            ratings_count[rating] = ratings_count.get(rating, 0) + 1
    return {
        "checkedAt": checked_at,
        "summary": {
            "total": len(results),
            "found": sum(1 for r in results if r.get("found") and r.get("rating")),
            "noRating": sum(1 for r in results if r.get("found") and not r.get("rating")),
            "notFound": sum(1 for r in results if r.get("found") is False),
            "errors": sum(1 for r in results if r.get("error")),
            "ratings": ratings_count,
        },
        "results": results,
    }


def fetch_ratings(slugs: list[str], concurrency: int, delay_ms: int) -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    seed_slug = slugs[0]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            executable_path=chrome_executable(),
            args=[
                "--disable-blink-features=AutomationControlled",
                "--window-size=800,600",
                "--window-position=-2400,-2400",
            ],
            ignore_default_args=["--enable-automation"],
            timeout=20_000,
        )
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto(
                f"{CODEWEAVERS_BASE}/compatibility/crossover/{seed_slug}",
                wait_until="domcontentloaded",
                timeout=30_000,
            )
            page.wait_for_selector("#appRating", timeout=20_000)
            results = page.evaluate(
                FETCH_SCRIPT,
                {"slugs": slugs, "concurrency": concurrency, "delayMs": delay_ms},
            )
            return results
        finally:
            browser.close()


def _self_test() -> None:
    assert cw_slug_from_url("https://www.codeweavers.com/compatibility/crossover/Watch_Dogs_2") == "Watch_Dogs_2"
    assert cw_slug_from_url("https://www.codeweavers.com/compatibility?name=GTA") == ""
    payload = build_payload(
        [
            {"slug": "beamng", "found": True, "rating": "Runs Great", "title": "BeamNG"},
            {"slug": "missing", "found": False, "rating": None, "title": ""},
            {"slug": "err", "error": "HTTP 500"},
        ],
        "2026-12-31T00:00:00Z",
    )
    assert payload["summary"] == {
        "total": 3,
        "found": 1,
        "noRating": 0,
        "notFound": 1,
        "errors": 1,
        "ratings": {"Runs Great": 1},
    }
    print("fetch-crossover self-test passed")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch CodeWeavers CrossOver Mac ratings into JSON.")
    parser.add_argument("--snapshot", type=Path, default=REPO_ROOT / "data/weekly-snapshot.json")
    parser.add_argument("--slugs-file", type=Path, help="Optional JSON array of slugs instead of reading --snapshot")
    parser.add_argument("--slugs", nargs="*", help="Explicit slugs to fetch (overrides --snapshot/--slugs-file)")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "data/crossover-ratings.json")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--delay-ms", type=int, default=250)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        _self_test()
        return 0

    if args.slugs:
        slugs = list(dict.fromkeys(args.slugs))
    elif args.slugs_file:
        slugs = [s for s in json.loads(args.slugs_file.read_text(encoding="utf-8")) if isinstance(s, str) and s.strip()]
    else:
        slugs = slugs_from_snapshot(args.snapshot)

    if not slugs:
        print("fetch-crossover: no slugs to check.", file=sys.stderr)
        return 0

    try:
        results = fetch_ratings(slugs, max(1, args.concurrency), max(0, args.delay_ms))
    except Exception as exc:
        print(f"fetch-crossover: failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1

    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    payload = build_payload(results, checked_at)
    summary = payload["summary"]

    # Refuse to overwrite good ratings if Cloudflare blocked the whole batch.
    if summary["found"] == 0 and summary["errors"] > 0:
        print(f"fetch-crossover: aborted because all {summary['errors']} checks errored.", file=sys.stderr)
        return 1

    args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"fetch-crossover: wrote {args.out} "
        f"(total={summary['total']} found={summary['found']} notFound={summary['notFound']} errors={summary['errors']}).",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
