## Chat Retrieval Guide

This document explains how to fetch chat history and individual chat transcripts from the Pryv TEE server and provides a ready-to-use TypeScript example.

## ⚠️ CRITICAL: User ID Requirements

**You MUST use the hashed user ID, not the raw wallet address.**

The server stores all user data (chats, history, user info) using a **hashed user ID**, not the raw wallet address. This is for security and consistency.

### Correct Flow:

1. **First**: Call `GET /user-hash` with wallet credentials to get the hashed user ID
2. **Then**: Use that hashed user ID for all subsequent API calls

### API Endpoints

- `GET /user-hash`
  - Query parameters: `walletAddress`, `message`, `signature`
  - Returns: `{ "userId": "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac" }`
  - **Call this FIRST** to get the hashed user ID

- `GET /chat-history`
  - Query parameters: `userId` (must be the **hashed** user ID from `/user-hash`)
  - Returns an array of chat summary objects (`id`, `title`, `createdAt`, `updatedAt`).
  - Responds with an empty array when the user has no stored history.

- `GET /chat`
  - Query parameters: `userId` (must be the **hashed** user ID), `chatId`
  - Returns the chat payload for the specified conversation (`messages`, `piiParameters`).

All routes are decorated with `proper_casings`, so camelCase query parameters are accepted even though the server works internally with snake_case.

### TypeScript Example (Complete Flow)

```ts
type ChatSummary = {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
};

type ChatMessage = {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  createdAt: number;
};

type ChatPayload = {
  messages: ChatMessage[];
  piiParameters: Record<string, string>;
};

type UserHashResponse = {
  userId: string;
};

const baseUrl = "https://your-secure-server.example.com";

/**
 * STEP 1: Get the hashed user ID from the wallet address
 * This MUST be called first before any chat operations
 */
async function getUserHash(
  walletAddress: string,
  message: string,
  signature: string
): Promise<string> {
  const url = new URL("/user-hash", baseUrl);
  url.searchParams.set("walletAddress", walletAddress);
  url.searchParams.set("message", message);
  url.searchParams.set("signature", signature);

  const res = await fetch(url.toString(), {
    method: "GET",
    headers: { "Content-Type": "application/json" },
  });

  if (!res.ok) {
    throw new Error(`Failed to get user hash (${res.status})`);
  }

  const data = (await res.json()) as UserHashResponse;
  return data.userId;
}

/**
 * STEP 2: Fetch chat history using the hashed user ID
 */
async function fetchChatHistory(userId: string): Promise<ChatSummary[]> {
  const url = new URL("/chat-history", baseUrl);
  url.searchParams.set("userId", userId);

  const res = await fetch(url.toString(), {
    method: "GET",
    headers: { "Content-Type": "application/json" },
  });

  if (!res.ok) {
    throw new Error(`Failed to load chat history (${res.status})`);
  }

  return res.json() as Promise<ChatSummary[]>;
}

/**
 * STEP 3: Fetch individual chat using the hashed user ID
 */
async function fetchChat(userId: string, chatId: string): Promise<ChatPayload> {
  const url = new URL("/chat", baseUrl);
  url.searchParams.set("userId", userId);
  url.searchParams.set("chatId", chatId);

  const res = await fetch(url.toString(), {
    method: "GET",
    headers: { "Content-Type": "application/json" },
  });

  if (!res.ok) {
    throw new Error(`Failed to load chat (${res.status})`);
  }

  return res.json() as Promise<ChatPayload>;
}

// Complete example showing the correct flow
(async () => {
  // User's wallet credentials
  const walletAddress = "0x817312E75736A5301e44BbD1A5d5377729890a18";
  const message = "Sign in to Pryv TEE";
  const signature = "0x..."; // From wallet signature
  
  // STEP 1: Get hashed user ID (REQUIRED!)
  const hashedUserId = await getUserHash(walletAddress, message, signature);
  console.log("Hashed User ID:", hashedUserId);
  // Example output: "b3364e1ca362ceb687d1dbec96363e201bb73a12c73ce8becaad98264f61e2ac"
  
  // STEP 2: Fetch chat history using hashed ID
  const history = await fetchChatHistory(hashedUserId);
  console.log(`Found ${history.length} chats`);
  
  // STEP 3: Fetch individual chats
  if (history.length) {
    const chat = await fetchChat(hashedUserId, history[0].id);
    console.log(`First chat has ${chat.messages.length} messages`);
    console.log(chat.messages[0]);
  }
})();
```

### Common Mistakes to Avoid

❌ **WRONG**: Using raw wallet address directly
```ts
// This will return empty array - chats stored under hashed ID!
const history = await fetchChatHistory("0x817312E75736A5301e44BbD1A5d5377729890a18");
```

✅ **CORRECT**: Get hashed ID first, then use it
```ts
const hashedId = await getUserHash(walletAddress, message, signature);
const history = await fetchChatHistory(hashedId);
```

### Implementation Checklist

- [ ] Call `/user-hash` endpoint to get hashed user ID
- [ ] Store the hashed user ID (not the wallet address) for subsequent requests
- [ ] Use the hashed user ID for all `/chat-history` and `/chat` calls
- [ ] Handle empty array response (new users have no chats)
- [ ] Implement proper error handling for network failures

Replace `baseUrl` with your enclave's public URL and supply the wallet credentials for signature verification.

