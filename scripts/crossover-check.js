// Fetches CodeWeavers CrossOver Mac ratings for verified sitemap slugs.
//
// Run in the DevTools console on https://www.codeweavers.com/ after the
// Cloudflare check has passed. Requests are same-origin and use your browser
// session, so plain scripts outside the browser are blocked.
//
// Usage:
//   1. Run `uv run scripts/refresh-snapshot.py` to refresh charts and write only
//      the unrated real CodeWeavers slugs to data/crossover-slugs.json.
//   2. Paste this file into the CodeWeavers DevTools console and press Enter.
//   3. Run: copy(await crossoverCheck(<paste data/crossover-slugs.json>))
//   4. Save clipboard JSON to data/crossover-ratings.json and run:
//      go run . -apply-ratings data/crossover-ratings.json
//
// Stars are not assigned here. Map the rating text to stars in ratings.go so
// the backend stays the single place that defines the scale.

async function crossoverCheck(entries, { concurrency = 3, delayMs = 250 } = {}) {
  const slugs = [
    ...new Set(
      (entries || [])
        .map((item) => (typeof item === "string" ? item : item?.slug || ""))
        .map((s) => s.trim())
        .filter(Boolean)
    ),
  ];

  const results = {};
  const queue = [...slugs];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();

  const checkOne = async (slug) => {
    const path = `/compatibility/crossover/${encodeURIComponent(slug)}`;
    const fullUrl = location.origin + path;
    const res = await fetch(path, { credentials: "include" });
    if (res.status !== 200) {
      return { slug, error: `HTTP ${res.status}`, url: fullUrl };
    }
    const html = await res.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const pageTitle = clean(doc.title);

    // CodeWeavers serves a missing game as HTTP 200 with a "404 Not Found" title.
    if (/^404 Not Found/i.test(pageTitle)) {
      return { slug, found: false, rating: null, title: "", url: fullUrl };
    }

    const h1 = clean(doc.querySelector("h1")?.textContent);
    const title = h1 || pageTitle.replace(/\s*\|\s*CodeWeavers$/, "").trim();

    const macBlock = doc.querySelector("#appRating .os_Mac");
    let rating = clean(macBlock?.querySelector(".txt_yellow")?.textContent) || null;
    const activeStars = macBlock
      ? macBlock.querySelectorAll("ul.star-rating-table li.active").length
      : 0;
    const lastTestedRaw = clean(macBlock?.querySelector(".text-muted")?.textContent);
    const lastTested = lastTestedRaw.replace(/^Last Tested:\s*/i, "").trim();

    if (!rating) {
      const bodyText = doc.body?.textContent || "";
      const match = bodyText.match(/Mac Rating\s+([A-Za-z ,]+)/);
      if (match) rating = clean(match[1]);
    }

    return {
      slug,
      found: true,
      rating,
      stars: activeStars,
      lastTested,
      title,
      url: fullUrl,
    };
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

  const ordered = slugs.map((s) => results[s]).filter(Boolean);
  const summary = {
    total: ordered.length,
    found: ordered.filter((r) => r.found && r.rating).length,
    noRating: ordered.filter((r) => r.found && !r.rating).length,
    notFound: ordered.filter((r) => r.found === false).length,
    errors: ordered.filter((r) => r.error).length,
    ratings: ordered.reduce((acc, r) => {
      if (r.rating) acc[r.rating] = (acc[r.rating] || 0) + 1;
      return acc;
    }, {}),
  };
  console.log("crossoverCheck summary", summary);
  return JSON.stringify(
    { checkedAt: new Date().toISOString(), summary, results: ordered },
    null,
    2
  );
}
