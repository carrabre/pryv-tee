#!/bin/bash

# Oyster CVM Auto-Refuel Script
# Usage: ./refuel.sh <private_key> <amount_usdc>

set -e  # Exit on any error

# Configuration
WALLET_ADDRESS="0x8E33CE5B5916E5a9f62829C2401569DF906Bf92a"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Help function
show_help() {
    echo "Oyster CVM Auto-Refuel Script"
    echo ""
    echo "Usage: $0 <private_key> <amount_usdc>"
    echo ""
    echo "Arguments:"
    echo "  private_key    Your wallet private key (64 hex chars, no 0x)"
    echo "  amount_usdc    Amount of USDC to deposit (e.g., 10 for 10 USDC)"
    echo ""
    echo "Examples:"
    echo "  $0 1234567890abcdef... 5     # Add 5 USDC"
    echo "  $0 1234567890abcdef... 20    # Add 20 USDC"
    echo ""
    echo "Note: Your wallet must have USDC and ETH on Arbitrum One"
}

# Check arguments
if [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
    show_help
    exit 0
fi

if [ -z "$1" ] || [ -z "$2" ]; then
    echo -e "${RED}Error: Missing required arguments${NC}"
    show_help
    exit 1
fi

PRIVATE_KEY="$1"
AMOUNT="$2"

# Validate private key format
if [[ ! "$PRIVATE_KEY" =~ ^[0-9a-fA-F]{64}$ ]]; then
    echo -e "${RED}Error: Private key must be 64 hex characters without 0x prefix${NC}"
    exit 1
fi

# Validate amount
if ! [[ "$AMOUNT" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo -e "${RED}Error: Amount must be a valid number${NC}"
    exit 1
fi

echo -e "${BLUE}💰 Oyster CVM Refuel Script${NC}"
echo "Wallet: $WALLET_ADDRESS"
echo "Amount: $AMOUNT USDC"
echo ""

# Get current jobs
echo -e "${YELLOW}📋 Checking active jobs...${NC}"
JOBS_OUTPUT=$(oyster-cvm list --address "$WALLET_ADDRESS" 2>&1)

if [[ $? -ne 0 ]]; then
    echo -e "${RED}❌ Failed to list jobs:${NC}"
    echo "$JOBS_OUTPUT"
    exit 1
fi

echo "$JOBS_OUTPUT"
echo ""

# Extract job ID (assumes one active job)
JOB_ID=$(echo "$JOBS_OUTPUT" | grep "0x" | awk '{print $2}' | head -n1)

if [ -z "$JOB_ID" ]; then
    echo -e "${RED}❌ No active jobs found${NC}"
    echo "Deploy a job first using deploy_24h.sh"
    exit 1
fi

echo -e "${GREEN}🎯 Found job: $JOB_ID${NC}"
echo ""

# Confirm deposit
echo -e "${YELLOW}⚠️  About to deposit $AMOUNT USDC to job $JOB_ID${NC}"
echo "This will use your wallet on Arbitrum One network"
echo ""
read -p "Continue? (y/N): " -n 1 -r
echo ""

if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    echo -e "${YELLOW}❌ Cancelled by user${NC}"
    exit 0
fi

# Deposit funds
echo -e "${YELLOW}💸 Depositing $AMOUNT USDC...${NC}"
DEPOSIT_OUTPUT=$(oyster-cvm deposit \
    --wallet-private-key "$PRIVATE_KEY" \
    --job-id "$JOB_ID" \
    --amount "$AMOUNT" 2>&1)

if [[ $? -eq 0 ]]; then
    echo -e "${GREEN}✅ Successfully deposited $AMOUNT USDC!${NC}"
    echo ""
    echo -e "${BLUE}📊 Updated job status:${NC}"
    oyster-cvm list --address "$WALLET_ADDRESS"
    echo ""
    echo -e "${GREEN}🎉 Refuel complete! Your server will run longer.${NC}"
else
    echo -e "${RED}❌ Deposit failed:${NC}"
    echo "$DEPOSIT_OUTPUT"
    echo ""
    echo -e "${YELLOW}💡 Common issues:${NC}"
    echo "- Insufficient USDC balance on Arbitrum One"
    echo "- Insufficient ETH for gas fees"
    echo "- Network connectivity issues"
    exit 1
fi 