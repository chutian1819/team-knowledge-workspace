package repository

import (
	"context"
	"errors"
	"testing"

	"github.com/Tencent/WeKnora/internal/types"
	"github.com/stretchr/testify/require"
	"gorm.io/gorm"
)

func TestUserPreferencesTransactionPreservesAccountFieldsAndRollsBack(t *testing.T) {
	userStatusBackends(t, func(t *testing.T, db *gorm.DB) {
		seedStatusUser(t, db, "reader", false, true)
		repo := &userRepository{db: db}
		ctx := context.Background()
		ids := []string{"first"}
		_, err := repo.UpdatePreferences(ctx, "reader", func(p types.UserPreferences) (types.UserPreferences, error) {
			p.ReadShareIDs = &ids
			return p, nil
		})
		require.NoError(t, err)
		require.NoError(t, db.Model(&types.User{}).Where("id = ?", "reader").Update("is_active", false).Error)
		_, err = repo.UpdatePreferences(ctx, "reader", func(p types.UserPreferences) (types.UserPreferences, error) {
			value := "search preference"
			p.BrowserSearchInstructions = &value
			return p, nil
		})
		require.NoError(t, err)
		_, err = repo.UpdatePreferences(ctx, "reader", func(p types.UserPreferences) (types.UserPreferences, error) {
			p.ReadShareIDs = nil
			return p, errors.New("cancelled update")
		})
		require.Error(t, err)
		stored, err := repo.GetUserByID(ctx, "reader")
		require.NoError(t, err)
		require.False(t, stored.IsActive)
		require.Equal(t, ids, *stored.Preferences.ReadShareIDs)
		require.Equal(t, "search preference", *stored.Preferences.BrowserSearchInstructions)
	})
}
