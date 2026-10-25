package chatpipeline

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"

	"github.com/Tencent/WeKnora/internal/event"
	"github.com/Tencent/WeKnora/internal/models/chat"
	"github.com/Tencent/WeKnora/internal/types"
	"github.com/Tencent/WeKnora/internal/types/interfaces"
	"github.com/google/uuid"
)

// EmptyTruncatedAnswerFallback explains an output-budget exhaustion with no answer text.
const EmptyTruncatedAnswerFallback = "Sorry, this answer hit the model's per-response output limit " +
	"before any text was produced. Try narrowing the question, or raise max_completion_tokens."

// IsLengthFinishReason reports whether a provider ended a response because its
// completion-token budget was exhausted.
func IsLengthFinishReason(reason string) bool {
	switch strings.ToLower(strings.TrimSpace(reason)) {
	case "length", "max_tokens", "max_output_tokens":
		return true
	default:
		return false
	}
}

// PluginChatCompletionStream implements streaming chat completion functionality
// as a plugin that can be registered to EventManager
type PluginChatCompletionStream struct {
	modelService interfaces.ModelService // Interface for model operations
}

// NewPluginChatCompletionStream creates a new PluginChatCompletionStream instance
// and registers it with the EventManager
func NewPluginChatCompletionStream(eventManager *EventManager,
	modelService interfaces.ModelService,
) *PluginChatCompletionStream {
	res := &PluginChatCompletionStream{
		modelService: modelService,
	}
	eventManager.Register(res)
	return res
}

// ActivationEvents returns the event types this plugin handles
func (p *PluginChatCompletionStream) ActivationEvents() []types.EventType {
	return []types.EventType{types.CHAT_COMPLETION_STREAM}
}

// OnEvent handles streaming chat completion events
// It prepares the chat model, messages, and initiates streaming response
func (p *PluginChatCompletionStream) OnEvent(ctx context.Context,
	eventType types.EventType, chatManage *types.ChatManage, next func() *PluginError,
) *PluginError {
	pipelineInfo(ctx, "Stream", "input", map[string]interface{}{
		"session_id":     chatManage.SessionID,
		"user_question":  chatManage.UserContent,
		"history_rounds": len(chatManage.History),
		"chat_model":     chatManage.ChatModelID,
	})

	// Prepare chat model and options
	chatModel, opt, err := prepareChatModel(ctx, p.modelService, chatManage)
	if err != nil {
		return ErrGetChatModel.WithError(err)
	}

	// Prepare base messages without history

	chatMessages, modelContext := prepareMessagesWithModelContext(ctx, chatManage)
	chatMessages = modelContext.EncodeMessages(chatMessages)
	reportModelContextLeaks(ctx, "Stream", modelContext, chatMessages)
	ctx = withPromptCacheMetadata(ctx, chatModel, chatMessages, opt, "knowledge_qa")
	pipelineInfo(ctx, "Stream", "messages_ready", map[string]interface{}{
		"message_count": len(chatMessages),
		"system_prompt": chatMessages[0].Content,
	})
	pipelineInfo(ctx, "Stream", "user_message", map[string]interface{}{
		"content": chatMessages[len(chatMessages)-1].Content,
	})
	// EventBus is required for event-driven streaming
	if chatManage.EventBus == nil {
		pipelineError(ctx, "Stream", "eventbus_missing", map[string]interface{}{
			"session_id": chatManage.SessionID,
		})
		return ErrModelCall.WithError(errors.New("EventBus is required for streaming"))
	}
	eventBus := chatManage.EventBus

	pipelineInfo(ctx, "Stream", "eventbus_ready", map[string]interface{}{
		"session_id": chatManage.SessionID,
	})

	// Initiate streaming chat model call with independent context
	pipelineInfo(ctx, "Stream", "model_call", map[string]interface{}{
		"chat_model": chatManage.ChatModelID,
	})
	responseChan, err := chatModel.ChatStream(ctx, chatMessages, opt)
	if err != nil {
		pipelineError(ctx, "Stream", "model_call", map[string]interface{}{
			"chat_model": chatManage.ChatModelID,
			"error":      err.Error(),
		})
		return ErrModelCall.WithError(err)
	}
	if responseChan == nil {
		pipelineError(ctx, "Stream", "model_call", map[string]interface{}{
			"chat_model": chatManage.ChatModelID,
			"error":      "nil_channel",
		})
		return ErrModelCall.WithError(errors.New("chat stream returned nil channel"))
	}

	pipelineInfo(ctx, "Stream", "model_started", map[string]interface{}{
		"session_id": chatManage.SessionID,
	})

	// Start goroutine to consume channel and emit events directly.
	// reasoning_content is routed to EventAgentThought (SSE response_type=thinking)
	// and plain answer text to EventAgentFinalAnswer, matching the Agent pipeline.
	// The goroutine monitors ctx.Done() to avoid leaking when the context is cancelled
	// and the upstream channel is not closed promptly.
	go func() {
		answerDecoder := modelContext.StreamDecoder()
		thinkingDecoder := modelContext.StreamDecoder()
		thinkingID := fmt.Sprintf("%s-thinking", uuid.New().String()[:8])
		answerID := fmt.Sprintf("%s-answer", uuid.New().String()[:8])
		thinkingOpen := false
		answerCompleted := false
		answerProduced := false
		var rawAnswer strings.Builder
		var heldAnswer strings.Builder
		needsReview := len(chatManage.MergeResult) > 0
		reviewed := false
		continuations := 0

		closeThinking := func() {
			if !thinkingOpen {
				return
			}
			eventBus.Emit(ctx, types.Event{
				ID:        thinkingID,
				Type:      types.EventType(event.EventAgentThought),
				SessionID: chatManage.SessionID,
				Data: event.AgentThoughtData{
					Done: true,
				},
			})
			thinkingOpen = false
		}

		// flushDecoders drains any handle suffix the stream decoders held back to
		// bridge references split across provider chunks. Both the normal close
		// and the cancellation path must call this, otherwise a resource
		// reference in flight at teardown is silently dropped (and never
		// persisted, since the assistant message is saved from these events).
		flushDecoders := func() {
			// A cancelled or failed review must not publish the unverified draft.
			if needsReview && !reviewed {
				return
			}
			thinkingTail := thinkingDecoder.Flush()
			if thinkingTail != "" {
				_ = eventBus.Emit(ctx, types.Event{
					ID:        thinkingID,
					Type:      types.EventType(event.EventAgentThought),
					SessionID: chatManage.SessionID,
					Data:      event.AgentThoughtData{Content: thinkingTail},
				})
			}
			answerTail := answerDecoder.Flush()
			if answerTail != "" {
				_ = eventBus.Emit(ctx, types.Event{
					ID:        answerID,
					Type:      types.EventType(event.EventAgentFinalAnswer),
					SessionID: chatManage.SessionID,
					Data:      event.AgentFinalAnswerData{Content: answerTail},
				})
			}
		}

		for {
			select {
			case <-ctx.Done():
				flushDecoders()
				closeThinking()
				pipelineInfo(ctx, "Stream", "context_cancelled", map[string]interface{}{
					"session_id": chatManage.SessionID,
				})
				return

			case response, ok := <-responseChan:
				if !ok {
					flushDecoders()
					closeThinking()
					pipelineInfo(ctx, "Stream", "channel_close", map[string]interface{}{
						"session_id": chatManage.SessionID,
					})
					return
				}

				// A stream that stopped without a finish reason is a broken
				// one, not a short answer: report it the way a read error is
				// reported instead of closing the answer as complete.
				if response.ResponseType == types.ResponseTypeAnswer && response.Done &&
					response.FinishReason == types.FinishReasonIncomplete {
					response.ResponseType = types.ResponseTypeError
					response.Content = types.StreamEndedEarlyError
				}
				if response.ResponseType == types.ResponseTypeError {
					pipelineError(ctx, "Stream", "stream_error", map[string]interface{}{
						"session_id": chatManage.SessionID,
						"error":      response.Content,
					})
					eventBus.Emit(ctx, types.Event{
						ID:        fmt.Sprintf("%s-error", uuid.New().String()[:8]),
						Type:      types.EventType(event.EventError),
						SessionID: chatManage.SessionID,
						Data: event.ErrorData{
							Error:     response.Content,
							Stage:     "chat_completion_stream",
							SessionID: chatManage.SessionID,
						},
					})
					continue
				}

				if response.ResponseType == types.ResponseTypeThinking {
					response.Content = thinkingDecoder.Feed(response.Content)
					if response.Done {
						response.Content += thinkingDecoder.Flush()
					}
					if response.Content != "" {
						thinkingOpen = true
						eventBus.Emit(ctx, types.Event{
							ID:        thinkingID,
							Type:      types.EventType(event.EventAgentThought),
							SessionID: chatManage.SessionID,
							Data: event.AgentThoughtData{
								Content: response.Content,
								Done:    false,
							},
						})
					}
					if response.Done {
						closeThinking()
					}
					continue
				}

				if response.ResponseType == types.ResponseTypeAnswer {
					// Providers can emit a completion once for finish_reason and again
					// for their EOF sentinel. A final answer is a terminal event for a
					// single stream, so forwarding a later duplicate would put an answer
					// after the session's complete event.
					if answerCompleted {
						continue
					}
					rawAnswer.WriteString(response.Content)
					resume := response.Done && IsLengthFinishReason(response.FinishReason) &&
						rawAnswer.Len() > 0 && len(chatManage.MergeResult) > 0 && continuations < 2
					response.Content = answerDecoder.Feed(response.Content)
					if response.Done && !resume {
						response.Content += answerDecoder.Flush()
					}
					if strings.TrimSpace(response.Content) != "" {
						answerProduced = true
					}
					truncated := response.Done && IsLengthFinishReason(response.FinishReason)
					if needsReview && !reviewed {
						heldAnswer.WriteString(response.Content)
						response.Content = ""
						if response.Done && !resume {
							if truncated {
								response.Content = heldAnswer.String()
								// Keep the visible incomplete marker; do not pretend a
								// capped draft passed the evidence review.
								reviewed = true
							} else {
								go drainFinishedAnswerStream(ctx, responseChan)
								corrected, reviewErr := reviewSourcedAnswer(ctx, chatModel, chatMessages, opt, rawAnswer.String())
								if reviewErr != nil {
									pipelineError(ctx, "Stream", "grounding_review", map[string]interface{}{"error": reviewErr.Error()})
									_ = eventBus.Emit(ctx, types.Event{ID: answerID + "-review-error", Type: types.EventType(event.EventError), SessionID: chatManage.SessionID,
										Data: event.ErrorData{Stage: "answer_grounding_review", Error: "回答的来源核验未完成，请重试。"}})
									return
								}
								reviewed = true
								rawAnswer.Reset()
								rawAnswer.WriteString(corrected)
								response.Content = modelContext.DecodeOutputText(corrected)
							}
							heldAnswer.Reset()
						}
					}
					if resume {
						// Keep one visible answer segment and the same citation registry.
						// No terminal answer is emitted until the continuation finishes.
						closeThinking()
						if response.Content != "" {
							_ = eventBus.Emit(ctx, types.Event{ID: answerID, Type: types.EventType(event.EventAgentFinalAnswer), SessionID: chatManage.SessionID,
								Data: event.AgentFinalAnswerData{Content: response.Content}})
						}
						messages := append(slices.Clone(chatMessages),
							chat.Message{Role: "assistant", Content: rawAnswer.String()},
							chat.Message{Role: "user", Content: "Continue the interrupted answer exactly from where it ended. Do not repeat or restart it. Complete the remaining requested parts and the final sentence, using only the same source evidence and citation handles. Keep the continuation concise."})
						continuations++
						go drainFinishedAnswerStream(ctx, responseChan)
						nextCtx := types.WithLLMCallMetadata(ctx, "knowledge_qa_continuation", "")
						nextChannel, continuationErr := chatModel.ChatStream(nextCtx, messages, opt)
						if continuationErr != nil || nextChannel == nil {
							_ = eventBus.Emit(ctx, types.Event{ID: answerID + "-error", Type: types.EventType(event.EventError), SessionID: chatManage.SessionID,
								Data: event.ErrorData{Stage: "answer_continuation", Error: "The answer was interrupted and could not be continued. Please retry."}})
							return
						}
						// Providers may still send their duplicate EOF sentinel. Drain it
						// without letting it finish the new response or block the producer.
						responseChan = nextChannel
						thinkingDecoder = modelContext.StreamDecoder()
						continue
					}
					if response.Done {
						answerCompleted = true
					}
					if truncated && !answerProduced {
						response.Content = EmptyTruncatedAnswerFallback
						answerProduced = true
					}
					if truncated && continuations > 0 {
						response.Content += "\n\n（回答仍达到输出上限，内容尚未完成，请继续生成。）"
					}
					closeThinking()
					eventBus.Emit(ctx, types.Event{
						ID:        answerID,
						Type:      types.EventType(event.EventAgentFinalAnswer),
						SessionID: chatManage.SessionID,
						Data: event.AgentFinalAnswerData{
							Content:   response.Content,
							Done:      response.Done,
							Truncated: truncated,
						},
					})
				}
			}
		}
	}()

	return next()
}

func drainFinishedAnswerStream(ctx context.Context, responses <-chan types.StreamResponse) {
	for {
		select {
		case <-ctx.Done():
			return
		case _, ok := <-responses:
			if !ok {
				return
			}
		}
	}
}
