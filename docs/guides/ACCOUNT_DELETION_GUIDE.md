# Account Deletion Guide - React Native & TypeScript

> **Audience**: React Native and TypeScript developers  
> **Last Updated**: December 2025

This guide provides complete examples for deleting user accounts and all associated data from the Pryv TEE app using the `DELETE /account` endpoint.

---

## 📋 Table of Contents

1. [Overview](#overview)
2. [TypeScript Types](#typescript-types)
3. [React Native Example](#react-native-example)
4. [Error Handling](#error-handling)
5. [Complete Component Example](#complete-component-example)
6. [Best Practices](#best-practices)

---

## Overview

The account deletion endpoint permanently removes:
- ✅ All chat messages and conversations
- ✅ Chat history
- ✅ User subscription records (Stripe/Apple)
- ✅ User profile/account data
- ✅ All cached data

**⚠️ WARNING**: This action is **irreversible**. Once deleted, all user data cannot be recovered.

### API Endpoint

```
DELETE /account
Content-Type: application/json
```

### Request Body

```typescript
{
  userId: string;           // Required: Hashed user ID (from /user-hash)
  confirm?: string;         // Optional: Set to "DELETE" for safety confirmation
}
```

### Response

```typescript
{
  success: boolean;
  message: string;
  deleted: {
    chats: number;          // Number of chats deleted
    chat_history: boolean;  // Whether history was deleted
    subscription: boolean;  // Whether subscription was deleted
    user: boolean;          // Whether user profile was deleted
  };
  errors?: string[];       // Any errors that occurred (if success is false)
}
```

---

## TypeScript Types

```typescript
/**
 * Request payload for account deletion
 */
export interface DeleteAccountRequest {
  userId: string;
  confirm?: string;
}

/**
 * Response from account deletion endpoint
 */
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

/**
 * Error response from the API
 */
export interface DeleteAccountError {
  error: string;
  details?: string;
  hint?: string;
}
```

---

## React Native Example

### Basic Implementation

```typescript
import { Alert } from 'react-native';

const API_BASE_URL = 'https://api.example.com'; // Replace with your server URL

/**
 * Delete user account and all associated data
 * 
 * @param userId - Hashed user ID (from /user-hash endpoint)
 * @param requireConfirmation - If true, requires confirm: "DELETE" in request
 * @returns Promise with deletion result
 */
export async function deleteUserAccount(
  userId: string,
  requireConfirmation: boolean = true
): Promise<DeleteAccountResponse> {
  try {
    const requestBody: DeleteAccountRequest = {
      userId,
    };

    // Add confirmation if required
    if (requireConfirmation) {
      requestBody.confirm = 'DELETE';
    }

    const response = await fetch(`${API_BASE_URL}/account`, {
      method: 'DELETE',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(requestBody),
    });

    const data = await response.json();

    if (!response.ok) {
      // Handle error responses
      const error: DeleteAccountError = data;
      throw new Error(error.error || `Failed to delete account: ${response.status}`);
    }

    return data as DeleteAccountResponse;
  } catch (error) {
    console.error('Account deletion error:', error);
    throw error;
  }
}
```

### Usage with User Confirmation

```typescript
import { Alert } from 'react-native';

/**
 * Delete account with user confirmation dialog
 */
export async function deleteAccountWithConfirmation(
  userId: string
): Promise<void> {
  return new Promise((resolve, reject) => {
    Alert.alert(
      'Delete Account',
      'Are you sure you want to delete your account? This action cannot be undone and will permanently delete:\n\n' +
      '• All your chat messages\n' +
      '• Your chat history\n' +
      '• Your subscription\n' +
      '• Your profile data',
      [
        {
          text: 'Cancel',
          style: 'cancel',
          onPress: () => reject(new Error('User cancelled')),
        },
        {
          text: 'Delete',
          style: 'destructive',
          onPress: async () => {
            try {
              const result = await deleteUserAccount(userId, true);
              
              if (result.success) {
                Alert.alert(
                  'Account Deleted',
                  `Your account has been successfully deleted.\n\n` +
                  `Deleted:\n` +
                  `• ${result.deleted.chats} chats\n` +
                  `• Chat history: ${result.deleted.chat_history ? 'Yes' : 'No'}\n` +
                  `• Subscription: ${result.deleted.subscription ? 'Yes' : 'No'}\n` +
                  `• User profile: ${result.deleted.user ? 'Yes' : 'No'}`,
                  [{ text: 'OK', onPress: () => resolve() }]
                );
              } else {
                Alert.alert(
                  'Deletion Incomplete',
                  `Some data may not have been deleted:\n\n${result.errors?.join('\n') || 'Unknown error'}`,
                  [{ text: 'OK' }]
                );
                reject(new Error('Partial deletion'));
              }
            } catch (error) {
              Alert.alert(
                'Deletion Failed',
                error instanceof Error ? error.message : 'Failed to delete account. Please try again.',
                [{ text: 'OK' }]
              );
              reject(error);
            }
          },
        },
      ],
      { cancelable: true }
    );
  });
}
```

---

## Error Handling

### Comprehensive Error Handler

```typescript
/**
 * Handle account deletion errors with user-friendly messages
 */
export function handleDeleteAccountError(error: unknown): string {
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

    // Default error message
    return error.message || 'An unexpected error occurred. Please try again.';
  }

  return 'An unexpected error occurred. Please try again.';
}
```

### Usage with Error Handling

```typescript
export async function safeDeleteAccount(userId: string): Promise<boolean> {
  try {
    const result = await deleteUserAccount(userId, true);
    
    if (result.success) {
      return true;
    } else {
      console.warn('Partial deletion:', result.errors);
      // You might want to retry or notify the user
      return false;
    }
  } catch (error) {
    const userMessage = handleDeleteAccountError(error);
    Alert.alert('Error', userMessage);
    return false;
  }
}
```

---

## Complete Component Example

### React Native Component with Hook

```typescript
import React, { useState } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
  Alert,
  ActivityIndicator,
} from 'react-native';
import { deleteUserAccount, DeleteAccountResponse } from './api/accountDeletion';

interface DeleteAccountButtonProps {
  userId: string;
  onAccountDeleted?: () => void;
}

export const DeleteAccountButton: React.FC<DeleteAccountButtonProps> = ({
  userId,
  onAccountDeleted,
}) => {
  const [isDeleting, setIsDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleDelete = () => {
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
            setError(null);

            try {
              const result: DeleteAccountResponse = await deleteUserAccount(
                userId,
                true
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
                        // Navigate to login or clear app state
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
              const errorMessage =
                err instanceof Error ? err.message : 'Failed to delete account';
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
    <View style={styles.container}>
      <TouchableOpacity
        style={[styles.button, isDeleting && styles.buttonDisabled]}
        onPress={handleDelete}
        disabled={isDeleting}
      >
        {isDeleting ? (
          <ActivityIndicator color="#fff" />
        ) : (
          <Text style={styles.buttonText}>Delete My Account</Text>
        )}
      </TouchableOpacity>

      {error && (
        <Text style={styles.errorText}>{error}</Text>
      )}

      <Text style={styles.warningText}>
        ⚠️ This action is permanent and cannot be undone.
      </Text>
    </View>
  );
};

const styles = StyleSheet.create({
  container: {
    padding: 20,
  },
  button: {
    backgroundColor: '#dc3545',
    padding: 15,
    borderRadius: 8,
    alignItems: 'center',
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
  },
  warningText: {
    color: '#666',
    marginTop: 10,
    fontSize: 12,
    textAlign: 'center',
    fontStyle: 'italic',
  },
});
```

### Usage in Settings Screen

```typescript
import React from 'react';
import { View, StyleSheet } from 'react-native';
import { DeleteAccountButton } from '../components/DeleteAccountButton';
import { useAuth } from '../hooks/useAuth';

export const SettingsScreen: React.FC = () => {
  const { userId, logout } = useAuth();

  const handleAccountDeleted = () => {
    // Clear app state, navigate to login, etc.
    logout();
    // Navigate to login screen
    // navigation.navigate('Login');
  };

  return (
    <View style={styles.container}>
      {/* Other settings... */}
      
      <View style={styles.dangerZone}>
        <DeleteAccountButton
          userId={userId}
          onAccountDeleted={handleAccountDeleted}
        />
      </View>
    </View>
  );
};

const styles = StyleSheet.create({
  container: {
    flex: 1,
    padding: 20,
  },
  dangerZone: {
    marginTop: 40,
    padding: 20,
    borderTopWidth: 1,
    borderTopColor: '#eee',
  },
});
```

---

## Getting the User ID

### If you need to get the hashed user ID first:

```typescript
/**
 * Get hashed user ID from wallet address
 * Call this first if you only have the raw wallet address
 */
export async function getUserHash(
  walletAddress: string,
  message: string,
  signature: string
): Promise<string> {
  try {
    const response = await fetch(
      `${API_BASE_URL}/user-hash?walletAddress=${encodeURIComponent(walletAddress)}&message=${encodeURIComponent(message)}&signature=${encodeURIComponent(signature)}`,
      {
        method: 'GET',
        headers: {
          'Content-Type': 'application/json',
        },
      }
    );

    if (!response.ok) {
      throw new Error(`Failed to get user hash: ${response.status}`);
    }

    const data = await response.json();
    return data.userId;
  } catch (error) {
    console.error('Error getting user hash:', error);
    throw error;
  }
}

// Usage:
// const hashedUserId = await getUserHash(walletAddress, message, signature);
// await deleteUserAccount(hashedUserId);
```

---

## Best Practices

### 1. **Always Require Confirmation**
```typescript
// ✅ Good: Require explicit confirmation
await deleteUserAccount(userId, true); // confirm: "DELETE"

// ❌ Bad: No confirmation
await deleteUserAccount(userId, false);
```

### 2. **Show Clear Warnings**
Always inform users about what will be deleted before they confirm.

### 3. **Handle Partial Failures**
The API may return `success: false` with errors. Handle these cases gracefully:

```typescript
if (!result.success && result.errors) {
  // Log errors for debugging
  console.error('Partial deletion errors:', result.errors);
  
  // Inform user and potentially retry
  Alert.alert(
    'Some data may not have been deleted',
    'Please contact support if this persists.'
  );
}
```

### 4. **Clear App State After Deletion**
After successful deletion, clear all local app state:

```typescript
const handleAccountDeleted = async () => {
  // Clear local storage
  await AsyncStorage.clear();
  
  // Clear Redux/Zustand state
  store.dispatch(clearAllData());
  
  // Navigate to login
  navigation.reset({
    index: 0,
    routes: [{ name: 'Login' }],
  });
};
```

### 5. **Network Error Handling**
Always handle network errors gracefully:

```typescript
try {
  await deleteUserAccount(userId);
} catch (error) {
  if (error instanceof TypeError && error.message.includes('fetch')) {
    // Network error
    Alert.alert('No Internet', 'Please check your connection and try again.');
  } else {
    // Other errors
    Alert.alert('Error', 'Failed to delete account. Please try again.');
  }
}
```

### 6. **Logging for Support**
Log deletion attempts (without sensitive data) for support purposes:

```typescript
const result = await deleteUserAccount(userId);
if (!result.success) {
  // Log for support (without user ID)
  analytics.logEvent('account_deletion_partial', {
    chats_deleted: result.deleted.chats,
    has_errors: result.errors?.length > 0,
  });
}
```

---

## Complete API Service Example

```typescript
// api/accountService.ts

const API_BASE_URL = 'https://api.example.com';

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

/**
 * Delete user account and all associated data
 */
export async function deleteAccount(
  userId: string,
  options: { requireConfirmation?: boolean } = {}
): Promise<DeleteAccountResponse> {
  const { requireConfirmation = true } = options;

  const body: DeleteAccountRequest = {
    userId,
  };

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
      throw new Error(error.error || `HTTP ${response.status}`);
    }

    return data as DeleteAccountResponse;
  } catch (error) {
    if (error instanceof TypeError) {
      throw new Error('Network error. Please check your internet connection.');
    }
    throw error;
  }
}

/**
 * Get hashed user ID from wallet credentials
 */
export async function getUserHash(
  walletAddress: string,
  message: string,
  signature: string
): Promise<string> {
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
    throw new Error(`Failed to get user hash: ${response.status}`);
  }

  const data = await response.json();
  return data.userId;
}
```

---

## Testing

### Example Test Cases

```typescript
// __tests__/accountDeletion.test.ts

import { deleteAccount } from '../api/accountService';

describe('Account Deletion', () => {
  const mockUserId = 'test-user-id-123';

  it('should delete account successfully', async () => {
    // Mock fetch
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        success: true,
        message: 'Account deleted',
        deleted: {
          chats: 5,
          chat_history: true,
          subscription: true,
          user: true,
        },
      }),
    });

    const result = await deleteAccount(mockUserId);

    expect(result.success).toBe(true);
    expect(result.deleted.chats).toBe(5);
  });

  it('should handle network errors', async () => {
    global.fetch = jest.fn().mockRejectedValue(new TypeError('Network error'));

    await expect(deleteAccount(mockUserId)).rejects.toThrow('Network error');
  });

  it('should handle server errors', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({
        error: 'Internal server error',
      }),
    });

    await expect(deleteAccount(mockUserId)).rejects.toThrow();
  });
});
```

---

## Summary

1. **Always use the hashed user ID** (from `/user-hash`), not the raw wallet address
2. **Require user confirmation** before deletion
3. **Handle errors gracefully** with user-friendly messages
4. **Clear app state** after successful deletion
5. **Log partial failures** for support purposes

For questions or issues, refer to the main [API overview](../PRYV_TEE_API.md)
or the public support policy.
