package main

import (
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	codeWeaversBase    = "https://www.codeweavers.com"
	compatMatchVersion = 5
)

type crossoverRatingsFile struct {
	CheckedAt         string                  `json:"checkedAt"`
	Results           []crossoverRatingResult `json:"results"`
	Top               []crossoverRatingResult `json:"top"`
	TrendingAndPodium []crossoverRatingResult `json:"trendingAndPodium"`
}

type crossoverRatingResult struct {
	Slug       string `json:"slug"`
	Found      *bool  `json:"found"`
	Status     int    `json:"status"`
	Rating     string `json:"rating"`
	Stars      int    `json:"stars"`
	Title      string `json:"title"`
	URL        string `json:"url"`
	LastTested string `json:"lastTested"`
	Error      string `json:"error"`
}

func ratingLegend() []Compat {
	var out []Compat
	for stars := 5; stars >= 0; stars-- {
		status, label := compatStatus(stars)
		out = append(out, Compat{Status: status, Label: label, Stars: stars})
	}
	return append(out, Compat{Status: "none", Label: "No report"})
}

// crossoverStars maps the rating text CodeWeavers shows under "Mac Rating"
// to the star scale used by compatStatus. Unknown text returns ok=false so
// the caller can leave the game unchecked instead of guessing.
func crossoverStars(rating string) (stars int, ok bool) {
	switch strings.TrimSpace(rating) {
	case "Runs Great":
		return 5, true
	case "Runs Well":
		return 4, true
	case "Limited Functionality":
		return 3, true
	case "Installs, Will Not Run":
		return 2, true
	case "Will Not Install":
		return 1, true
	}
	return 0, false
}

func compatStatus(stars int) (string, string) {
	switch stars {
	case 5:
		return "great", "Runs great"
	case 4:
		return "good", "Runs well"
	case 3:
		return "playable", "Some issues"
	case 2:
		return "issues", "Major issues"
	case 1:
		return "broken", "Broken"
	default:
		return "untested", "Untested"
	}
}

func compatSearchURL(title string) string {
	return codeWeaversBase + "/compatibility?name=" + url.QueryEscape(strings.TrimSpace(title))
}

func noCompatForTitle(title string) Compat {
	return Compat{
		Status:       "none",
		Label:        "No report",
		URL:          compatSearchURL(title),
		Tooltip:      "No matching CrossOver report. Open CodeWeavers search.",
		MatchVersion: compatMatchVersion,
	}
}

// cleanMatchTitle strips CodeWeavers page-title wrappers such as
// "Will <Game> run on Mac or Linux? | CodeWeavers" so tooltips stay readable.
func cleanMatchTitle(title string) string {
	s := strings.TrimSpace(title)
	if idx := strings.LastIndex(s, "| CodeWeavers"); idx >= 0 {
		s = strings.TrimSpace(s[:idx])
	}
	if strings.HasPrefix(s, "Will ") && strings.HasSuffix(s, " run on Mac or Linux?") {
		s = strings.TrimSpace(strings.TrimSuffix(strings.TrimPrefix(s, "Will "), " run on Mac or Linux?"))
	}
	if strings.HasSuffix(s, " on Mac with CrossOver") {
		s = strings.TrimSpace(strings.TrimSuffix(s, " on Mac with CrossOver"))
	}
	return s
}

func compatSlugFromURL(raw string) string {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil {
		return ""
	}
	host := strings.ToLower(u.Hostname())
	if host != "www.codeweavers.com" && host != "codeweavers.com" {
		return ""
	}
	const prefix = "/compatibility/crossover/"
	if !strings.HasPrefix(u.Path, prefix) {
		return ""
	}
	slug := strings.Trim(strings.TrimPrefix(u.Path, prefix), "/")
	if slug == "" || strings.Contains(slug, "/") {
		return ""
	}
	return slug
}

func buildCompatTooltip(stars int, matchName, lastTested string) string {
	var parts []string
	if stars > 0 {
		parts = append(parts, fmt.Sprintf("CrossOver Mac: %d/5 stars", stars))
	} else {
		parts = append(parts, "CrossOver Mac: no rating yet")
	}
	if tested := strings.TrimSpace(lastTested); tested != "" {
		parts = append(parts, "tested on "+tested)
	}
	if name := cleanMatchTitle(matchName); name != "" {
		parts = append(parts, fmt.Sprintf("matched “%s”", name))
	}
	return strings.Join(parts, " · ")
}

func compatFromResult(res crossoverRatingResult, checkedAt time.Time, gameTitle string) (Compat, bool) {
	if strings.TrimSpace(res.Error) != "" {
		return Compat{}, false
	}
	if res.Found != nil && !*res.Found {
		c := noCompatForTitle(gameTitle)
		c.Checked = true
		c.CheckedAt = checkedAt
		return c, true
	}
	if strings.HasPrefix(strings.ToLower(strings.TrimSpace(res.Title)), "404 not found") {
		c := noCompatForTitle(gameTitle)
		c.Checked = true
		c.CheckedAt = checkedAt
		return c, true
	}

	pageURL := strings.TrimSpace(res.URL)
	if pageURL == "" && res.Slug != "" {
		pageURL = codeWeaversBase + "/compatibility/crossover/" + res.Slug
	}
	matchName := cleanMatchTitle(res.Title)
	ratingText := strings.TrimSpace(res.Rating)

	var stars int
	if ratingText != "" {
		mapped, ok := crossoverStars(ratingText)
		if !ok {
			return Compat{}, false
		}
		stars = mapped
	} else if res.Stars >= 1 && res.Stars <= 5 {
		stars = res.Stars
	}

	status, label := compatStatus(stars)
	return Compat{
		Status:       status,
		Label:        label,
		Stars:        stars,
		MatchName:    matchName,
		URL:          pageURL,
		Tooltip:      buildCompatTooltip(stars, matchName, res.LastTested),
		LastTested:   strings.TrimSpace(res.LastTested),
		Checked:      true,
		CheckedAt:    checkedAt,
		MatchVersion: compatMatchVersion,
	}, true
}

func normalizeCompat(gameTitle string, c Compat) Compat {
	if c.Status == "" || c.Status == "none" {
		out := noCompatForTitle(gameTitle)
		out.Checked = c.Checked
		out.CheckedAt = c.CheckedAt
		return out
	}
	c.MatchName = cleanMatchTitle(c.MatchName)
	if c.Stars >= 0 && c.Stars <= 5 {
		c.Tooltip = buildCompatTooltip(c.Stars, c.MatchName, c.LastTested)
	}
	return c
}

func applyRatingsToSnapshot(snapshot *Snapshot, file crossoverRatingsFile) int {
	checkedAt := time.Now().UTC()
	if file.CheckedAt != "" {
		if parsed, err := time.Parse(time.RFC3339Nano, file.CheckedAt); err == nil {
			checkedAt = parsed
		}
	}

	bySlug := make(map[string]crossoverRatingResult)
	for _, list := range [][]crossoverRatingResult{file.Top, file.TrendingAndPodium, file.Results} {
		for _, item := range list {
			slug := strings.TrimSpace(item.Slug)
			if slug == "" {
				slug = compatSlugFromURL(item.URL)
			}
			if slug != "" {
				bySlug[strings.ToLower(slug)] = item
			}
		}
	}

	updated := 0
	applyList := func(games []Game) {
		for i := range games {
			slug := strings.ToLower(compatSlugFromURL(games[i].Compat.URL))
			if slug != "" {
				if res, ok := bySlug[slug]; ok {
					if mapped, valid := compatFromResult(res, checkedAt, games[i].Title); valid {
						games[i].Compat = mapped
						updated++
						continue
					}
				}
			}
			games[i].Compat = normalizeCompat(games[i].Title, games[i].Compat)
		}
	}
	applyList(snapshot.Top)
	applyList(snapshot.Trending)
	return updated
}

func applyRatingsFile(snapshotPath, ratingsPath string) (int, error) {
	snapshot, err := readSnapshot(snapshotPath)
	if err != nil {
		return 0, err
	}
	raw, err := os.ReadFile(ratingsPath)
	if err != nil {
		return 0, err
	}
	var file crossoverRatingsFile
	if err := json.Unmarshal(raw, &file); err != nil {
		return 0, err
	}
	updated := applyRatingsToSnapshot(&snapshot, file)
	out, err := json.MarshalIndent(snapshot, "", "  ")
	if err != nil {
		return 0, err
	}
	out = append(out, '\n')
	tmp := snapshotPath + ".tmp"
	if err := os.WriteFile(tmp, out, 0o644); err != nil {
		return 0, err
	}
	if err := os.Rename(tmp, filepath.Clean(snapshotPath)); err != nil {
		_ = os.Remove(tmp)
		return 0, err
	}
	return updated, nil
}
