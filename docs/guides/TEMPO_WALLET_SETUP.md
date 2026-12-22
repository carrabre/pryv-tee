# Using a Tempo wallet

A Tempo wallet works like any other EVM wallet: it signs the text that Pryv expects with `personal_sign`. The server needs nothing special. This page only connects such a wallet to the helpers of the [client guide](FRONTEND_ACCOUNT_GUIDE.md#helpers).

It assumes that the wallet offers an EIP-1193 provider, such as `window.ethereum`. If Tempo's SDK gives you its own object, replace `findProvider` and keep the rest.

```ts
type Provider = { request(args: { method: string; params?: unknown[] }): Promise<unknown> }

export function findProvider(): Provider {
  const provider = (globalThis as { ethereum?: Provider }).ethereum
  if (!provider) throw new Error('No wallet found')
  return provider
}

/** Connects the wallet and returns the session that the helpers of the client guide take. */
export async function connectTempoWallet(api: string, provider = findProvider()): Promise<Session> {
  const [address] = (await provider.request({ method: 'eth_requestAccounts' })) as string[]
  if (!/^0x[a-fA-F0-9]{40}$/.test(address ?? '')) throw new Error('The wallet returned no account')
  const walletAddress = address.toLowerCase()
  return {
    api,
    walletAddress,
    signMessage: async (message) => {
      const signature = await provider.request({ method: 'personal_sign', params: [message, walletAddress] })
      if (typeof signature !== 'string' || !signature.startsWith('0x')) throw new Error('The wallet returned no signature')
      return signature
    },
  }
}
```

Then sign in as on that page:

```ts
export async function signIn(api: string) {
  const session = await connectTempoWallet(api)
  const userId = await fetchUserId(session)
  return { session, userId, user: await fetchUser(session, userId) }
}
```

- **Smart accounts.** If the wallet is a contract, its signature is checked on the chain, so the server needs `RPC_URL` for that chain. A contract that is not deployed yet cannot sign in.
- **Account changes.** Listen to `accountsChanged` and forget the account id, plan and chats of the old address.
- **Payments.** This is only about sign-in. Paying with Tempo goes through the [payment gateway](../MPP_README.md), where it is switched off.
