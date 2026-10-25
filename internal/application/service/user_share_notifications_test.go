package service

import (
	"context"
	"strings"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
)

func TestShareNotificationReadStateMergesAndPreservesOtherPreferences(t *testing.T) {
	ctx := context.Background()
	old := []string{"first"}
	instructions := "my search preference"
	repo := &switchTenantUserRepo{users: map[string]types.User{
		"alice": {ID: "alice", Preferences: types.UserPreferences{ReadShareIDs: &old, BrowserSearchInstructions: &instructions}},
		"bob":   {ID: "bob"},
	}}
	svc := newSwitchTenantTestService(repo, nil)
	next := []string{"second", "first", "", strings.Repeat("x", 65)}
	prefs, err := svc.UpdateUserPreferences(ctx, "alice", types.UserPreferences{ReadShareIDs: &next})
	require.NoError(t, err)
	require.Equal(t, []string{"first", "second"}, *prefs.ReadShareIDs)
	require.Equal(t, instructions, *prefs.BrowserSearchInstructions)
	// A second browser with a stale list may acknowledge another share.
	stale := []string{"third"}
	prefs, err = svc.UpdateUserPreferences(ctx, "alice", types.UserPreferences{ReadShareIDs: &stale})
	require.NoError(t, err)
	require.Equal(t, []string{"first", "second", "third"}, *prefs.ReadShareIDs)
	require.Nil(t, repo.users["bob"].Preferences.ReadShareIDs)
	// Unrelated preference patches must retain the read state.
	search := "updated search"
	prefs, err = svc.UpdateUserPreferences(ctx, "alice", types.UserPreferences{BrowserSearchInstructions: &search})
	require.NoError(t, err)
	require.Equal(t, []string{"first", "second", "third"}, *prefs.ReadShareIDs)
}

func TestShareNotificationReadStateIsBoundedAndFailedWritesDoNotAcknowledge(t *testing.T) {
	ctx := context.Background()
	repo := &switchTenantUserRepo{users: map[string]types.User{"alice": {ID: "alice"}}}
	svc := newSwitchTenantTestService(repo, nil)
	ids := make([]string, 2001)
	for i := range ids {
		ids[i] = strings.Repeat("x", i/100+1) + string(rune('A'+i%100))
	}
	prefs, err := svc.UpdateUserPreferences(ctx, "alice", types.UserPreferences{ReadShareIDs: &ids})
	require.NoError(t, err)
	require.Len(t, *prefs.ReadShareIDs, 2000)
	require.Equal(t, ids[1:], *prefs.ReadShareIDs)
	repo.failUpdates = true
	failed := []string{"failed"}
	_, err = svc.UpdateUserPreferences(ctx, "alice", types.UserPreferences{ReadShareIDs: &failed})
	require.Error(t, err)
	require.NotContains(t, *repo.users["alice"].Preferences.ReadShareIDs, "failed")
}
