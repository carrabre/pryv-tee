import process from 'node:process'

import { createClient, http } from 'viem'
import { privateKeyToAccount } from 'viem/accounts'

import { sessionManager } from '../node_modules/mppx/dist/tempo/client/index.js'

const rpcUrl = process.env.RPC_URL || process.env.MPP_TEMPO_RPC_URL
const privateKey =
  process.env.MPP_SMOKE_PRIVATE_KEY ||
  process.env.MPPX_PRIVATE_KEY ||
  process.env.MPP_TEMPO_SETTLER_PRIVATE_KEY
const url = process.env.MPP_SMOKE_URL || 'http://127.0.0.1:3901/mpp/v1/chat/completions'
const maxDeposit = process.env.MPP_SMOKE_MAX_DEPOSIT || '0.01'
const prompt = process.env.MPP_SMOKE_PROMPT || 'Reply with the word OK once.'
const model = process.env.MPP_SMOKE_MODEL || 'gpt-6.2-sol'

function parseJsonEnv(name) {
  const raw = process.env[name]
  if (!raw) return undefined
  try {
    return JSON.parse(raw)
  } catch (error) {
    throw new Error(`${name} must be valid JSON: ${error instanceof Error ? error.message : String(error)}`)
  }
}

function parsePiiEntities() {
  const raw = process.env.MPP_SMOKE_PII_ENTITIES
  if (!raw) return undefined
  if (raw.trim().startsWith('[')) {
    const parsed = parseJsonEnv('MPP_SMOKE_PII_ENTITIES')
    if (!Array.isArray(parsed)) {
      throw new Error('MPP_SMOKE_PII_ENTITIES JSON form must be an array of strings')
    }
    return parsed.filter((item) => typeof item === 'string' && item.trim()).map((item) => item.trim())
  }
  return raw
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
}

function parseSkipPiiRedaction() {
  const raw = process.env.MPP_SMOKE_SKIP_PII_REDACTION
  if (!raw) return undefined
  const lowered = raw.trim().toLowerCase()
  if (lowered === 'true') return true
  if (lowered === 'false') return false
  const parsed = parseJsonEnv('MPP_SMOKE_SKIP_PII_REDACTION')
  if (typeof parsed === 'boolean') return parsed
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed
  throw new Error('MPP_SMOKE_SKIP_PII_REDACTION must be true, false, or a JSON object')
}

const piiEntities = parsePiiEntities()
const skipPiiRedaction = parseSkipPiiRedaction()
const piiConfig = parseJsonEnv('MPP_SMOKE_PII_CONFIG')

if (!rpcUrl) throw new Error('Missing RPC_URL or MPP_TEMPO_RPC_URL')
if (!privateKey) {
  throw new Error('Missing MPP_SMOKE_PRIVATE_KEY, MPPX_PRIVATE_KEY, or MPP_TEMPO_SETTLER_PRIVATE_KEY')
}

const client = createClient({ transport: http(rpcUrl) })
const account = privateKeyToAccount(privateKey)
const session = sessionManager({
  account,
  getClient: () => client,
  maxDeposit,
})

const receiptEvents = []
const iterable = await session.sse(url, {
  method: 'POST',
  headers: { 'content-type': 'application/json' },
  body: JSON.stringify({
    model,
    messages: [{ role: 'user', content: prompt }],
    stream: true,
    ...(piiEntities && piiEntities.length > 0 ? { piiEntities } : {}),
    ...(skipPiiRedaction !== undefined ? { skipPiiRedaction } : {}),
    ...(piiConfig && typeof piiConfig === 'object' && !Array.isArray(piiConfig) ? { piiConfig } : {}),
  }),
  onReceipt: (receipt) => {
    receiptEvents.push(receipt)
  },
})

for await (const chunk of iterable) {
  process.stdout.write(`${chunk}\n`)
}

if (receiptEvents.length > 0) {
  process.stderr.write(`receipt ${JSON.stringify(receiptEvents.at(-1))}\n`)
}
process.stderr.write(
  `channel ${session.channelId ?? 'unknown'} cumulative ${session.cumulative.toString()}\n`,
)

const closeReceipt = await session.close()
if (closeReceipt) {
  process.stderr.write(`close ${JSON.stringify(closeReceipt)}\n`)
}
