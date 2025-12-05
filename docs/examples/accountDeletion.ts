/**
 * Account Deletion API Service
 * 
 * Complete TypeScript implementation for deleting user accounts
 * in React Native applications.
 * 
 * Usage:
 *   import { deleteAccount, getUserHash } from './accountDeletion';
 *   
 *   const userId = await getUserHash(walletAddress, message, signature);
 *   const result = await deleteAccount(userId);
 */

// ============================================================================
// Types
// ============================================================================

export interface DeleteAccountRequest {
  userId: string;
  confirm?: string;
}

export interface DeleteAccountResponse {
  success: boolean;
  message: string;
  deleted: {
    chats: number;
    chat_history: boolean;
    subscription: boolean;
    user: boolean;
  };
  errors?: string[];
}

export interface DeleteAccountError {
  error: string;
  details?: string;
  hint?: string;
}

// ============================================================================
// Configuration
// ============================================================================

// Replace with your server URL
const API_BASE_URL = process.env.API_BASE_URL || 'https://your-server.com';

// ============================================================================
// Core Functions
// ============================================================================

/**
 * Get hashed user ID from wallet address
 * 
 * Call this first if you only have the raw wallet address.
 * The hashed user ID is required for all account operations.
 * 
 * @param walletAddress - Raw Ethereum wallet address (0x...)
 * @param message - Message that was signed
 * @param signature - Signature of the message
 * @returns Hashed user ID
 */
export async function getUserHash(
  walletAddress: string,
  message: string,
  signature: string
): Promise<string> {
  try {
    const url = new URL(`${API_BASE_URL}/user-hash`);
    url.searchParams.set('walletAddress', walletAddress);
    url.searchParams.set('message', message);
    url.searchParams.set('signature', signature);

    const response = await fetch(url.toString(), {
      method: 'GET',
      headers: {
        'Content-Type': 'application/json',
      },
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(
        error.error || `Failed to get user hash: ${response.status}`
      );
    }

    const data = await response.json();
    return data.userId;
  } catch (error) {
    if (error instanceof TypeError) {
      throw new Error('Network error. Please check your internet connection.');
    }
    throw error;
  }
}

/**
 * Delete user account and all associated data
 * 
 * ⚠️ WARNING: This action is IRREVERSIBLE.
 * All user data will be permanently deleted:
 * - All chat messages and conversations
 * - Chat history
 * - User subscription records
 * - User profile/account data
 * 
 * @param userId - Hashed user ID (from getUserHash or stored in app)
 * @param options - Deletion options
 * @returns Deletion result with summary
 */
export async function deleteAccount(
  userId: string,
  options: { requireConfirmation?: boolean } = {}
): Promise<DeleteAccountResponse> {
  const { requireConfirmation = true } = options;

  if (!userId || userId.length < 64) {
    throw new Error('Invalid user ID. Must be a hashed user ID from /user-hash');
  }

  const body: DeleteAccountRequest = {
    userId,
  };

  // Add confirmation for safety
  if (requireConfirmation) {
    body.confirm = 'DELETE';
  }

  try {
    const response = await fetch(`${API_BASE_URL}/account`, {
      method: 'DELETE',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body),
    });

    const data = await response.json();

    if (!response.ok) {
      const error: DeleteAccountError = data;
      throw new Error(
        error.error || error.details || `HTTP ${response.status}`
      );
    }

    return data as DeleteAccountResponse;
  } catch (error) {
    if (error instanceof TypeError) {
      throw new Error('Network error. Please check your internet connection.');
    }
    throw error;
  }
}

// ============================================================================
// Error Handling Utilities
// ============================================================================

/**
 * Get user-friendly error message from error
 */
export function getDeleteAccountErrorMessage(error: unknown): string {
  if (error instanceof Error) {
    const message = error.message.toLowerCase();

    // Network errors
    if (message.includes('network') || message.includes('fetch')) {
      return 'Network error. Please check your internet connection and try again.';
    }

    // Validation errors
    if (message.includes('userid') || message.includes('invalid')) {
      return 'Invalid user ID. Please make sure you are logged in.';
    }

    // Server errors
    if (message.includes('500') || message.includes('server')) {
      return 'Server error. Please try again later or contact support.';
    }

    // User cancellation
    if (message.includes('cancelled') || message.includes('cancel')) {
      return 'Account deletion was cancelled.';
    }

    // Return original message if it's user-friendly
    return error.message;
  }

  return 'An unexpected error occurred. Please try again.';
}

// ============================================================================
// React Native Helper Functions
// ============================================================================

/**
 * Delete account with React Native Alert confirmation
 * 
 * This function shows a confirmation dialog before deletion.
 * 
 * @param userId - Hashed user ID
 * @param onSuccess - Callback when deletion succeeds
 * @param onError - Callback when deletion fails
 * @param onCancel - Callback when user cancels
 */
export async function deleteAccountWithConfirmation(
  userId: string,
  onSuccess?: (result: DeleteAccountResponse) => void,
  onError?: (error: Error) => void,
  onCancel?: () => void
): Promise<void> {
  // Import Alert dynamically to avoid issues in non-React Native environments
  const { Alert } = require('react-native');

  return new Promise((resolve, reject) => {
    Alert.alert(
      '⚠️ Delete Account',
      'Are you sure you want to delete your account? This action cannot be undone and will permanently delete:\n\n' +
      '• All your chat messages\n' +
      '• Your chat history\n' +
      '• Your subscription\n' +
      '• Your profile data',
      [
        {
          text: 'Cancel',
          style: 'cancel',
          onPress: () => {
            onCancel?.();
            reject(new Error('User cancelled'));
          },
        },
        {
          text: 'Delete Forever',
          style: 'destructive',
          onPress: async () => {
            try {
              const result = await deleteAccount(userId, { requireConfirmation: true });

              if (result.success) {
                Alert.alert(
                  '✅ Account Deleted',
                  `Your account has been successfully deleted.\n\n` +
                  `Summary:\n` +
                  `• ${result.deleted.chats} chats removed\n` +
                  `• Chat history: ${result.deleted.chat_history ? 'Deleted' : 'Not found'}\n` +
                  `• Subscription: ${result.deleted.subscription ? 'Removed' : 'Not found'}\n` +
                  `• Profile: ${result.deleted.user ? 'Deleted' : 'Not found'}`,
                  [
                    {
                      text: 'OK',
                      onPress: () => {
                        onSuccess?.(result);
                        resolve();
                      },
                    },
                  ]
                );
              } else {
                // Partial deletion
                const errorMessage =
                  result.errors?.join('\n') || 'Some data may not have been deleted.';
                
                Alert.alert(
                  '⚠️ Partial Deletion',
                  `Some data may not have been deleted:\n\n${errorMessage}\n\n` +
                  `Please contact support if this persists.`,
                  [
                    {
                      text: 'OK',
                      onPress: () => {
                        onError?.(new Error(errorMessage));
                        resolve();
                      },
                    },
                  ]
                );
              }
            } catch (error) {
              const err = error instanceof Error ? error : new Error(String(error));
              const userMessage = getDeleteAccountErrorMessage(err);
              
              Alert.alert(
                '❌ Deletion Failed',
                `Unable to delete account:\n\n${userMessage}\n\n` +
                `Please try again or contact support.`,
                [
                  {
                    text: 'OK',
                    onPress: () => {
                      onError?.(err);
                      reject(err);
                    },
                  },
                ]
              );
            }
          },
        },
      ],
      { cancelable: true }
    );
  });
}

// ============================================================================
// Example Usage
// ============================================================================

/**
 * Example: Complete deletion flow
 */
export async function exampleDeleteAccountFlow(
  walletAddress: string,
  message: string,
  signature: string
): Promise<void> {
  try {
    // Step 1: Get hashed user ID (if you don't already have it)
    console.log('Getting user hash...');
    const userId = await getUserHash(walletAddress, message, signature);
    console.log('User ID:', userId.substring(0, 16) + '...');

    // Step 2: Delete account with confirmation
    console.log('Deleting account...');
    const result = await deleteAccount(userId, { requireConfirmation: true });

    if (result.success) {
      console.log('✅ Account deleted successfully');
      console.log('Deleted:', result.deleted);
      
      // Step 3: Clear local app state
      // - Clear AsyncStorage
      // - Clear Redux/Zustand state
      // - Navigate to login screen
      // Example:
      // await AsyncStorage.clear();
      // store.dispatch(clearAllData());
      // navigation.reset({ index: 0, routes: [{ name: 'Login' }] });
    } else {
      console.warn('⚠️ Partial deletion:', result.errors);
      // Handle partial deletion
    }
  } catch (error) {
    console.error('❌ Deletion failed:', error);
    throw error;
  }
}

/**
 * Example: Using with React Native Alert
 */
export async function exampleWithReactNativeAlert(userId: string): Promise<void> {
  await deleteAccountWithConfirmation(
    userId,
    // onSuccess
    (result) => {
      console.log('Account deleted:', result);
      // Navigate to login, clear state, etc.
    },
    // onError
    (error) => {
      console.error('Deletion error:', error);
      // Show error to user, log for support, etc.
    },
    // onCancel
    () => {
      console.log('User cancelled deletion');
    }
  );
}

