package chatpipeline

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Tencent/WeKnora/internal/config"
	"github.com/Tencent/WeKnora/internal/models/chat"
	"github.com/Tencent/WeKnora/internal/models/rerank"
	"github.com/Tencent/WeKnora/internal/reranking"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/stretchr/testify/require"
)

type evidencePlanningModel struct{ output string }

func (m *evidencePlanningModel) Chat(context.Context, []chat.Message, *chat.ChatOptions) (*types.ChatResponse, error) {
	return &types.ChatResponse{Content: m.output}, nil
}
func (*evidencePlanningModel) ChatStream(context.Context, []chat.Message, *chat.ChatOptions) (<-chan types.StreamResponse, error) {
	return nil, nil
}
func (*evidencePlanningModel) GetModelName() string { return "plan" }
func (*evidencePlanningModel) GetModelID() string   { return "plan" }

func TestEvidencePlanKeepsSourcedFollowUpRetrievable(t *testing.T) {
	cm := &types.ChatManage{PipelineRequest: types.PipelineRequest{EnableRewrite: true,
		SearchTargets: types.SearchTargets{{KnowledgeBaseID: "kb", Type: types.SearchTargetTypeKnowledgeBase}}},
		PipelineState: types.PipelineState{HistoryLoaded: true, History: []*types.History{{KnowledgeReferences: types.References{{ID: "prior"}}}}}}
	cm.Query = "Calculate the relative improvement, retaining the source."
	m := &evidencePlanningModel{output: `{"rewrite_query":"Project A baseline and updated success rates","intent":"follow_up","search_queries":["Project A success rate experiment","Project A success rate experiment",""]}`}
	p := &PluginQueryUnderstand{modelService: &stubModelService{model: m}, config: &config.Config{Conversation: &config.ConversationConfig{}}}
	require.Nil(t, p.OnEvent(context.Background(), types.QUERY_UNDERSTAND, cm, func() *PluginError { return nil }))
	require.Equal(t, types.IntentKBSearch, cm.Intent)
	require.Equal(t, []string{"Project A success rate experiment"}, cm.SearchQueries)
	cm.History = nil
	cm.Intent = types.IntentFollowUp
	require.False(t, shouldRetrieveFollowUpEvidence(cm), "an unsourced arithmetic chat must not acquire a KB scope")
}

type selectedEvidenceService struct {
	interfaces.KnowledgeService
	docs []*types.Knowledge
	err  error
}

func (s *selectedEvidenceService) GetKnowledgeBatchWithSharedAccess(context.Context, uint64, []string) ([]*types.Knowledge, error) {
	return s.docs, s.err
}

func TestEvidenceScopeIsIntersectionAndFailsClosed(t *testing.T) {
	cm := &types.ChatManage{PipelineRequest: types.PipelineRequest{TenantID: 1, KnowledgeIDs: []string{"selected", "outside"},
		SearchTargets: types.SearchTargets{{Type: types.SearchTargetTypeKnowledgeBase, KnowledgeBaseID: "allowed", TenantID: 1}}},
		PipelineState: types.PipelineState{ExclusiveDocumentScope: true}}
	p := &PluginSearch{knowledgeService: &selectedEvidenceService{docs: []*types.Knowledge{
		{ID: "selected", KnowledgeBaseID: "allowed"}, {ID: "outside", KnowledgeBaseID: "forbidden"}, {ID: "not-selected", KnowledgeBaseID: "allowed"},
	}}}
	p.narrowExplicitDocuments(context.Background(), cm)
	require.Len(t, cm.SearchTargets, 1)
	require.Equal(t, []string{"selected"}, cm.SearchTargets[0].KnowledgeIDs)
	require.Equal(t, types.SearchTargetTypeKnowledge, cm.SearchTargets[0].Type)
	require.False(t, historyReferenceInScope(cm, &types.SearchResult{KnowledgeBaseID: "allowed", KnowledgeID: "not-selected"}))
	require.True(t, historyReferenceInScope(cm, &types.SearchResult{KnowledgeBaseID: "allowed", KnowledgeID: "selected"}))
	p.knowledgeService = &selectedEvidenceService{err: fmt.Errorf("access revoked")}
	p.narrowExplicitDocuments(context.Background(), cm)
	require.Empty(t, cm.SearchTargets, "a permission failure cannot fall back to the full KB")
}

func TestEvidenceSourceRestrictionPreservesUnionUnlessExclusive(t *testing.T) {
	require.True(t, requestsExclusiveDocuments("请只依据选中的HTML资料回答", []string{"selected"}))
	require.False(t, requestsExclusiveDocuments("请不要只依据这一个文档", []string{"selected"}))
	require.False(t, requestsExclusiveDocuments("Compare this document and the library", []string{"selected"}))
	require.False(t, requestsExclusiveDocuments("只根据本库回答", nil))
	queries := make([]string, 12)
	for i := range queries {
		queries[i] = fmt.Sprintf("fact %d", i)
	}
	require.Len(t, normalizeEvidenceQueries(queries, "original"), maxEvidenceQueries)
}

type evidenceSearchService struct {
	interfaces.KnowledgeBaseService
	mu      sync.Mutex
	queries []string
}

func (s *evidenceSearchService) GetKnowledgeBasesByIDsOnly(context.Context, []string) ([]*types.KnowledgeBase, error) {
	return nil, nil
}
func (s *evidenceSearchService) ResolveEmbeddingModelKeys(context.Context, []*types.KnowledgeBase) map[string]string {
	return nil
}
func (s *evidenceSearchService) HybridSearch(_ context.Context, _ string, p types.SearchParams) ([]*types.SearchResult, error) {
	s.mu.Lock()
	s.queries = append(s.queries, p.QueryText)
	s.mu.Unlock()
	return []*types.SearchResult{{ID: p.QueryText, KnowledgeID: "doc", Content: p.QueryText, Score: 0.8}}, nil
}
func TestEvidenceSubQuestionsActuallyRunRetrieval(t *testing.T) {
	s := &evidenceSearchService{}
	p := &PluginSearch{knowledgeBaseService: s}
	cm := &types.ChatManage{PipelineRequest: types.PipelineRequest{EmbeddingTopK: 10, SearchTargets: types.SearchTargets{{Type: types.SearchTargetTypeKnowledgeBase, KnowledgeBaseID: "kb"}}},
		PipelineState: types.PipelineState{RewriteQuery: "compare", SearchQueries: []string{"subject A", "subject B"}}}
	r, err := p.searchEvidencePlan(context.Background(), cm)
	require.NoError(t, err)
	require.Len(t, r, 3)
	require.Len(t, cm.PlannedRetrievals, 2)
	require.ElementsMatch(t, []string{"compare", "subject A", "subject B"}, s.queries)
}

func TestEvidenceSelectionKeepsMergedSubQuestionUnderBudget(t *testing.T) {
	rows := []*types.SearchResult{{ID: "popular-1", Score: 0.99}, {ID: "popular-2", Score: 0.98}, {ID: "rare-parent", Score: 0.6, SubChunkID: []string{"rare-evidence"}}}
	kept := selectEvidenceCoverage(rows, 2, []string{"rare-evidence"})
	require.Equal(t, []*types.SearchResult{rows[0], rows[2]}, kept)
}

type evidenceReranker struct{}

func (*evidenceReranker) GetModelID() string   { return "evidence" }
func (*evidenceReranker) GetModelName() string { return "evidence" }
func (*evidenceReranker) Rerank(_ context.Context, query string, docs []string) ([]rerank.RankResult, error) {
	var out []rerank.RankResult
	for i, d := range docs {
		score := 0.01
		if strings.Contains(d, query) {
			score = 0.9
		}
		out = append(out, rerank.RankResult{Index: i, RelevanceScore: score})
	}
	return out, nil
}
func TestEvidenceRerankRetainsEachQuestionRatherThanDuplicateMajority(t *testing.T) {
	a := &types.SearchResult{ID: "a", Content: "alpha answer", Score: 0.9}
	b := &types.SearchResult{ID: "b", Content: "beta answer", Score: 0.5}
	cm := &types.ChatManage{PipelineRequest: types.PipelineRequest{RerankTopK: 2}, PipelineState: types.PipelineState{
		RerankResult:      []*types.SearchResult{a, {ID: "a-copy", Content: "alpha copy", Score: 0.89}},
		PlannedRetrievals: []types.PlannedRetrieval{{Query: "alpha", Results: []*types.SearchResult{a, b}}, {Query: "beta", Results: []*types.SearchResult{a, b}}}}}
	(&PluginRerank{}).preservePlannedEvidence(context.Background(), &evidenceReranker{}, cm, reranking.Options{TopK: 2, Threshold: 0.2, MaxCandidates: 20})
	require.Len(t, cm.RerankResult, 2)
	require.Equal(t, "a", cm.RerankResult[0].ID)
	require.Equal(t, "b", cm.RerankResult[1].ID)
}

type evidenceContinuationModel struct {
	mu       sync.Mutex
	calls    int
	endless  bool
	messages [][]chat.Message
}

func (*evidenceContinuationModel) Chat(_ context.Context, msgs []chat.Message, _ *chat.ChatOptions) (*types.ChatResponse, error) {
	var data map[string]string
	_ = json.Unmarshal([]byte(msgs[len(msgs)-1].Content), &data)
	return &types.ChatResponse{Content: data["draft_for_evidence_audit"], FinishReason: "stop"}, nil
}
func (m *evidenceContinuationModel) GetModelName() string { return "continuation" }
func (m *evidenceContinuationModel) GetModelID() string   { return "continuation" }
func (m *evidenceContinuationModel) ChatStream(_ context.Context, msgs []chat.Message, _ *chat.ChatOptions) (<-chan types.StreamResponse, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.calls++
	m.messages = append(m.messages, msgs)
	content, reason := "A sentence and res://00", "length"
	if m.calls > 1 {
		content, reason = "01.", "stop"
	}
	if m.endless {
		content, reason = "unfinished ", "length"
	}
	ch := make(chan types.StreamResponse, 3)
	ch <- types.StreamResponse{ResponseType: types.ResponseTypeAnswer, Content: content}
	ch <- types.StreamResponse{ResponseType: types.ResponseTypeAnswer, Done: true, FinishReason: reason}
	ch <- types.StreamResponse{ResponseType: types.ResponseTypeAnswer, Done: true}
	close(ch)
	return ch, nil
}
func TestEvidenceAnswerContinuesWithoutPrematureDoneOrBrokenSourceHandle(t *testing.T) {
	bus := &syncEventBus{}
	model := &evidenceContinuationModel{}
	cm := &types.ChatManage{PipelineRequest: types.PipelineRequest{SessionID: "continue"}, PipelineState: types.PipelineState{UserContent: "resource://AbCdEfGhIjKlMnOpQrStUv", MergeResult: []*types.SearchResult{{ID: "body", KnowledgeID: "doc", Content: "evidence"}}}, PipelineContext: types.PipelineContext{EventBus: bus}}
	withoutCitations := false
	cm.CitationEnabled = &withoutCitations
	require.Nil(t, (&PluginChatCompletionStream{modelService: &stubModelService{model: model}}).OnEvent(context.Background(), types.CHAT_COMPLETION_STREAM, cm, func() *PluginError { return nil }))
	require.Eventually(t, func() bool {
		for _, e := range bus.finalAnswerEvents() {
			if e.Done {
				return true
			}
		}
		return false
	}, 2*time.Second, 5*time.Millisecond)
	var text string
	done := 0
	for _, e := range bus.finalAnswerEvents() {
		text += e.Content
		if e.Done {
			done++
		}
		require.False(t, e.Truncated)
	}
	require.Equal(t, 1, done)
	require.Contains(t, text, "resource://AbCdEfGhIjKlMnOpQrStUv")
	require.NotContains(t, text, "res://00")
	model.mu.Lock()
	defer model.mu.Unlock()
	require.Equal(t, 2, model.calls)
	require.Contains(t, model.messages[1][len(model.messages[1])-2].Content, "res://00")
}
func TestEvidenceAnswerContinuationIsBoundedAndReportsStillIncomplete(t *testing.T) {
	bus := &syncEventBus{}
	model := &evidenceContinuationModel{endless: true}
	cm := &types.ChatManage{PipelineState: types.PipelineState{MergeResult: []*types.SearchResult{{ID: "body", Content: "evidence"}}}, PipelineContext: types.PipelineContext{EventBus: bus}}
	withoutCitations := false
	cm.CitationEnabled = &withoutCitations
	require.Nil(t, (&PluginChatCompletionStream{modelService: &stubModelService{model: model}}).OnEvent(context.Background(), types.CHAT_COMPLETION_STREAM, cm, func() *PluginError { return nil }))
	require.Eventually(t, func() bool {
		for _, e := range bus.finalAnswerEvents() {
			if e.Done {
				return true
			}
		}
		return false
	}, 2*time.Second, 5*time.Millisecond)
	events := bus.finalAnswerEvents()
	require.True(t, events[len(events)-1].Truncated)
	require.Contains(t, events[len(events)-1].Content, "尚未完成")
	model.mu.Lock()
	defer model.mu.Unlock()
	require.Equal(t, 3, model.calls)
}

type evidenceCitationRepairModel struct{ calls int }

func (*evidenceCitationRepairModel) GetModelName() string { return "citation-repair" }
func (*evidenceCitationRepairModel) GetModelID() string   { return "citation-repair" }
func (m *evidenceCitationRepairModel) Chat(context.Context, []chat.Message, *chat.ChatOptions) (*types.ChatResponse, error) {
	m.calls++
	return &types.ChatResponse{Content: `Supported answer.<ref id="c1"/>`, FinishReason: "stop"}, nil
}
func (m *evidenceCitationRepairModel) ChatStream(_ context.Context, _ []chat.Message, _ *chat.ChatOptions) (<-chan types.StreamResponse, error) {
	m.calls++
	content := "UNCITED DRAFT."
	if m.calls > 1 {
		content = `Supported answer.<ref id="c1"/>`
	}
	ch := make(chan types.StreamResponse, 2)
	ch <- types.StreamResponse{ResponseType: types.ResponseTypeAnswer, Content: content}
	ch <- types.StreamResponse{ResponseType: types.ResponseTypeAnswer, Done: true, FinishReason: "stop"}
	close(ch)
	return ch, nil
}
func TestEvidenceUncitedDraftIsRepairedBeforePublication(t *testing.T) {
	bus := &syncEventBus{}
	model := &evidenceCitationRepairModel{}
	cm := &types.ChatManage{PipelineState: types.PipelineState{MergeResult: []*types.SearchResult{{ID: "body", KnowledgeID: "doc", KnowledgeBaseID: "kb", KnowledgeTitle: "Source", Content: "Supported answer."}}}, PipelineContext: types.PipelineContext{EventBus: bus}}
	require.Nil(t, (&PluginChatCompletionStream{modelService: &stubModelService{model: model}}).OnEvent(context.Background(), types.CHAT_COMPLETION_STREAM, cm, func() *PluginError { return nil }))
	require.Eventually(t, func() bool {
		for _, e := range bus.finalAnswerEvents() {
			if e.Done {
				return true
			}
		}
		return false
	}, 2*time.Second, 5*time.Millisecond)
	var text string
	for _, e := range bus.finalAnswerEvents() {
		text += e.Content
	}
	require.NotContains(t, text, "UNCITED DRAFT")
	require.Contains(t, text, `chunk_id="body"`)
	require.Equal(t, 2, model.calls)
}
