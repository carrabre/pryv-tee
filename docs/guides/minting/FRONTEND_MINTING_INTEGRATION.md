# Frontend Minting Integration Guide

This guide explains how to integrate the minting system into your frontend to display NFTs and PRYV token balances to users.

## Overview

After users subscribe, they automatically receive:
- **Tier-specific ERC-1155 NFT** (membership badge)
- **PRYV ERC-20 tokens** (reward tokens)

The frontend can display these awards by:
1. Querying award history from the TEE server
2. Reading on-chain balances directly from the blockchain
3. Showing transaction links for transparency

---

## Network Configuration

### AppChain Details

```typescript
export const APPCHAIN_CONFIG = {
  chainId: 466,
  chainName: 'AppChain',
  nativeCurrency: {
    name: 'Ether',
    symbol: 'ETH',
    decimals: 18
  },
  rpcUrls: ['https://rpc.appchain.xyz/http'],
  blockExplorerUrls: ['https://explorer.appchain.xyz']
}

export const CONTRACTS = {
  basicNFT: '0x0bA88b31aEE2E095860F6dDE8f5194E3b46f7C1C',
  proNFT: '0x5731bcEbe283f61e03B21B58782c9dC6b20F679d',
  pryvToken: '0x48E4eb35b0fD57eecb2fd31Fa42D428957614C45',
  
  // Token IDs
  basicTokenId: '0',
  proTokenId: '1'
}
```

---

## Method 1: Query Award History (Server-Side)

### Endpoint: `GET /mint/award-status/{walletAddress}`

This queries the TEE server for minting award records stored on Pinata/IPFS.

### React Hook Example

```typescript
import { useEffect, useState } from 'react'

interface Award {
  wallet_address: string
  period_end: number
  tier: 'basic' | 'pro'
  request_id: string
  status: 'pending' | 'awarded' | 'failed'
  nft_tx_hash: string | null
  token_tx_hash: string | null
  error_message?: string | null
  created_at: number
  updated_at: number
}

interface AwardStatusResponse {
  wallet_address: string
  count: number
  awards: Award[]
}

export function useAwardHistory(walletAddress: string | undefined) {
  const [awards, setAwards] = useState<Award[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!walletAddress) {
      setAwards([])
      return
    }

    const fetchAwards = async () => {
      setLoading(true)
      setError(null)

      try {
        // Update with your TEE server URL
        const teeUrl = process.env.NEXT_PUBLIC_TEE_ENCLAVE_URL || 'https://your-tee-server.com'
        const response = await fetch(`${teeUrl}/mint/award-status/${walletAddress}`, {
          cache: 'no-store'
        })

        if (!response.ok) {
          throw new Error(`Failed to fetch awards: ${response.statusText}`)
        }

        const data: AwardStatusResponse = await response.json()
        setAwards(data.awards || [])
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Unknown error')
        setAwards([])
      } finally {
        setLoading(false)
      }
    }

    fetchAwards()
  }, [walletAddress])

  return { awards, loading, error }
}
```

### Usage in Component

```typescript
'use client'

import { useAccount } from 'wagmi'
import { useAwardHistory } from '@/hooks/use-award-history'

export function AwardHistory() {
  const { address } = useAccount()
  const { awards, loading, error } = useAwardHistory(address)

  if (!address) {
    return <p>Connect wallet to view awards</p>
  }

  if (loading) {
    return <p>Loading award history...</p>
  }

  if (error) {
    return <p className="text-red-500">Error: {error}</p>
  }

  if (awards.length === 0) {
    return <p>No awards yet. Subscribe to earn rewards!</p>
  }

  return (
    <div className="space-y-4">
      <h2 className="text-xl font-bold">Your Subscription Rewards</h2>
      {awards.map((award) => (
        <div key={award.request_id} className="border rounded p-4">
          <div className="flex items-center justify-between">
            <div>
              <p className="font-semibold capitalize">{award.tier} Tier</p>
              <p className="text-sm text-gray-500">
                {new Date(award.created_at).toLocaleDateString()}
              </p>
            </div>
            <span
              className={`px-3 py-1 rounded-full text-sm ${
                award.status === 'awarded'
                  ? 'bg-green-100 text-green-800'
                  : award.status === 'pending'
                  ? 'bg-yellow-100 text-yellow-800'
                  : 'bg-red-100 text-red-800'
              }`}
            >
              {award.status}
            </span>
          </div>

          {award.status === 'awarded' && (
            <div className="mt-3 space-y-2 text-sm">
              {award.nft_tx_hash && (
                <div>
                  <span className="text-gray-600">NFT: </span>
                  <a
                    href={`https://explorer.appchain.xyz/tx/${award.nft_tx_hash}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-blue-500 hover:underline"
                  >
                    {award.nft_tx_hash.slice(0, 10)}...{award.nft_tx_hash.slice(-8)}
                  </a>
                </div>
              )}
              {award.token_tx_hash && (
                <div>
                  <span className="text-gray-600">Tokens: </span>
                  <a
                    href={`https://explorer.appchain.xyz/tx/${award.token_tx_hash}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-blue-500 hover:underline"
                  >
                    {award.token_tx_hash.slice(0, 10)}...{award.token_tx_hash.slice(-8)}
                  </a>
                </div>
              )}
            </div>
          )}

          {award.status === 'failed' && award.error_message && (
            <p className="mt-2 text-sm text-red-600">Error: {award.error_message}</p>
          )}
        </div>
      ))}
    </div>
  )
}
```

---

## Method 2: Query On-Chain Balances (Direct Blockchain)

### Reading NFT Balance

```typescript
import { useReadContract } from 'wagmi'
import { parseAbi } from 'viem'

const ERC1155_ABI = parseAbi([
  'function balanceOf(address account, uint256 id) view returns (uint256)'
])

export function useNFTBalance(
  walletAddress: string | undefined,
  tier: 'basic' | 'pro'
) {
  const contractAddress = tier === 'basic' 
    ? '0x0bA88b31aEE2E095860F6dDE8f5194E3b46f7C1C'
    : '0x5731bcEbe283f61e03B21B58782c9dC6b20F679d'
  
  const tokenId = tier === 'basic' ? 0 : 1

  const { data: balance, isLoading, error } = useReadContract({
    address: contractAddress as `0x${string}`,
    abi: ERC1155_ABI,
    functionName: 'balanceOf',
    args: walletAddress ? [walletAddress as `0x${string}`, BigInt(tokenId)] : undefined,
    chainId: 466,
    query: {
      enabled: !!walletAddress
    }
  })

  return {
    balance: balance ? Number(balance) : 0,
    isLoading,
    error
  }
}
```

### Reading PRYV Token Balance

```typescript
import { useReadContract } from 'wagmi'
import { parseAbi, formatUnits } from 'viem'

const ERC20_ABI = parseAbi([
  'function balanceOf(address account) view returns (uint256)',
  'function decimals() view returns (uint8)',
  'function symbol() view returns (string)'
])

const PRYV_TOKEN_ADDRESS = '0x48E4eb35b0fD57eecb2fd31Fa42D428957614C45'

export function usePRYVBalance(walletAddress: string | undefined) {
  const { data: balance, isLoading: balanceLoading } = useReadContract({
    address: PRYV_TOKEN_ADDRESS,
    abi: ERC20_ABI,
    functionName: 'balanceOf',
    args: walletAddress ? [walletAddress as `0x${string}`] : undefined,
    chainId: 466,
    query: {
      enabled: !!walletAddress
    }
  })

  const { data: decimals } = useReadContract({
    address: PRYV_TOKEN_ADDRESS,
    abi: ERC20_ABI,
    functionName: 'decimals',
    chainId: 466
  })

  const { data: symbol } = useReadContract({
    address: PRYV_TOKEN_ADDRESS,
    abi: ERC20_ABI,
    functionName: 'symbol',
    chainId: 466
  })

  const formattedBalance = balance && decimals 
    ? formatUnits(balance, decimals)
    : '0'

  return {
    balance: formattedBalance,
    rawBalance: balance,
    decimals,
    symbol: symbol || 'PRYV',
    isLoading: balanceLoading
  }
}
```

### Combined Balance Display Component

```typescript
'use client'

import { useAccount } from 'wagmi'
import { useNFTBalance } from '@/hooks/use-nft-balance'
import { usePRYVBalance } from '@/hooks/use-pryv-balance'
import { useSubscription } from '@/hooks/use-subscription'

export function WalletBalances() {
  const { address } = useAccount()
  const { subscription } = useSubscription()
  
  const tier = subscription?.tier === 'pro' ? 'pro' : 'basic'
  const { balance: nftBalance, isLoading: nftLoading } = useNFTBalance(address, tier)
  const { balance: pryvBalance, symbol, isLoading: pryvLoading } = usePRYVBalance(address)

  if (!address) {
    return (
      <div className="bg-gray-50 rounded-lg p-6">
        <p className="text-gray-600">Connect your wallet to view balances</p>
      </div>
    )
  }

  return (
    <div className="bg-gradient-to-br from-blue-50 to-purple-50 rounded-lg p-6 space-y-4">
      <h3 className="text-lg font-semibold">Your Rewards</h3>
      
      {/* NFT Balance */}
      <div className="bg-white rounded-lg p-4 shadow-sm">
        <div className="flex items-center justify-between">
          <div>
            <p className="text-sm text-gray-600">Membership NFT</p>
            <p className="text-2xl font-bold">
              {nftLoading ? '...' : nftBalance > 0 ? '✓ Owned' : 'Not owned'}
            </p>
            <p className="text-xs text-gray-500 capitalize">{tier} Tier</p>
          </div>
          {nftBalance > 0 && (
            <div className="text-5xl">🎫</div>
          )}
        </div>
      </div>

      {/* PRYV Token Balance */}
      <div className="bg-white rounded-lg p-4 shadow-sm">
        <div className="flex items-center justify-between">
          <div>
            <p className="text-sm text-gray-600">{symbol} Tokens</p>
            <p className="text-2xl font-bold">
              {pryvLoading ? '...' : Number(pryvBalance).toLocaleString()}
            </p>
            <p className="text-xs text-gray-500">Reward Balance</p>
          </div>
          <div className="text-5xl">💎</div>
        </div>
      </div>

      {/* View on Explorer */}
      <a
        href={`https://explorer.appchain.xyz/address/${address}`}
        target="_blank"
        rel="noopener noreferrer"
        className="block text-center text-sm text-blue-600 hover:underline"
      >
        View on AppChain Explorer →
      </a>
    </div>
  )
}
```

---

## Method 3: Combined Approach (Recommended)

Use both server-side awards (for history/status) and on-chain balances (for real-time verification).

```typescript
'use client'

import { useAccount } from 'wagmi'
import { useAwardHistory } from '@/hooks/use-award-history'
import { usePRYVBalance } from '@/hooks/use-pryv-balance'
import { useNFTBalance } from '@/hooks/use-nft-balance'
import { useSubscription } from '@/hooks/use-subscription'

export function RewardsOverview() {
  const { address } = useAccount()
  const { subscription } = useSubscription()
  const { awards, loading: awardsLoading } = useAwardHistory(address)
  
  const tier = subscription?.tier === 'pro' ? 'pro' : 'basic'
  const { balance: nftBalance } = useNFTBalance(address, tier)
  const { balance: pryvBalance, symbol } = usePRYVBalance(address)

  const totalAwarded = awards.filter(a => a.status === 'awarded').length
  const pendingAwards = awards.filter(a => a.status === 'pending').length

  return (
    <div className="space-y-6">
      {/* Summary Cards */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="bg-white rounded-lg p-6 shadow">
          <p className="text-sm text-gray-600">Total Awards</p>
          <p className="text-3xl font-bold">{totalAwarded}</p>
          {pendingAwards > 0 && (
            <p className="text-xs text-yellow-600 mt-1">{pendingAwards} pending</p>
          )}
        </div>

        <div className="bg-white rounded-lg p-6 shadow">
          <p className="text-sm text-gray-600">NFT Badge</p>
          <p className="text-3xl font-bold">{nftBalance > 0 ? '✓' : '—'}</p>
          <p className="text-xs text-gray-500 mt-1 capitalize">{tier} tier</p>
        </div>

        <div className="bg-white rounded-lg p-6 shadow">
          <p className="text-sm text-gray-600">{symbol} Balance</p>
          <p className="text-3xl font-bold">
            {Number(pryvBalance).toLocaleString()}
          </p>
          <p className="text-xs text-gray-500 mt-1">Reward tokens</p>
        </div>
      </div>

      {/* Award History */}
      <div className="bg-white rounded-lg p-6 shadow">
        <h3 className="text-lg font-semibold mb-4">Reward History</h3>
        
        {awardsLoading ? (
          <p className="text-gray-500">Loading...</p>
        ) : awards.length === 0 ? (
          <p className="text-gray-500">No rewards yet. Subscribe to start earning!</p>
        ) : (
          <div className="space-y-3">
            {awards.map((award) => (
              <div key={award.request_id} className="flex items-center justify-between border-b pb-3">
                <div>
                  <p className="font-medium capitalize">{award.tier} Subscription</p>
                  <p className="text-sm text-gray-500">
                    {new Date(award.created_at).toLocaleDateString()}
                  </p>
                </div>
                <div className="text-right">
                  <span
                    className={`inline-block px-2 py-1 rounded text-xs ${
                      award.status === 'awarded'
                        ? 'bg-green-100 text-green-800'
                        : award.status === 'pending'
                        ? 'bg-yellow-100 text-yellow-800'
                        : 'bg-red-100 text-red-800'
                    }`}
                  >
                    {award.status}
                  </span>
                  {award.status === 'awarded' && award.token_tx_hash && (
                    <a
                      href={`https://explorer.appchain.xyz/tx/${award.token_tx_hash}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="block text-xs text-blue-500 hover:underline mt-1"
                    >
                      View transaction →
                    </a>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
```

---

## Wagmi Configuration

Make sure your wagmi config includes AppChain:

```typescript
import { createConfig, http } from 'wagmi'
import { mainnet } from 'wagmi/chains'

// Define AppChain
const appchain = {
  id: 466,
  name: 'AppChain',
  nativeCurrency: { name: 'Ether', symbol: 'ETH', decimals: 18 },
  rpcUrls: {
    default: { http: ['https://rpc.appchain.xyz/http'] }
  },
  blockExplorers: {
    default: { name: 'AppChain Explorer', url: 'https://explorer.appchain.xyz' }
  }
} as const

export const config = createConfig({
  chains: [mainnet, appchain],
  transports: {
    [mainnet.id]: http(),
    [appchain.id]: http('https://rpc.appchain.xyz/http')
  }
  // ... other config
})
```

---

## Testing the Integration

### 1. Test Award Status Endpoint

```bash
# Replace with actual wallet address
curl https://your-tee-server.com/mint/award-status/0x1234567890123456789012345678901234567890
```

### 2. Test On-Chain Balance Reading

Use a tool like [wagmi playground](https://wagmi.sh/react/api/hooks/useReadContract) or your frontend dev environment.

### 3. Create Test Subscription

1. Subscribe via your frontend
2. Wait for webhook to process (should be < 30 seconds)
3. Check award status endpoint
4. Verify on-chain balances updated

---

## Wallet Connection

Users need to connect their wallet to view balances. Example using wagmi:

```typescript
'use client'

import { useAccount, useConnect, useDisconnect } from 'wagmi'

export function WalletConnect() {
  const { address, isConnected } = useAccount()
  const { connect, connectors } = useConnect()
  const { disconnect } = useDisconnect()

  if (isConnected && address) {
    return (
      <div className="flex items-center gap-4">
        <p className="text-sm">
          {address.slice(0, 6)}...{address.slice(-4)}
        </p>
        <button
          onClick={() => disconnect()}
          className="px-4 py-2 bg-red-500 text-white rounded hover:bg-red-600"
        >
          Disconnect
        </button>
      </div>
    )
  }

  return (
    <div className="flex gap-2">
      {connectors.map((connector) => (
        <button
          key={connector.id}
          onClick={() => connect({ connector })}
          className="px-4 py-2 bg-blue-500 text-white rounded hover:bg-blue-600"
        >
          Connect {connector.name}
        </button>
      ))}
    </div>
  )
}
```

---

## Environment Variables

Add to your frontend `.env.local`:

```bash
# TEE Server URL
NEXT_PUBLIC_TEE_ENCLAVE_URL=https://your-tee-server.com

# AppChain Configuration
NEXT_PUBLIC_APPCHAIN_RPC=https://rpc.appchain.xyz/http
NEXT_PUBLIC_APPCHAIN_CHAIN_ID=466

# Contract Addresses
NEXT_PUBLIC_BASIC_NFT_ADDRESS=0x0bA88b31aEE2E095860F6dDE8f5194E3b46f7C1C
NEXT_PUBLIC_PRO_NFT_ADDRESS=0x5731bcEbe283f61e03B21B58782c9dC6b20F679d
NEXT_PUBLIC_PRYV_TOKEN_ADDRESS=0x48E4eb35b0fD57eecb2fd31Fa42D428957614C45

# Token IDs
NEXT_PUBLIC_BASIC_TOKEN_ID=0
NEXT_PUBLIC_PRO_TOKEN_ID=1
```

---

## Troubleshooting

### Balances Not Showing

1. **Check wallet is connected to AppChain**
   - Verify wagmi config includes AppChain (chain ID 466)
   - Ensure RPC URL is correct

2. **Verify contract addresses**
   - Check environment variables match server config
   - Confirm addresses on AppChain explorer

3. **Check award status**
   - Use `/mint/award-status/{address}` endpoint
   - Look for `status: "awarded"` and transaction hashes

### Awards Pending

If awards show `status: "pending"`:
- Check server logs for minting errors
- Verify signer wallet has gas funds
- Confirm PRYV token balance in signer wallet

### RPC Issues

If on-chain reads fail:
- Try alternative RPC: `https://rpc.appchain.xyz/http`
- Check AppChain network status
- Verify contract addresses exist on AppChain

---

## Security Considerations

### Read-Only Operations

All frontend queries are read-only:
- Award status queries don't require authentication
- On-chain balance reads are public
- No private keys needed on frontend

### Transaction Verification

Always link to block explorer for transparency:
```typescript
const explorerTxUrl = `https://explorer.appchain.xyz/tx/${txHash}`
```

---

## Next Steps

1. **Add reward notifications**: Show toast when new awards are detected
2. **Implement reward claiming UI**: If you add claiming logic later
3. **Add metadata display**: Fetch and show NFT metadata/images
4. **Historical charts**: Graph token accumulation over time

## Support

For issues:
- Check TEE server logs
- Verify AppChain RPC connectivity  
- Review browser console for errors
- Test with `/mint/award-status` endpoint directly

