package main

import "strings"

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
