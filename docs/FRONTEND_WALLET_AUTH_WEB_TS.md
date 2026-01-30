# Web App (TypeScript): Wallet Auth Integration (Standalone)

This guide is self-contained for teams who do not have access to the backend repo.
It explains how to authenticate Pryv TEE API calls using a wallet signature.

## Base URL

Replace `BASE_URL` with your deployment, for example:

```
https://api.pryv.ai
```

If your API is mounted under a prefix (e.g. `/api/tee`), include it in `BASE_URL`.

## What the backend expects

Each protected request must include a wallet-signed message with this exact format:

```
Pryv TEE | action=<expected_action> | nonce=<uuid> | ts=<iso8601>
```

- `nonce` must be unique per request (UUID v4).
- `ts` must be within ~5 minutes of server time.
- The **exact string** must be signed with `personal_sign`.

## Expected actions by endpoint

- `POST /prompt` → `action=prompt`
- `GET /chat-history` → `action=chat_history_read`
- `GET /chat` → `action=chat_read`
- `DELETE /chat` → `action=chat_delete`
- `DELETE /chat-history` → `action=chat_history_delete`

## Full web TypeScript example

This includes:
- wallet connect
- signing
- getting the hashed user ID
- `/prompt`
- `/chat-history`

```ts
const BASE_URL = "https://api.pryv.ai";

type WalletProvider = {
  request: (args: { method: string; params?: unknown[] }) => Promise<unknown>;
};

declare global {
  interface Window {
    ethereum?: WalletProvider;
  }
}

async function getWalletAddress(): Promise<string> {
  if (!window.ethereum) {
    throw new Error("No wallet provider found");
  }
  const accounts = (await window.ethereum.request({
    method: "eth_requestAccounts"
  })) as string[];
  if (!accounts?.length) {
    throw new Error("No wallet accounts available");
  }
  return accounts[0];
}

function buildAuthMessage(action: string): string {
  const nonce = crypto.randomUUID();
  const ts = new Date().toISOString();
  return `Pryv TEE | action=${action} | nonce=${nonce} | ts=${ts}`;
}

async function personalSign(message: string, walletAddress: string): Promise<string> {
  if (!window.ethereum) {
    throw new Error("No wallet provider found");
  }
  const signature = (await window.ethereum.request({
    method: "personal_sign",
    params: [message, walletAddress]
  })) as string;
  return signature;
}

async function signAuthMessage(
  walletAddress: string,
  action: string
): Promise<{ authMessage: string; signature: string }> {
  const authMessage = buildAuthMessage(action);
  const signature = await personalSign(authMessage, walletAddress);
  return { authMessage, signature };
}

async function getUserHash(
  walletAddress: string,
  authMessage: string,
  signature: string
): Promise<string> {
  const url = new URL("/user-hash", BASE_URL);
  url.searchParams.set("walletAddress", walletAddress);
  url.searchParams.set("message", authMessage);
  url.searchParams.set("signature", signature);
  const res = await fetch(url.toString(), { method: "GET" });
  if (!res.ok) {
    throw new Error(`user-hash failed (${res.status})`);
  }
  const data = (await res.json()) as { userId: string };
  return data.userId;
}

async function sendPrompt(params: {
  walletAddress: string;
  userId: string;
  chatId: string;
  modelId: string;
  content: string;
}) {
  const { walletAddress, userId, chatId, modelId, content } = params;
  const { authMessage, signature } = await signAuthMessage(walletAddress, "prompt");

  const res = await fetch(new URL("/prompt", BASE_URL).toString(), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      walletAddress,
      authMessage,
      signature,
      userId,
      chatId,
      modelId,
      message: {
        id: crypto.randomUUID(),
        content,
        role: "user",
        createdAt: Date.now()
      }
    })
  });

  if (!res.ok) {
    const body = await res.text();
    throw new Error(`prompt failed (${res.status}): ${body}`);
  }
  return res.json();
}

async function fetchChatHistory(params: { walletAddress: string; userId: string }) {
  const { walletAddress, userId } = params;
  const { authMessage, signature } = await signAuthMessage(
    walletAddress,
    "chat_history_read"
  );

  const url = new URL("/chat-history", BASE_URL);
  url.searchParams.set("userId", userId);
  url.searchParams.set("walletAddress", walletAddress);
  // IMPORTANT: backend reads auth message from "message" query param for GET
  url.searchParams.set("message", authMessage);
  url.searchParams.set("signature", signature);

  const res = await fetch(url.toString(), { method: "GET" });
  if (!res.ok) {
    throw new Error(`chat-history failed (${res.status})`);
  }
  return res.json();
}

// Example usage
async function exampleFlow() {
  const walletAddress = await getWalletAddress();

  // 1) Get hashed user ID using wallet auth
  const userHashAuth = await signAuthMessage(walletAddress, "user_read");
  const userId = await getUserHash(walletAddress, userHashAuth.authMessage, userHashAuth.signature);

  // 2) Send a prompt
  const promptResult = await sendPrompt({
    walletAddress,
    userId,
    chatId: crypto.randomUUID(),
    modelId: "gpt-5.2",
    content: "Hello"
  });
  console.log(promptResult);

  // 3) Read chat history
  const history = await fetchChatHistory({ walletAddress, userId });
  console.log(history);
}
```

## Notes

- Always generate a **fresh** auth message and signature per request.
- If `action` is wrong, `ts` is expired, or `nonce` is reused, the server returns 403.
- Prefer using the **hashed user ID** from `/user-hash`.
