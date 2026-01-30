# Mobile App: Wallet Auth Integration (Standalone)

This guide is self-contained for teams who do not have access to the backend repo.
It explains how to authenticate Pryv TEE API calls using a wallet signature.

## Base URL

Replace `BASE_URL` with your deployment, for example:

```
https://api.pryv.ai
```

If your API is mounted under a prefix (e.g. `/api/tee`), include it in `BASE_URL`.

## What the backend expects

Each protected request must include a signed message:

```
Pryv TEE | action=<expected_action> | nonce=<uuid> | ts=<iso8601>
```

- `nonce` must be unique per request.
- `ts` must be recent (within ~5 minutes of server time).
- The **exact string** must be signed with `personal_sign`.

## Expected actions by endpoint

- `POST /prompt` → `action=prompt`
- `GET /chat-history` → `action=chat_history_read`
- `GET /chat` → `action=chat_read`
- `DELETE /chat` → `action=chat_delete`
- `DELETE /chat-history` → `action=chat_history_delete`

## iOS (Swift) full example

```swift
import Foundation

let BASE_URL = "https://api.pryv.ai"

func buildAuthMessage(action: String) -> String {
    let nonce = UUID().uuidString.lowercased()
    let ts = ISO8601DateFormatter().string(from: Date())
    return "Pryv TEE | action=\(action) | nonce=\(nonce) | ts=\(ts)"
}

// You must implement personalSign via WalletConnect or your wallet SDK.
func personalSign(message: String, walletAddress: String) async throws -> String {
    // Return the hex signature (0x...)
    throw NSError(domain: "NotImplemented", code: 1)
}

func signAuthMessage(walletAddress: String, action: String) async throws -> (String, String) {
    let authMessage = buildAuthMessage(action: action)
    let signature = try await personalSign(message: authMessage, walletAddress: walletAddress)
    return (authMessage, signature)
}

func getUserHash(walletAddress: String, authMessage: String, signature: String) async throws -> String {
    var components = URLComponents(string: BASE_URL + "/user-hash")!
    components.queryItems = [
        URLQueryItem(name: "walletAddress", value: walletAddress),
        URLQueryItem(name: "message", value: authMessage),
        URLQueryItem(name: "signature", value: signature)
    ]
    let url = components.url!
    let (data, response) = try await URLSession.shared.data(from: url)
    guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
        throw NSError(domain: "user-hash failed", code: 1)
    }
    let decoded = try JSONDecoder().decode([String: String].self, from: data)
    return decoded["userId"] ?? ""
}

func sendPrompt(
    walletAddress: String,
    userId: String,
    chatId: String,
    modelId: String,
    content: String
) async throws {
    let (authMessage, signature) = try await signAuthMessage(walletAddress: walletAddress, action: "prompt")
    let payload: [String: Any] = [
        "walletAddress": walletAddress,
        "authMessage": authMessage,
        "signature": signature,
        "userId": userId,
        "chatId": chatId,
        "modelId": modelId,
        "message": [
            "id": UUID().uuidString.lowercased(),
            "content": content,
            "role": "user",
            "createdAt": Int(Date().timeIntervalSince1970 * 1000)
        ]
    ]

    let url = URL(string: BASE_URL + "/prompt")!
    var request = URLRequest(url: url)
    request.httpMethod = "POST"
    request.addValue("application/json", forHTTPHeaderField: "Content-Type")
    request.httpBody = try JSONSerialization.data(withJSONObject: payload)
    let (_, response) = try await URLSession.shared.data(for: request)
    guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
        throw NSError(domain: "prompt failed", code: 1)
    }
}

func fetchChatHistory(walletAddress: String, userId: String) async throws {
    let (authMessage, signature) = try await signAuthMessage(
        walletAddress: walletAddress,
        action: "chat_history_read"
    )
    var components = URLComponents(string: BASE_URL + "/chat-history")!
    components.queryItems = [
        URLQueryItem(name: "userId", value: userId),
        URLQueryItem(name: "walletAddress", value: walletAddress),
        // IMPORTANT: backend reads auth message from "message" query param for GET
        URLQueryItem(name: "message", value: authMessage),
        URLQueryItem(name: "signature", value: signature)
    ]
    let url = components.url!
    let (_, response) = try await URLSession.shared.data(from: url)
    guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
        throw NSError(domain: "chat-history failed", code: 1)
    }
}
```

## Android (Kotlin) full example

```kotlin
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.time.Instant
import java.util.UUID
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject

const val BASE_URL = "https://api.pryv.ai"

fun buildAuthMessage(action: String): String {
    val nonce = UUID.randomUUID().toString().lowercase()
    val ts = Instant.now().toString()
    return "Pryv TEE | action=$action | nonce=$nonce | ts=$ts"
}

// Implement personalSign via WalletConnect or your wallet SDK.
suspend fun personalSign(message: String, walletAddress: String): String {
    // Return the hex signature (0x...)
    throw NotImplementedError()
}

suspend fun signAuthMessage(walletAddress: String, action: String): Pair<String, String> {
    val authMessage = buildAuthMessage(action)
    val signature = personalSign(authMessage, walletAddress)
    return Pair(authMessage, signature)
}

suspend fun getUserHash(walletAddress: String, authMessage: String, signature: String): String {
    val url =
        "$BASE_URL/user-hash" +
            "?walletAddress=${URLEncoder.encode(walletAddress, StandardCharsets.UTF_8)}" +
            "&message=${URLEncoder.encode(authMessage, StandardCharsets.UTF_8)}" +
            "&signature=${URLEncoder.encode(signature, StandardCharsets.UTF_8)}"
    val client = OkHttpClient()
    val req = Request.Builder().url(url).get().build()
    client.newCall(req).execute().use { res ->
        if (!res.isSuccessful) error("user-hash failed: ${res.code}")
        val obj = JSONObject(res.body?.string().orEmpty())
        return obj.getString("userId")
    }
}

suspend fun sendPrompt(
    walletAddress: String,
    userId: String,
    chatId: String,
    modelId: String,
    content: String
) {
    val (authMessage, signature) = signAuthMessage(walletAddress, "prompt")
    val payload = JSONObject().apply {
        put("walletAddress", walletAddress)
        put("authMessage", authMessage)
        put("signature", signature)
        put("userId", userId)
        put("chatId", chatId)
        put("modelId", modelId)
        put("message", JSONObject().apply {
            put("id", UUID.randomUUID().toString().lowercase())
            put("content", content)
            put("role", "user")
            put("createdAt", System.currentTimeMillis())
        })
    }
    val body = payload.toString().toRequestBody("application/json".toMediaType())
    val req = Request.Builder().url("$BASE_URL/prompt").post(body).build()
    OkHttpClient().newCall(req).execute().use { res ->
        if (!res.isSuccessful) error("prompt failed: ${res.code}")
    }
}

suspend fun fetchChatHistory(walletAddress: String, userId: String) {
    val (authMessage, signature) = signAuthMessage(walletAddress, "chat_history_read")
    val url =
        "$BASE_URL/chat-history" +
            "?userId=${URLEncoder.encode(userId, StandardCharsets.UTF_8)}" +
            "&walletAddress=${URLEncoder.encode(walletAddress, StandardCharsets.UTF_8)}" +
            // IMPORTANT: backend reads auth message from "message" query param for GET
            "&message=${URLEncoder.encode(authMessage, StandardCharsets.UTF_8)}" +
            "&signature=${URLEncoder.encode(signature, StandardCharsets.UTF_8)}"
    val req = Request.Builder().url(url).get().build()
    OkHttpClient().newCall(req).execute().use { res ->
        if (!res.isSuccessful) error("chat-history failed: ${res.code}")
    }
}
```

## Notes

- Always generate a **fresh** auth message and signature per request.
- If `action` is wrong, `ts` is expired, or `nonce` is reused, the server returns 403.
- Prefer using the **hashed user ID** from `/user-hash`.
