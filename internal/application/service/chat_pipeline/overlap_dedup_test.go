package chatpipeline

import (
	"context"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
)

// Literal containment keeps the complete body and its extra fact, even when
// the short excerpt scored better. Mere token overlap cannot remove evidence.
func TestRemovePartialOverlapsSizeGuard(t *testing.T) {
	near := []*types.SearchResult{
		{ID: "a", Content: "alpha beta gamma delta epsilon zeta eta theta", Score: 0.9},
		{ID: "b", Content: "alpha beta gamma delta epsilon zeta eta theta iota", Score: 0.5},
	}
	if got := removePartialOverlaps(context.Background(), near); len(got) != 1 || got[0].ID != "b" || got[0].Score != 0.9 {
		t.Fatalf("containment lost an extra fact or its relevance: %+v", got)
	}

	var page strings.Builder
	for i := 0; i < 20; i++ {
		page.WriteString("alpha beta gamma delta epsilon zeta eta theta kappa lambda mu nu xi omicron pi rho ")
		page.WriteString("filler" + string(rune('a'+i)) + " ")
	}
	mixed := []*types.SearchResult{
		{ID: "chunk", Content: "alpha beta gamma delta epsilon zeta eta theta sigma", Score: 0.4},
		{ID: "page", Content: page.String() + " word1 word2 word3 word4 word5 word6 word7 word8 word9 word10" +
			" word11 word12 word13 word14 word15 word16 word17 word18 word19 word20", Score: 0.9},
	}
	if got := removePartialOverlaps(context.Background(), mixed); len(got) != 2 {
		t.Fatalf("short chunk dropped against a much longer text: %+v", got)
	}
}

func TestEvidenceOverlapRetainsDifferentThresholdsAndNegations(t *testing.T) {
	rows := []*types.SearchResult{
		{ID: "positive", Content: "alpha beta gamma delta epsilon zeta eta theta successful", Score: 0.99},
		{ID: "negative", Content: "alpha beta gamma delta epsilon zeta eta theta not successful", Score: 0.8},
		{ID: "threshold-a", Content: "alpha beta gamma delta epsilon zeta eta theta threshold 0.25", Score: 0.9},
		{ID: "threshold-b", Content: "alpha beta gamma delta epsilon zeta eta theta threshold 0.3", Score: 0.7},
	}
	if got := removePartialOverlaps(context.Background(), rows); len(got) != 4 {
		t.Fatalf("distinct evidence discarded: %+v", got)
	}
}
