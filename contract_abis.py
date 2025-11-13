"""
Contract ABI definitions for minting operations.

These ABIs match the TypeScript implementation exactly and define only the 
functions needed for NFT claims and ERC-20 token transfers.
"""

# ERC-1155 Drop contract claim function
# Used to mint membership NFTs (basic and pro tiers)
DROP1155_CLAIM_ABI = [
    {
        'type': 'function',
        'name': 'claim',
        'stateMutability': 'nonpayable',
        'inputs': [
            {'name': 'receiver', 'type': 'address'},
            {'name': 'tokenId', 'type': 'uint256'},
            {'name': 'quantity', 'type': 'uint256'},
            {'name': 'currency', 'type': 'address'},
            {'name': 'pricePerToken', 'type': 'uint256'},
            {
                'name': 'allowlistProof',
                'type': 'tuple',
                'components': [
                    {'name': 'proof', 'type': 'bytes32[]'},
                    {'name': 'quantityLimitPerWallet', 'type': 'uint256'},
                    {'name': 'pricePerToken', 'type': 'uint256'},
                    {'name': 'currency', 'type': 'address'}
                ]
            },
            {'name': 'data', 'type': 'bytes'}
        ],
        'outputs': []
    }
]

# ERC-20 token standard functions
# Used for PRYV token transfers
ERC20_ABI = [
    {
        'type': 'function',
        'name': 'decimals',
        'stateMutability': 'view',
        'inputs': [],
        'outputs': [{'type': 'uint8'}]
    },
    {
        'type': 'function',
        'name': 'symbol',
        'stateMutability': 'view',
        'inputs': [],
        'outputs': [{'type': 'string'}]
    },
    {
        'type': 'function',
        'name': 'transfer',
        'stateMutability': 'nonpayable',
        'inputs': [
            {'name': 'to', 'type': 'address'},
            {'name': 'value', 'type': 'uint256'}
        ],
        'outputs': [{'type': 'bool'}]
    }
]

# Native currency address used for free NFT claims
# This is the standard "native ETH" placeholder address
NATIVE_CURRENCY_ADDRESS = '0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE'

# Zero address used in allowlist proof for open claims
ZERO_ADDRESS = '0x0000000000000000000000000000000000000000'

