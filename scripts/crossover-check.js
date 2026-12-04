// Fetches CodeWeavers CrossOver Mac ratings for a list of game slugs.
//
// Run in the DevTools console on https://www.codeweavers.com/ after the
// Cloudflare check has passed. Requests are same-origin and use your browser
// session, so plain scripts outside the browser are blocked.
//
// Usage:
//   1. Paste this file into the console and press Enter.
//   2. Run: await crossoverCheck(["god-of-war", "minecraft"])
//      or:  await crossoverCheck(slugsFromSnapshot)
//   3. Copy the returned JSON into a file, e.g. data/crossover-ratings.json.
//
// Each result is one of:
//   { slug, found: true,  rating: "Runs Great", title: "...", url: "..." }
//   { slug, found: false, rating: null, title: "...", url: "..." }   no page under this slug
//   { slug, error: "..." }                                             network or parse failure
//
// Stars are not assigned here. Map the rating text to stars in ratings.go so
// the backend stays the single place that defines the scale.

async function crossoverCheck(slugs, { concurrency = 4, delayMs = 150 } = {}) {
  const results = {};
  const queue = [...new Set(slugs)];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  const checkOne = async (slug) => {
    const url = `/compatibility/crossover/${slug}`;
    const res = await fetch(url, { credentials: "include" });
    if (res.status !== 200) {
      return { slug, error: `HTTP ${res.status}`, url: location.origin + url };
    }
    const html = await res.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const title = (doc.title || "").replace(/\s*\|\s*CodeWeavers$/, "").trim();

    // CodeWeavers serves a missing game as HTTP 200 with a "404 Not Found" title.
    if (/^404 Not Found/i.test(doc.title || "")) {
      return { slug, found: false, rating: null, title, url: location.origin + url };
    }

    const match = doc.body.innerText.match(/Mac Rating\s*\n\s*(.+)/);
    return {
      slug,
      found: true,
      rating: match ? match[1].trim() : null,
      title,
      url: location.origin + url,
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
  return JSON.stringify({ checkedAt: new Date().toISOString(), summary, results: ordered }, null, 2);
}
