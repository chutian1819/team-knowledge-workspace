package repository

import (
	"context"
	"time"

	"github.com/Tencent/WeKnora/internal/types"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

// UpdatePreferences serializes merges from multiple devices and updates only
// preferences, preserving concurrently changed account and security fields.
func (r *userRepository) UpdatePreferences(ctx context.Context, userID string,
	merge func(types.UserPreferences) (types.UserPreferences, error),
) (types.UserPreferences, error) {
	var result types.UserPreferences
	err := r.db.WithContext(ctx).Transaction(func(tx *gorm.DB) error {
		var user types.User
		if err := tx.Clauses(clause.Locking{Strength: "UPDATE"}).Where("id = ?", userID).First(&user).Error; err != nil {
			return err
		}
		prefs, err := merge(user.Preferences)
		if err != nil {
			return err
		}
		if err := tx.Model(&types.User{}).Where("id = ?", userID).
			Updates(map[string]interface{}{"preferences": prefs, "updated_at": time.Now()}).Error; err != nil {
			return err
		}
		result = prefs
		return nil
	})
	return result, err
}
