# Sign-in in a React Native app

For custom mobile clients that sign in with a wallet. Requests, actions and helpers are the same as on the web: read the [client guide](FRONTEND_ACCOUNT_GUIDE.md) first. This page adds what differs on a phone, and how Pryv's own app signs in.

## With a wallet

1. Connect the wallet and get its address.
2. Sign the text for `user_hash` and call `GET /user-hash`.
3. Keep only the returned account id, per address. Forget it when the wallet is disconnected or changed.
4. Sign a new text for every later request.

Three things are different from a browser:

- **No `crypto.randomUUID` and no `crypto.subtle`.** Use `expo-crypto`:

  ```ts
  import { CryptoDigestAlgorithm, digestStringAsync, randomUUID } from 'expo-crypto'

  const nonce = randomUUID()
  const bodyHash = await digestStringAsync(CryptoDigestAlgorithm.SHA256, body) // hex, as the server expects
  ```

- **Requests at once.** Several screens may ask for the account id at start. Share one running request between them, so that the user sees one signature prompt.
- **Local servers.** A phone cannot reach `127.0.0.1` of your computer. Start the local server with `--host 0.0.0.0` and use the address it prints. iOS and Android block plain HTTP in release builds.

## With Clerk

Pryv's own app signs in with Clerk. The server accepts that when `CLERK_ISSUER` and `CLERK_JWT_PUBLIC_KEY` are set.

- The app makes a key pair on the device and enrols its address in the user's Clerk metadata, which the session token carries as `pryv_dk`.
- It signs the same text as a wallet with that key. The signature field holds two parts, joined by a dot: `0x<65-byte device signature>.<Clerk session token>`.
- The wallet address of the account is derived from the Clerk instance and the user (`account_address` in `clerk_auth.py`). It has no private key.
- A token without an enrolled device key opens nothing, and neither does a device signature without a valid token.
- Send it in headers only. A token must not end up in an address.

A Clerk account and a wallet account of the same person are two accounts. Nothing links them.

## If something fails

`TypeError: Network request failed` is not about sign-in: check the server's address, DNS and certificate.

```bash
curl -I https://api.example.com/health/presidio
```

An HTTP answer with a `code` is: see [the list of reasons](FRONTEND_ACCOUNT_GUIDE.md#if-something-fails).
