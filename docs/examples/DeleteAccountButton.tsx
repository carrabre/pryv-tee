/**
 * DeleteAccountButton Component
 * 
 * React Native component for deleting user accounts with confirmation.
 * 
 * Usage:
 *   import { DeleteAccountButton } from './DeleteAccountButton';
 *   
 *   <DeleteAccountButton
 *     userId={hashedUserId}
 *     onAccountDeleted={() => {
 *       // Navigate to login, clear state, etc.
 *     }}
 *   />
 */

import React, { useState } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
  Alert,
  ActivityIndicator,
} from 'react-native';
import { deleteAccount, DeleteAccountResponse, getDeleteAccountErrorMessage } from './accountDeletion';

// ============================================================================
// Props Interface
// ============================================================================

export interface DeleteAccountButtonProps {
  /**
   * Hashed user ID (from /user-hash endpoint)
   */
  userId: string;

  /**
   * Callback when account is successfully deleted
   */
  onAccountDeleted?: () => void;

  /**
   * Custom button text
   */
  buttonText?: string;

  /**
   * Show warning text below button
   */
  showWarning?: boolean;

  /**
   * Custom styles
   */
  style?: object;
}

// ============================================================================
// Component
// ============================================================================

export const DeleteAccountButton: React.FC<DeleteAccountButtonProps> = ({
  userId,
  onAccountDeleted,
  buttonText = 'Delete My Account',
  showWarning = true,
  style,
}) => {
  const [isDeleting, setIsDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleDelete = () => {
    // Clear any previous errors
    setError(null);

    Alert.alert(
      '⚠️ Delete Account',
      'This will permanently delete your account and all data. This action cannot be undone.\n\n' +
      'Are you absolutely sure?',
      [
        {
          text: 'Cancel',
          style: 'cancel',
        },
        {
          text: 'Delete Forever',
          style: 'destructive',
          onPress: async () => {
            setIsDeleting(true);

            try {
              const result: DeleteAccountResponse = await deleteAccount(
                userId,
                { requireConfirmation: true }
              );

              if (result.success) {
                Alert.alert(
                  '✅ Account Deleted',
                  `Your account has been permanently deleted.\n\n` +
                  `Summary:\n` +
                  `• ${result.deleted.chats} chats removed\n` +
                  `• Chat history: ${result.deleted.chat_history ? 'Deleted' : 'Not found'}\n` +
                  `• Subscription: ${result.deleted.subscription ? 'Removed' : 'Not found'}\n` +
                  `• Profile: ${result.deleted.user ? 'Deleted' : 'Not found'}`,
                  [
                    {
                      text: 'OK',
                      onPress: () => {
                        // Call success callback
                        onAccountDeleted?.();
                      },
                    },
                  ]
                );
              } else {
                // Partial deletion - show errors
                const errorMessage =
                  result.errors?.join('\n') || 'Some data may not have been deleted.';
                setError(errorMessage);
                
                Alert.alert(
                  '⚠️ Partial Deletion',
                  `Some data may not have been deleted:\n\n${errorMessage}\n\n` +
                  `Please contact support if this persists.`,
                  [{ text: 'OK' }]
                );
              }
            } catch (err) {
              const errorMessage = getDeleteAccountErrorMessage(err);
              setError(errorMessage);
              
              Alert.alert(
                '❌ Deletion Failed',
                `Unable to delete account:\n\n${errorMessage}\n\n` +
                `Please try again or contact support.`,
                [{ text: 'OK' }]
              );
            } finally {
              setIsDeleting(false);
            }
          },
        },
      ],
      { cancelable: true }
    );
  };

  return (
    <View style={[styles.container, style]}>
      <TouchableOpacity
        style={[styles.button, isDeleting && styles.buttonDisabled]}
        onPress={handleDelete}
        disabled={isDeleting}
        activeOpacity={0.8}
      >
        {isDeleting ? (
          <ActivityIndicator color="#fff" />
        ) : (
          <Text style={styles.buttonText}>{buttonText}</Text>
        )}
      </TouchableOpacity>

      {error && (
        <Text style={styles.errorText}>{error}</Text>
      )}

      {showWarning && (
        <Text style={styles.warningText}>
          ⚠️ This action is permanent and cannot be undone.
        </Text>
      )}
    </View>
  );
};

// ============================================================================
// Styles
// ============================================================================

const styles = StyleSheet.create({
  container: {
    padding: 20,
  },
  button: {
    backgroundColor: '#dc3545',
    padding: 15,
    borderRadius: 8,
    alignItems: 'center',
    justifyContent: 'center',
    minHeight: 50,
  },
  buttonDisabled: {
    opacity: 0.6,
  },
  buttonText: {
    color: '#fff',
    fontSize: 16,
    fontWeight: '600',
  },
  errorText: {
    color: '#dc3545',
    marginTop: 10,
    fontSize: 14,
    textAlign: 'center',
  },
  warningText: {
    color: '#666',
    marginTop: 10,
    fontSize: 12,
    textAlign: 'center',
    fontStyle: 'italic',
  },
});

// ============================================================================
// Usage Example
// ============================================================================

/**
 * Example: Using in a Settings Screen
 * 
 * import React from 'react';
 * import { View, StyleSheet } from 'react-native';
 * import { DeleteAccountButton } from './DeleteAccountButton';
 * import { useAuth } from '../hooks/useAuth';
 * 
 * export const SettingsScreen: React.FC = () => {
 *   const { userId, logout } = useAuth();
 * 
 *   const handleAccountDeleted = () => {
 *     // Clear app state
 *     logout();
 *     
 *     // Navigate to login screen
 *     // navigation.reset({
 *     //   index: 0,
 *     //   routes: [{ name: 'Login' }],
 *     // });
 *   };
 * 
 *   return (
 *     <View style={styles.container}>
 *       <View style={styles.dangerZone}>
 *         <Text style={styles.dangerZoneTitle}>Danger Zone</Text>
 *         <DeleteAccountButton
 *           userId={userId}
 *           onAccountDeleted={handleAccountDeleted}
 *         />
 *       </View>
 *     </View>
 *   );
 * };
 * 
 * const styles = StyleSheet.create({
 *   container: {
 *     flex: 1,
 *     padding: 20,
 *   },
 *   dangerZone: {
 *     marginTop: 40,
 *     padding: 20,
 *     borderTopWidth: 1,
 *     borderTopColor: '#eee',
 *   },
 *   dangerZoneTitle: {
 *     fontSize: 18,
 *     fontWeight: '600',
 *     marginBottom: 20,
 *     color: '#dc3545',
 *   },
 * });
 */

