# Frontend Chat Connection Issue - DIAGNOSIS & FIX

## 🔍 Issue Discovered

The frontend cannot retrieve chats because it's likely using the **raw wallet address** instead of the **hashed user ID**.

## 📊 Findings

### Test Case: Wallet `0x817312E75736A5301e44BbD1A5d5377729890a18`

When querying with different user IDs:

| User ID Type | Query Result | Chat Count |
|-------------|--------------|------------|
| Raw wallet `0x817312...` | ❌ Empty | 0 chats |
| Hashed ID `b3364e1c...` | ✅ Success | **18 chats** |

### What We Found in IPFS

The diagnostic script revealed:

```
✅ PNT_CHATS_GROUP_ID: 100 chat files stored
✅ PNT_CHAT_HISTORIES_GROUP_ID: 30 history files stored
✅ User data IS stored, but ONLY under hashed user IDs
```

**All user data (chats, history, user info) is stored using hashed user IDs, NOT raw wallet addresses.**

## 🐛 Root Cause

The server architecture uses a hashed user ID for all storage operations:

```python
# How the server hashes wallet addresses
hashed_user_id = salt_wallet_address(wallet_address)
# "0x817312..." -> "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

This hashed ID is what's used as the `user_id` keyvalue in IPFS for all storage groups.

## ✅ Solution

The frontend MUST follow this 3-step flow:

### Step 1: Get Hashed User ID
```typescript
const hashedUserId = await getUserHash(walletAddress, message, signature);
// Returns: "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
```

### Step 2: Fetch Chat History with Hashed ID
```typescript
const history = await fetchChatHistory(hashedUserId);
// Now returns: Array of 18 chats ✅
```

### Step 3: Fetch Individual Chats with Hashed ID
```typescript
const chat = await fetchChat(hashedUserId, chatId);
// Returns the full chat ✅
```

## 🔧 What Needs to Change in Frontend

### Current (Broken) Flow
```typescript
// ❌ WRONG - This returns empty array
const walletAddress = "0x817312E75736A5301e44BbD1A5d5377729890a18";
const history = await fetchChatHistory(walletAddress);
// Result: [] (empty - chats not stored under raw wallet!)
```

### Correct Flow
```typescript
// ✅ CORRECT
const walletAddress = "0x817312E75736A5301e44BbD1A5d5377729890a18";

// 1. Get hashed user ID first
const hashedUserId = await getUserHash(walletAddress, message, signature);

// 2. Use hashed ID for all subsequent requests
const history = await fetchChatHistory(hashedUserId);
// Result: [{id: "...", title: "Moon's Diameter"}, ...] (18 chats!)
```

## 📝 Implementation Checklist

- [ ] **Add `/user-hash` endpoint call** before any chat operations
- [ ] **Store the hashed user ID** (not wallet address) in frontend state
- [ ] **Update all chat API calls** to use hashed user ID
- [ ] **Update localStorage/sessionStorage** to store hashed ID
- [ ] **Test with existing user** to verify 18 chats appear
- [ ] **Test with new user** to verify empty state handling

## 🔍 How to Verify It's Working

### Before Fix (Current State)
```bash
GET /chat-history?userId=0x817312E75736A5301e44BbD1A5d5377729890a18
Response: []  # Empty - wrong user ID format
```

### After Fix (Expected)
```bash
# Step 1
GET /user-hash?walletAddress=0x817312E75736A5301e44BbD1A5d5377729890a18&message=...&signature=...
Response: { "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac" }

# Step 2
GET /chat-history?userId=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac
Response: [
  { "id": "2a2de5a8-dd63-4446-a4e2-830b1d3e5b2a", "title": "Moon's Diameter", ... },
  { "id": "4f2a12f8-7f1a-4dda-bc67-4d45ac8aaefb", "title": "Moon Weather Inquiry", ... },
  ... 16 more chats
]  # 18 chats total ✅
```

## 📚 Reference

See `chat-retrieval-guide.md` for complete TypeScript implementation examples.

## 🎯 Expected Outcome

After implementing this fix:
- ✅ User `0x817312E75736A5301e44BbD1A5d5377729890a18` will see their 18 existing chats
- ✅ All chat operations will work correctly
- ✅ Chat history will load properly
- ✅ Individual chat retrieval will work

## 🔊 Server Logging

We've added extensive logging that will now show:

```
📚 GET /chat-history called for user_id=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac
📁 get_chat_history_file: Found 1 files for user_id=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac
📚 get_chat_history: Found 18 chats for user_id=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac
📚 GET /chat-history returning 18 chats for user_id=b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac
```

Check `server.log` to see if the frontend is sending the correct hashed user ID.

