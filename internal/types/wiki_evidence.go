package types

import "encoding/json"

// WikiEvidenceMetadataKey is reserved for source fingerprints captured by the
// automatic Wiki pipeline. It is not a user assertion of provenance.
const WikiEvidenceMetadataKey = "_wiki_source_fingerprints_v1"

// WikiSourceFingerprints returns a copy of the evidence snapshot. Missing,
// malformed and legacy metadata have no verified snapshot.
func WikiSourceFingerprints(metadata JSON) map[string]string {
	var fields map[string]json.RawMessage
	if json.Unmarshal(metadata, &fields) != nil {
		return nil
	}
	var fingerprints map[string]string
	if json.Unmarshal(fields[WikiEvidenceMetadataKey], &fingerprints) != nil {
		return nil
	}
	return fingerprints
}

// WithWikiSourceFingerprints preserves unrelated metadata. A nil snapshot
// removes the reserved field; an empty snapshot is not verified evidence.
func WithWikiSourceFingerprints(metadata JSON, fingerprints map[string]string) JSON {
	fields := map[string]json.RawMessage{}
	_ = json.Unmarshal(metadata, &fields)
	if fields == nil {
		fields = map[string]json.RawMessage{}
	}
	delete(fields, WikiEvidenceMetadataKey)
	if len(fingerprints) > 0 {
		fields[WikiEvidenceMetadataKey], _ = json.Marshal(fingerprints)
	}
	encoded, _ := json.Marshal(fields)
	return JSON(encoded)
}
