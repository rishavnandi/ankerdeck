package main

import "testing"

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
