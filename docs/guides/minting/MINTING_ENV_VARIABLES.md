# Minting Configuration

This document describes the environment variables required to enable automatic NFT and PRYV token minting when users subscribe via Stripe.

## Overview

When properly configured, the Pryv TEE server will automatically:
1. Mint tier-specific ERC-1155 NFTs to subscribers' wallet addresses
2. Transfer PRYV ERC-20 tokens as subscription rewards
3. Track awards via Pinata/IPFS to ensure idempotency (one award per billing period)

## Required Environment Variables

### Blockchain Configuration

```bash
# Chain ID for AppChain
CHAIN_ID=466

# RPC endpoint URL for blockchain interactions
RPC_URL=https://rpc.appchain.xyz/http

# Server wallet private key (must have gas funds on AppChain)
# This wallet will execute the minting transactions
SIGNER_PRIVATE_KEY=0x...
```

**Important:** The wallet corresponding to `SIGNER_PRIVATE_KEY` must:
- Have sufficient ETH/native tokens on AppChain for gas fees
- Be authorized to mint from the NFT contracts (if they have access controls)
- Have sufficient PRYV tokens in its balance to distribute as rewards

### NFT Contracts (ERC-1155 Drop)

```bash
# Contract addresses for tier-specific NFTs
BASIC_NFT_ADDRESS=0x0bA88b31aEE2E095860F6dDE8f5194E3b46f7C1C
PRO_NFT_ADDRESS=0x5731bcEbe283f61e03B21B58782c9dC6b20F679d

# Token IDs within the contracts (optional, defaults shown)
BASIC_TOKEN_ID=0
PRO_TOKEN_ID=1
```

**Note:** These are separate ERC-1155 contracts for each tier. Each contract must implement the `claim()` function from the thirdweb Drop1155 standard.

### PRYV Token (ERC-20)

```bash
# PRYV token contract address
PRYV_TOKEN_ADDRESS=0x48E4eb35b0fD57eecb2fd31Fa42D428957614C45

# Reward amounts per subscription tier (human-readable, before decimals)
PRYV_BASIC_AMOUNT=1000    # 1000 PRYV tokens for basic subscribers
PRYV_PRO_AMOUNT=5000      # 5000 PRYV tokens for pro subscribers
```

**Note:** The amounts are specified in human-readable format. The system will automatically multiply by the token's `decimals()` value when executing transfers.

### Optional Configuration

```bash
# Kill switch to disable minting (default: true)
MINTING_ENABLED=true

# Set to false to disable all minting operations without removing configuration
# MINTING_ENABLED=false
```

## Setup Instructions

### 1. Fund the Signer Wallet

The wallet specified by `SIGNER_PRIVATE_KEY` needs:

```bash
# Check wallet address
curl http://localhost:5000/mint/simulate | jq '.target_address'

# Send gas funds (ETH/native tokens) to this address on AppChain
# Send PRYV tokens to this address (enough for expected subscriber volume)
```

### 2. Set Environment Variables

Add all required variables to your `.env` file or deployment environment:

```bash
# Copy the template
cat >> .env << 'EOF'

# Minting Configuration
CHAIN_ID=466
RPC_URL=https://rpc.appchain.xyz/http
SIGNER_PRIVATE_KEY=0x...

BASIC_NFT_ADDRESS=0x0bA88b31aEE2E095860F6dDE8f5194E3b46f7C1C
PRO_NFT_ADDRESS=0x5731bcEbe283f61e03B21B58782c9dC6b20F679d
BASIC_TOKEN_ID=0
PRO_TOKEN_ID=1

PRYV_TOKEN_ADDRESS=0x48E4eb35b0fD57eecb2fd31Fa42D428957614C45
PRYV_BASIC_AMOUNT=1000
PRYV_PRO_AMOUNT=5000

MINTING_ENABLED=true
EOF
```

### 3. Test Configuration

Use the simulation endpoint to verify everything is configured correctly:

```bash
# Basic configuration test
curl http://localhost:5000/mint/simulate | jq

# Expected output:
# {
#   "configured": true,
#   "target_address": "0x...",
#   "nft_basic": { "address": "0x0bA8...", "tokenId": "0" },
#   "nft_pro": { "address": "0x5731...", "tokenId": "1" },
#   "pryv_token": "0x48E4...",
#   "pryv_amounts": { "basic": 1000, "pro": 5000 },
#   "chain_id": 466,
#   "rpc_url": "https://rpc.appchain.xyz/...",
#   "minting_enabled": true
# }
```

If `configured: false`, check that all required environment variables are set.

### 4. Create Test Subscription

Trigger a test Stripe subscription webhook to verify end-to-end flow:

1. Create a test subscription via Stripe dashboard or API
2. Monitor server logs for minting activity
3. Check award status:

```bash
# Replace with actual wallet address
WALLET=0x1234567890123456789012345678901234567890

curl http://localhost:5000/mint/award-status/$WALLET | jq
```

Expected response:
```json
{
  "wallet_address": "0x1234...",
  "count": 1,
  "awards": [
    {
      "wallet_address": "0x1234...",
      "period_end": 1234567890000,
      "tier": "basic",
      "request_id": "award-sub_...-1234567890000",
      "status": "awarded",
      "nft_tx_hash": "0xabc...",
      "token_tx_hash": "0xdef...",
      "created_at": 1234567890000,
      "updated_at": 1234567890000
    }
  ]
}
```

### 5. Verify On-Chain

Check the blockchain explorer to confirm:

1. **NFT minted**: View the NFT transaction on AppChain explorer
   - URL: `https://explorer.appchain.xyz/tx/{nft_tx_hash}`
   - Verify the recipient received the NFT

2. **Tokens transferred**: View the token transfer transaction
   - URL: `https://explorer.appchain.xyz/tx/{token_tx_hash}`
   - Verify the correct amount was transferred

## Troubleshooting

### Minting Not Triggered

**Symptom:** Subscriptions work but no minting occurs

**Solutions:**
1. Check if `MINTING_ENABLED=false` is set
2. Verify `is_minting_configured()` returns `true` via `/mint/simulate`
3. Check server logs for minting errors
4. Verify Stripe webhook is being received

### Transaction Failures

**Symptom:** Minting attempted but transactions fail

**Common causes:**
1. **Insufficient gas**: Fund the signer wallet with native tokens
2. **Insufficient PRYV balance**: Transfer PRYV tokens to signer wallet
3. **Contract access control**: Ensure signer is authorized to mint
4. **Invalid configuration**: Check contract addresses and token IDs

**Debug steps:**
```bash
# Check signer balance
curl http://localhost:5000/mint/simulate | jq '.target_address'
# Then check balance on AppChain explorer

# Check award status for errors
curl http://localhost:5000/mint/award-status/{wallet} | jq '.awards[].error_message'
```

### Duplicate Minting

**Symptom:** Same subscription triggers multiple mints

**This should not happen** due to idempotency enforcement. If it does:
1. Check Pinata/IPFS connectivity (award store)
2. Review server logs for race conditions
3. Verify `request_id` generation is unique per period

### Award Store Issues

**Symptom:** Minting works but awards not tracked in Pinata

**Solutions:**
1. Verify `PNT_JWT` and `PNT_GATEWAY_HOST` are configured
2. Check Pinata API quota/limits
3. Review `elog_on_pinata` logs for upload failures

## Security Considerations

### Private Key Management

**Critical:** The `SIGNER_PRIVATE_KEY` controls access to blockchain funds.

- Never commit to version control
- Use secrets management in production (AWS Secrets Manager, etc.)
- Rotate periodically
- Use a dedicated wallet (not a personal wallet)
- Monitor wallet balance and transactions

### Rate Limiting

Consider implementing rate limiting for minting operations if you expect high subscription volume:

- Monitor gas costs and PRYV token consumption
- Set alerts for wallet balance thresholds
- Implement daily/monthly minting caps if needed

### Contract Verification

Before deploying to production:

1. Verify NFT contracts on AppChain explorer
2. Test minting with small amounts first
3. Ensure claim function parameters match expectations
4. Review contract ownership and access controls

## Monitoring

### Recommended Dashboards

Track these metrics:

1. **Minting success rate**: Awards with `status: "awarded"` vs. `"failed"`
2. **Gas consumption**: Track ETH spent on minting transactions
3. **PRYV distribution**: Track token balance of signer wallet
4. **Award latency**: Time between subscription and successful mint

### Log Queries

```bash
# Recent minting activity
grep "Minting completed" logs/app.log | tail -20

# Failed minting attempts
grep "Minting failed" logs/app.log | tail -20

# Award store activity
grep "award record" logs/app.log | tail -20
```

## API Reference

### GET /mint/simulate

Test minting configuration without executing transactions.

**Query Parameters:**
- `to` (optional): Target wallet address to simulate for

**Response:**
```json
{
  "configured": true,
  "target_address": "0x...",
  "nft_basic": { "address": "0x...", "tokenId": "0" },
  "nft_pro": { "address": "0x...", "tokenId": "1" },
  "pryv_token": "0x...",
  "pryv_amounts": { "basic": 1000, "pro": 5000 },
  "chain_id": 466,
  "rpc_url": "https://rpc.appchain.xyz/...",
  "minting_enabled": true
}
```

### GET /mint/award-status/{wallet_address}

Get minting award history for a wallet address.

**Path Parameters:**
- `wallet_address`: Ethereum wallet address

**Response:**
```json
{
  "wallet_address": "0x...",
  "count": 1,
  "awards": [
    {
      "wallet_address": "0x...",
      "period_end": 1234567890000,
      "tier": "basic",
      "request_id": "award-sub_...-...",
      "status": "awarded",
      "nft_tx_hash": "0x...",
      "token_tx_hash": "0x...",
      "created_at": 1234567890000,
      "updated_at": 1234567890000
    }
  ]
}
```

## Support

For issues or questions:

1. Check server logs for detailed error messages
2. Use `/mint/simulate` to verify configuration
3. Review Pinata dashboard for award records
4. Check AppChain explorer for transaction details

## Migration Notes

This Python implementation mirrors the TypeScript version from the Next.js frontend but:

- **Triggered server-side**: Automatic on Stripe webhooks (no client signature required)
- **Pinata storage**: Uses IPFS instead of Postgres for award tracking
- **Idempotency key**: `(wallet_address, period_end)` tuple ensures one award per billing period
- **Error handling**: Minting failures don't break Stripe webhooks (logged to Pinata)

