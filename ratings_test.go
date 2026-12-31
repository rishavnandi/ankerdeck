package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestCrossoverStars(t *testing.T) {
	tests := map[string]int{
		"Runs Great":             5,
		"Runs Well":              4,
		"Limited Functionality":  3,
		"Installs, Will Not Run": 2,
		"Will Not Install":       1,
	}
	for rating, want := range tests {
		got, ok := crossoverStars(rating)
		if !ok || got != want {
			t.Errorf("crossoverStars(%q) = %d, %v; want %d, true", rating, got, ok, want)
		}
	}
	if _, ok := crossoverStars("Some new label"); ok {
		t.Error("unknown rating text must not map to stars")
	}
}

func TestCompatStatus(t *testing.T) {
	tests := []struct {
		stars  int
		status string
		label  string
	}{
		{5, "great", "Runs great"},
		{4, "good", "Runs well"},
		{3, "playable", "Some issues"},
		{2, "issues", "Major issues"},
		{1, "broken", "Broken"},
		{0, "untested", "Untested"},
	}
	for _, tt := range tests {
		status, label := compatStatus(tt.stars)
		if status != tt.status || label != tt.label {
			t.Errorf("compatStatus(%d) = %q, %q; want %q, %q", tt.stars, status, label, tt.status, tt.label)
		}
	}
}

func TestCleanMatchTitle(t *testing.T) {
	cases := map[string]string{
		"Will Grand Theft Auto V run on Mac or Linux? | CodeWeavers": "Grand Theft Auto V",
		"Red Dead Redemption 2 on Mac with CrossOver":                "Red Dead Redemption 2",
		"BeamNG": "BeamNG",
	}
	for in, want := range cases {
		if got := cleanMatchTitle(in); got != want {
			t.Errorf("cleanMatchTitle(%q) = %q; want %q", in, got, want)
		}
	}
}

func TestApplyRatingsFileMapsScaleAndFixesBrokenLinks(t *testing.T) {
	dir := t.TempDir()
	snapshotPath := filepath.Join(dir, "snapshot.json")
	ratingsPath := filepath.Join(dir, "ratings.json")

	snap := Snapshot{
		Top: []Game{
			{
				Rank:  1,
				Title: "BeamNG.drive",
				Compat: Compat{
					Status: "none",
					Label:  "No report",
					URL:    "https://www.codeweavers.com/compatibility/crossover/beamng",
				},
			},
			{
				Rank:  2,
				Title: "Unknown Game",
				Compat: Compat{
					Status: "none",
					Label:  "No report",
					URL:    "https://www.codeweavers.com/compatibility/crossover/unknown-game",
				},
			},
		},
		Trending: []Game{
			{
				Rank:  1,
				Title: "Grand Theft Auto V",
				Compat: Compat{
					Status:    "great",
					Label:     "Runs great",
					Stars:     5,
					MatchName: "Will Grand Theft Auto V run on Mac or Linux?",
					URL:       "https://www.codeweavers.com/compatibility/crossover/grand-theft-auto-v",
				},
			},
		},
		UpdatedAt: time.Now().UTC(),
	}
	rawSnap, err := json.Marshal(snap)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(snapshotPath, rawSnap, 0o600); err != nil {
		t.Fatal(err)
	}

	ratingsJSON := `{
		"checkedAt": "2026-12-31T18:00:00Z",
		"results": [
			{"slug": "beamng", "found": true, "rating": "Runs Great", "title": "Will BeamNG run on Mac or Linux?", "url": "https://www.codeweavers.com/compatibility/crossover/beamng", "lastTested": "26.3.0 (21)"}
		]
	}`
	if err := os.WriteFile(ratingsPath, []byte(ratingsJSON), 0o600); err != nil {
		t.Fatal(err)
	}

	updated, err := applyRatingsFile(snapshotPath, ratingsPath)
	if err != nil {
		t.Fatal(err)
	}
	if updated != 1 {
		t.Fatalf("updated = %d; want 1", updated)
	}

	got, err := readSnapshot(snapshotPath)
	if err != nil {
		t.Fatal(err)
	}
	beam := got.Top[0].Compat
	if beam.Status != "great" || beam.Stars != 5 || beam.MatchName != "BeamNG" || beam.LastTested != "26.3.0 (21)" {
		t.Fatalf("unexpected BeamNG compat: %+v", beam)
	}
	if !strings.Contains(beam.Tooltip, "tested on 26.3.0 (21)") || strings.Contains(beam.Tooltip, "Will BeamNG") {
		t.Fatalf("unexpected BeamNG tooltip: %q", beam.Tooltip)
	}
	unknown := got.Top[1].Compat
	if unknown.Status != "none" || !strings.HasPrefix(unknown.URL, "https://www.codeweavers.com/compatibility?name=") {
		t.Fatalf("unmatched game must link to CodeWeavers search, got %+v", unknown)
	}
	if got.Trending[0].Compat.MatchName != "Grand Theft Auto V" {
		t.Fatalf("existing title wrapper was not cleaned: %q", got.Trending[0].Compat.MatchName)
	}
}
