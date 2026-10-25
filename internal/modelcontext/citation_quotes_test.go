package modelcontext

import (
	"testing"

	"github.com/stretchr/testify/require"
)

func TestCitationTypographicQuotesResolveOnlyCurrentEvidence(t *testing.T) {
	r := newSourceRegistry()
	r.RegisterChunk(ChunkReference{ChunkID: "actual-chunk", DocumentTitle: "Source"})
	r.registerChunk(ChunkReference{ChunkID: "historical-only"}, false)
	for _, tag := range []string{`<ref id="c1"/>`, `<ref id=“c1”/>`} {
		want := r.ExpandText(`<ref id="c1"/>`)
		require.Contains(t, want, `chunk_id="actual-chunk"`)
		require.Equal(t, want, r.ExpandText(tag))
		// Exercise every byte boundary, including boundaries inside UTF-8 quotes.
		for split := range len(tag) + 1 {
			d := newCitationStreamExpander(r)
			got := d.Feed(tag[:split]) + d.Feed(tag[split:]) + d.Flush()
			require.Equal(t, want, got)
		}
	}
	for _, tag := range []string{`<ref id='c1'/>`, `<ref id=‘c1’/>`, `<ref id=“c999”/>`, `<ref id=“c2”/>`, `<ref id=“d1”/>`, `<ref id=“actual-chunk”/>`, `<ref id=“c1 other”/>`, `<kb chunk_id="actual-chunk"/>`} {
		require.Empty(t, r.ExpandText(tag), "format tolerance must not create source authority")
	}
	disabled := newSourceRegistry(false)
	disabled.RegisterChunk(ChunkReference{ChunkID: "actual-chunk"})
	require.Empty(t, disabled.ExpandText(`<ref id=“c1”/>`))
}
