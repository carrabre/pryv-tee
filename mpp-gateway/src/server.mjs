import crypto from 'node:crypto'
import process from 'node:process'
import tls from 'node:tls'

import Database from 'better-sqlite3'
import express from 'express'
import { Credential } from 'mppx'
import { Mppx, stripe, tempo } from 'mppx/server'
import { Session as TempoSession } from 'mppx/tempo'
import { Json } from 'ox'
import { createClient, createWalletClient, http } from 'viem'
import { privateKeyToAccount } from 'viem/accounts'
import { tempo as tempoChain, tempoModerato } from 'viem/chains'

const config = {
  port: Number.parseInt(process.env.MPP_GATEWAY_PORT || '3001', 10),
  realm: process.env.MPP_REALM || 'localhost',
  secretKey: process.env.MPP_SECRET_KEY || '',
  internalSharedSecret: process.env.MPP_INTERNAL_SHARED_SECRET || '',
  sqlitePath: process.env.MPP_SQLITE_PATH || '/var/lib/pryv/mpp/mpp.db',
  parentProxyPort: Number.parseInt(process.env.PARENT_PROXY_PORT || '5000', 10),
  tempoRecipient: process.env.MPP_TEMPO_RECIPIENT || '',
  tempoCurrency: process.env.MPP_TEMPO_CURRENCY || '',
  tempoRpcUrl: process.env.MPP_TEMPO_RPC_URL || '',
  tempoSettlerPrivateKey: process.env.MPP_TEMPO_SETTLER_PRIVATE_KEY || '',
  tempoSuggestedDeposit:
    process.env.MPP_TEMPO_SUGGESTED_DEPOSIT ||
    (() => {
      const raw = Number.parseInt(
        process.env.MPP_TEMPO_SUGGESTED_DEPOSIT_MICROUSD || '10000',
        10,
      )
      return toUsdAmountString(Number.isFinite(raw) && raw > 0 ? raw : 10000)
    })(),
  stripeNetworkId: process.env.MPP_STRIPE_NETWORK_ID || '',
  stripeSecretKey: process.env.STRIPE_SECRET_KEY || '',
  bodyLimit: process.env.MPP_BODY_LIMIT || '10mb',
  settlementIntervalMs: Number.parseInt(process.env.MPP_SETTLEMENT_INTERVAL_MS || '30000', 10),
  internalFetchTimeoutMs: Number.parseInt(process.env.MPP_INTERNAL_FETCH_TIMEOUT_MS || '45000', 10),
}
const baseConfigured = Boolean(config.secretKey && config.internalSharedSecret)

/** Why the gateway cannot start with these settings, in one line, or null. */
function startupProblem() {
  if (process.env.NODE_TLS_REJECT_UNAUTHORIZED === '0') return 'NODE_TLS_REJECT_UNAUTHORIZED=0 switches off certificate checks.'
  if (!['prefer', 'require'].includes(tlsMode)) return 'PRYV_TLS_MODE must be prefer or require.'
  if (config.tempoRecipient || config.tempoCurrency || config.tempoSettlerPrivateKey) {
    // Do not add the missing `account` to tempo.session() alone: used payments are only remembered in memory.
    return 'Tempo payments are switched off, because one payment could be spent many times. Remove the MPP_TEMPO_* settings.'
  }
  const required = {
    MPP_SECRET_KEY: config.secretKey,
    MPP_INTERNAL_SHARED_SECRET: config.internalSharedSecret,
    STRIPE_SECRET_KEY: config.stripeSecretKey,
    MPP_STRIPE_NETWORK_ID: config.stripeNetworkId,
  }
  const missing = Object.keys(required).filter((name) => !required[name])
  return missing.length ? `These settings are missing: ${missing.join(', ')}.` : null
}

const tlsMode = (process.env.PRYV_TLS_MODE || 'prefer').trim().toLowerCase()
const problem = startupProblem()
if (problem) {
  console.error(`MPP gateway not started. ${problem} See docs/MPP_README.md, "Not ready for real payments".`)
  process.exit(1)
}

// Outgoing connections: TLS 1.3 only, with hybrid key exchange first. `require` refuses servers without it,
// and Node versions whose OpenSSL lacks it (before Node 24).
const hybridGroup = 'X25519MLKEM768'
const classicalGroups = 'X25519:prime256v1:secp384r1'
const ciphers256 = 'TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256'
tls.DEFAULT_MIN_VERSION = 'TLSv1.3'
tls.DEFAULT_MAX_VERSION = 'TLSv1.3'
tls.DEFAULT_CIPHERS = tlsMode === 'require' ? ciphers256 : `${ciphers256}:${tls.DEFAULT_CIPHERS}`
tls.DEFAULT_ECDH_CURVE = tlsMode === 'require' ? hybridGroup : `${hybridGroup}:${classicalGroups}`
try {
  tls.createSecureContext()
} catch (error) {
  if (tlsMode === 'require') throw error
  tls.DEFAULT_ECDH_CURVE = classicalGroups
}

const db = new Database(config.sqlitePath)
db.pragma('journal_mode = WAL')
db.pragma('busy_timeout = 5000')
db.exec(`
create table if not exists kv_store (
  key text primary key,
  value_json text not null,
  updated_at integer not null
);
create table if not exists channels (
  channel_id text primary key,
  payer_source text,
  payment_method text,
  last_challenge_id text,
  payer text,
  payee text,
  chain_id integer,
  escrow_contract text,
  accepted_cumulative text not null default '0',
  spent text not null default '0',
  deposit text not null default '0',
  units integer not null default 0,
  finalized integer not null default 0,
  last_settled_cumulative text not null default '0',
  last_settlement_tx_hash text,
  state_json text,
  updated_at integer not null
);
create table if not exists sessions (
  challenge_id text primary key,
  channel_id text,
  route text not null,
  payment_method text not null,
  payer_source text,
  status text not null,
  request_path text not null,
  created_at integer not null,
  updated_at integer not null
);
create table if not exists settlements (
  id text primary key,
  channel_id text not null,
  accepted_cumulative text not null,
  tx_hash text,
  status text not null,
  error text,
  created_at integer not null,
  settled_at integer
);
create table if not exists usage_events (
  id text primary key,
  challenge_id text,
  channel_id text,
  request_id text,
  route text not null,
  payment_method text,
  payer_source text,
  amount_microusd integer not null,
  prompt_tokens integer,
  completion_tokens integer,
  total_tokens integer,
  metadata_json text,
  created_at integer not null
);
`)

function ensureColumn(tableName, columnName, definition) {
  const columns = db
    .prepare(`pragma table_info(${tableName})`)
    .all()
    .map((row) => row.name)
  if (!columns.includes(columnName)) {
    db.exec(`alter table ${tableName} add column ${definition}`)
  }
}

ensureColumn('channels', 'chain_id', 'chain_id integer')
ensureColumn('channels', 'escrow_contract', 'escrow_contract text')

const sql = {
  kvGet: db.prepare('select value_json from kv_store where key = ?'),
  kvPut: db.prepare(`
    insert into kv_store (key, value_json, updated_at) values (?, ?, ?)
    on conflict(key) do update set value_json = excluded.value_json, updated_at = excluded.updated_at
  `),
  kvDelete: db.prepare('delete from kv_store where key = ?'),
  upsertChannel: db.prepare(`
    insert into channels (
      channel_id, payer_source, payment_method, last_challenge_id, payer, payee, chain_id, escrow_contract,
      accepted_cumulative, spent, deposit, units, finalized,
      last_settled_cumulative, last_settlement_tx_hash, state_json, updated_at
    ) values (
      @channel_id, @payer_source, @payment_method, @last_challenge_id, @payer, @payee, @chain_id, @escrow_contract,
      @accepted_cumulative, @spent, @deposit, @units, @finalized,
      coalesce((select last_settled_cumulative from channels where channel_id = @channel_id), '0'),
      coalesce((select last_settlement_tx_hash from channels where channel_id = @channel_id), null),
      @state_json, @updated_at
    )
    on conflict(channel_id) do update set
      payer_source = coalesce(excluded.payer_source, channels.payer_source),
      payment_method = coalesce(excluded.payment_method, channels.payment_method),
      last_challenge_id = coalesce(excluded.last_challenge_id, channels.last_challenge_id),
      payer = excluded.payer,
      payee = excluded.payee,
      chain_id = coalesce(excluded.chain_id, channels.chain_id),
      escrow_contract = coalesce(excluded.escrow_contract, channels.escrow_contract),
      accepted_cumulative = excluded.accepted_cumulative,
      spent = excluded.spent,
      deposit = excluded.deposit,
      units = excluded.units,
      finalized = excluded.finalized,
      state_json = excluded.state_json,
      updated_at = excluded.updated_at
  `),
  upsertSession: db.prepare(`
    insert into sessions (
      challenge_id, channel_id, route, payment_method, payer_source, status, request_path, created_at, updated_at
    ) values (
      @challenge_id, @channel_id, @route, @payment_method, @payer_source, @status, @request_path, @created_at, @updated_at
    )
    on conflict(challenge_id) do update set
      channel_id = excluded.channel_id,
      payer_source = excluded.payer_source,
      status = excluded.status,
      updated_at = excluded.updated_at
  `),
  updateSessionStatus: db.prepare(`
    update sessions set status = ?, updated_at = ? where challenge_id = ?
  `),
  insertSettlement: db.prepare(`
    insert into settlements (id, channel_id, accepted_cumulative, tx_hash, status, error, created_at, settled_at)
    values (?, ?, ?, ?, ?, ?, ?, ?)
  `),
  markChannelSettled: db.prepare(`
    update channels
    set last_settled_cumulative = ?, last_settlement_tx_hash = ?, updated_at = ?
    where channel_id = ?
  `),
  selectDirtyChannels: db.prepare(`
    select channel_id, accepted_cumulative, chain_id, escrow_contract, state_json
    from channels
    where accepted_cumulative != last_settled_cumulative
      and finalized = 0
  `),
  insertUsage: db.prepare(`
    insert into usage_events (
      id, challenge_id, channel_id, request_id, route, payment_method, payer_source,
      amount_microusd, prompt_tokens, completion_tokens, total_tokens, metadata_json, created_at
    ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
  `),
}

const kvStore = {
  async get(key) {
    const row = sql.kvGet.get(key)
    return row ? Json.parse(row.value_json) : null
  },
  async put(key, value) {
    sql.kvPut.run(key, Json.stringify(value), Date.now())
  },
  async delete(key) {
    sql.kvDelete.run(key)
  },
}

const channelStore = TempoSession.ChannelStore.fromStore(kvStore)
const settleAccount = config.tempoSettlerPrivateKey
  ? privateKeyToAccount(config.tempoSettlerPrivateKey)
  : undefined
const settleAccountMatchesRecipient =
  Boolean(settleAccount && config.tempoRecipient) &&
  settleAccount.address.toLowerCase() === config.tempoRecipient.toLowerCase()

function defaultTempoChainId() {
  const currency = config.tempoCurrency.toLowerCase()
  if (currency === '0x20c000000000000000000000b9537d11c60e8b50') return tempoChain.id
  if (currency === '0x20c0000000000000000000000000000000000000') return tempoModerato.id
  if (/moderato|testnet/i.test(config.tempoRpcUrl)) return tempoModerato.id
  return tempoChain.id
}

function resolveTempoChain(chainId) {
  if (chainId === tempoChain.id) return tempoChain
  if (chainId === tempoModerato.id) return tempoModerato
  return undefined
}

const tempoClientCache = new Map()

function getTempoClient({ chainId } = {}) {
  if (!config.tempoRpcUrl) return undefined
  const resolvedChainId = Number.isFinite(chainId) ? Number(chainId) : defaultTempoChainId()
  const cacheKey = `${settleAccount ? 'wallet' : 'public'}:${resolvedChainId}`
  if (tempoClientCache.has(cacheKey)) {
    return tempoClientCache.get(cacheKey)
  }
  const chain = resolveTempoChain(resolvedChainId)
  const client = settleAccount
    ? createWalletClient({
        account: settleAccount,
        chain,
        transport: http(config.tempoRpcUrl),
      })
    : createClient({
        chain,
        transport: http(config.tempoRpcUrl),
      })
  tempoClientCache.set(cacheKey, client)
  return client
}

const methods = []
if (baseConfigured && config.tempoCurrency && config.tempoRecipient) {
  const tempoBase = {
    currency: config.tempoCurrency,
    recipient: config.tempoRecipient,
    ...(config.tempoRpcUrl ? { getClient: getTempoClient } : {}),
  }
  methods.push(tempo.charge(tempoBase))
  methods.push(
    tempo.session({
      ...tempoBase,
      store: kvStore,
      sse: true,
      suggestedDeposit: config.tempoSuggestedDeposit,
      waitForConfirmation: false,
    }),
  )
}
if (baseConfigured && config.stripeSecretKey && config.stripeNetworkId) {
  methods.push(
    stripe.charge({
      secretKey: config.stripeSecretKey,
      networkId: config.stripeNetworkId,
      paymentMethodTypes: ['card'],
    }),
  )
}
const gatewayConfigured = baseConfigured && methods.length > 0
const mppx = gatewayConfigured
  ? Mppx.create({
      methods,
      realm: config.realm,
      secretKey: config.secretKey,
    })
  : null
const app = express()
app.disable('x-powered-by')
app.use((_req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff')
  res.setHeader('Referrer-Policy', 'no-referrer')
  res.setHeader('X-Frame-Options', 'DENY')
  next()
})
app.use(express.raw({ type: '*/*', limit: config.bodyLimit }))

function nowMs() {
  return Date.now()
}

function debugLog(...args) {
  return undefined
}

function warnLog(...args) {
  return undefined
}

function makeId(prefix) {
  return `${prefix}_${crypto.randomUUID()}`
}

function getRawBody(req) {
  if (Buffer.isBuffer(req.body)) return req.body
  if (typeof req.body === 'string') return Buffer.from(req.body, 'utf8')
  return Buffer.alloc(0)
}

function parseJsonObject(req) {
  const raw = getRawBody(req)
  if (!raw.length) return {}
  const parsed = JSON.parse(raw.toString('utf8'))
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('JSON body must be an object')
  }
  return parsed
}

function buildRequest(req, signal) {
  const url = `http://${req.headers.host || `127.0.0.1:${config.port}`}${req.originalUrl}`
  const headers = new Headers()
  for (const [key, value] of Object.entries(req.headers)) {
    if (value == null) continue
    if (Array.isArray(value)) {
      for (const item of value) headers.append(key, item)
    } else {
      headers.set(key, String(value))
    }
  }
  const body = ['GET', 'HEAD'].includes(req.method) ? undefined : getRawBody(req)
  return new Request(url, { method: req.method, headers, body: body?.length ? body : undefined, signal })
}

async function sendFetchResponse(res, response) {
  res.status(response.status)
  for (const [key, value] of response.headers.entries()) {
    if (key.toLowerCase() === 'transfer-encoding') continue
    res.setHeader(key, value)
  }
  const isEventStream =
    response.headers.get('content-type')?.toLowerCase().startsWith('text/event-stream') ?? false
  if (isEventStream) {
    res.setHeader('X-Accel-Buffering', 'no')
    res.flushHeaders?.()
  }
  if (!response.body) {
    res.end()
    return
  }
  let chunkIndex = 0
  for await (const chunk of response.body) {
    const buffer = Buffer.from(chunk)
    chunkIndex += 1
    res.write(buffer)
    if (isEventStream) res.flush?.()
  }
  res.end()
}

function toUsdAmountString(amountMicrousd) {
  return (Number(amountMicrousd) / 1_000_000).toFixed(6).replace(/\.?0+$/, '')
}

function extractCredential(req) {
  const header = req.headers.authorization
  if (!header || typeof header !== 'string') return null
  const payment = Credential.extractPaymentScheme(header)
  if (!payment) return null
  return Credential.deserialize(payment)
}

function buildInternalAuthHeaders({ method, path, body, payerSource, paymentMethod, challengeId, paymentReference, requestId }) {
  const ts = String(nowMs())
  const nonce = crypto.randomUUID()
  const bodySha256 = crypto.createHash('sha256').update(body).digest('hex')
  // Every value that Flask reads from these headers is signed (_verify_internal_mpp_request in app.py).
  const canonical = [method.toUpperCase(), path, ts, nonce, bodySha256, payerSource, paymentMethod, challengeId]
    .concat(paymentReference ? [paymentReference] : [])
    .join('\n')
  const signature = crypto
    .createHmac('sha256', config.internalSharedSecret)
    .update(canonical)
    .digest('hex')
  return {
    'Content-Type': 'application/json',
    'X-Request-Id': requestId,
    'X-Pryv-Mpp-Ts': ts,
    'X-Pryv-Mpp-Nonce': nonce,
    'X-Pryv-Mpp-Body-Sha256': bodySha256,
    'X-Pryv-Mpp-Payer-Source': payerSource,
    'X-Pryv-Mpp-Payment-Method': paymentMethod,
    'X-Pryv-Mpp-Challenge-Id': challengeId,
    'X-Pryv-Mpp-Signature': signature,
    ...(paymentReference ? { 'X-Pryv-Mpp-Payment-Reference': paymentReference } : {}),
  }
}

async function fetchInternal({ path, method = 'POST', body = Buffer.alloc(0), payerSource, paymentMethod, challengeId, paymentReference, requestId, signal }) {
  const headers = buildInternalAuthHeaders({
    method,
    path,
    body,
    payerSource,
    paymentMethod,
    challengeId,
    paymentReference,
    requestId,
  })
  const controller = new AbortController()
  const timeout = setTimeout(() => {
    controller.abort(new Error(`internal fetch timed out after ${config.internalFetchTimeoutMs}ms`))
  }, config.internalFetchTimeoutMs)
  const cleanup = () => {
    clearTimeout(timeout)
    if (signal) signal.removeEventListener('abort', onAbort)
  }
  const onAbort = () => controller.abort(signal?.reason)
  if (signal) signal.addEventListener('abort', onAbort, { once: true })
  const startedAt = Date.now()
  debugLog('internal-fetch-start', {
    path,
    method,
    requestId,
    challengeId,
    timeoutMs: config.internalFetchTimeoutMs,
  })
  try {
    const response = await fetch(`http://127.0.0.1:${config.parentProxyPort}${path}`, {
      method,
      headers,
      body: ['GET', 'HEAD'].includes(method.toUpperCase()) ? undefined : body,
      redirect: 'error',
      signal: controller.signal,
    })
    debugLog('internal-fetch-response', {
      path,
      method,
      requestId,
      challengeId,
      status: response.status,
      elapsedMs: Date.now() - startedAt,
    })
    return response
  } catch (error) {
    warnLog('internal-fetch-error', {
      path,
      method,
      requestId,
      challengeId,
      elapsedMs: Date.now() - startedAt,
      error: error instanceof Error ? error.message : String(error),
    })
    throw error
  } finally {
    cleanup()
  }
}

async function syncChannelAudit(channelId, extra = {}) {
  const channel = await channelStore.getChannel(channelId)
  if (!channel) return null
  sql.upsertChannel.run({
    channel_id: channelId,
    payer_source: extra.payerSource || null,
    payment_method: extra.paymentMethod || null,
    last_challenge_id: extra.challengeId || null,
    payer: channel.payer,
    payee: channel.payee,
    chain_id: channel.chainId ?? null,
    escrow_contract: channel.escrowContract ?? null,
    accepted_cumulative: channel.highestVoucherAmount.toString(),
    spent: channel.spent.toString(),
    deposit: channel.deposit.toString(),
    units: channel.units,
    finalized: channel.finalized ? 1 : 0,
    state_json: Json.stringify(channel),
    updated_at: nowMs(),
  })
  return channel
}

function recordSessionAudit({ challengeId, channelId = null, route, paymentMethod, payerSource = null, status, requestPath }) {
  const ts = nowMs()
  sql.upsertSession.run({
    challenge_id: challengeId,
    channel_id: channelId,
    route,
    payment_method: paymentMethod,
    payer_source: payerSource,
    status,
    request_path: requestPath,
    created_at: ts,
    updated_at: ts,
  })
}

function updateSessionStatus(challengeId, status) {
  sql.updateSessionStatus.run(status, nowMs(), challengeId)
}

function recordUsageEvent({
  challengeId = null,
  channelId = null,
  requestId = null,
  route,
  paymentMethod = null,
  payerSource = null,
  amountMicrousd,
  promptTokens = null,
  completionTokens = null,
  totalTokens = null,
  metadata = {},
}) {
  sql.insertUsage.run(
    makeId('usage'),
    challengeId,
    channelId,
    requestId,
    route,
    paymentMethod,
    payerSource,
    Number(amountMicrousd),
    promptTokens,
    completionTokens,
    totalTokens,
    Json.stringify(metadata),
    nowMs(),
  )
}

async function* iterateNdjson(readableStream) {
  const decoder = new TextDecoder()
  let buffer = ''
  for await (const chunk of readableStream) {
    buffer += decoder.decode(chunk, { stream: true })
    while (true) {
      const index = buffer.indexOf('\n')
      if (index === -1) break
      const line = buffer.slice(0, index).trim()
      buffer = buffer.slice(index + 1)
      if (!line) continue
      yield JSON.parse(line)
    }
  }
  const finalLine = buffer.trim()
  if (finalLine) yield JSON.parse(finalLine)
}

function formatSseEvent(event, data) {
  return `event: ${event}\ndata: ${typeof data === 'string' ? data : JSON.stringify(data)}\n\n`
}

function createSessionReceiptObject({
  challengeId,
  channelId,
  acceptedCumulative,
  spent,
  units,
  txHash,
}) {
  return {
    method: 'tempo',
    intent: 'session',
    status: 'success',
    timestamp: new Date().toISOString(),
    reference: channelId,
    challengeId,
    channelId,
    acceptedCumulative: String(acceptedCumulative),
    spent: String(spent),
    ...(units !== undefined ? { units } : {}),
    ...(txHash !== undefined ? { txHash } : {}),
  }
}

function abortPromise(signal) {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve()
    signal?.addEventListener('abort', () => resolve(), { once: true })
  })
}

async function waitForChannelUpdate(channelId, signal) {
  if (signal?.aborted) throw new Error('Aborted while waiting for voucher')
  await Promise.race([channelStore.waitForUpdate(channelId), abortPromise(signal)])
  if (signal?.aborted) throw new Error('Aborted while waiting for voucher')
}

async function deductMicrousd(channelId, amount) {
  let deducted = false
  const channel = await channelStore.updateChannel(channelId, (current) => {
    deducted = false
    if (!current) return null
    const available = current.highestVoucherAmount - current.spent
    if (available >= amount) {
      deducted = true
      return {
        ...current,
        spent: current.spent + amount,
        units: Number(current.units || 0) + Number(amount),
      }
    }
    return current
  })
  if (!channel) throw new Error('channel not found')
  return { ok: deducted, channel }
}

async function chargeMicrousd(channelId, amount, { signal, emitNeedVoucher, ...meta } = {}) {
  const units = BigInt(Math.max(0, Math.trunc(Number(amount || 0))))
  if (units <= 0n) return
  const startedAt = Date.now()
  let result = await deductMicrousd(channelId, units)
  if (!result.ok) {
    emitNeedVoucher?.({
      channelId,
      requiredCumulative: (result.channel.spent + units).toString(),
      acceptedCumulative: result.channel.highestVoucherAmount.toString(),
      deposit: result.channel.deposit.toString(),
    })
    while (!result.ok) {
      await waitForChannelUpdate(channelId, signal)
      result = await deductMicrousd(channelId, units)
    }
  }
  const elapsedMs = Date.now() - startedAt
  const unitsNumber = Number(units)
  if (unitsNumber > 0 && elapsedMs >= 1000) {
    warnLog('charge-microusd-slow', {
      units: unitsNumber,
      elapsedMs,
      ...meta,
    })
    return
  }
  if (unitsNumber > 0 && (elapsedMs >= 100 || unitsNumber >= 50)) {
    debugLog('charge-microusd', {
      units: unitsNumber,
      elapsedMs,
      ...meta,
    })
  }
}

function serializeChatChunk({ id, created, model, delta = {}, finishReason = null }) {
  return JSON.stringify({
    id,
    object: 'chat.completion.chunk',
    created,
    ...(model ? { model } : {}),
    choices: [{ index: 0, delta, finish_reason: finishReason }],
  })
}

function validateChatBody(body) {
  if (!body || typeof body !== 'object') return 'Invalid JSON body'
  if (body.stream !== true) return 'stream=true is required'
  if (!Array.isArray(body.messages) || body.messages.length === 0) return 'messages is required'
  if (typeof body.model !== 'string' || !body.model) return 'model is required'
  return null
}

function validatePreviewBody(body) {
  if (!body || typeof body !== 'object') return 'Invalid JSON body'
  if (!Array.isArray(body.messages) || body.messages.length === 0) return 'messages is required'
  if (typeof body.model !== 'string' || !body.model) return 'model is required'
  return null
}

function validateKeyBody(body) {
  if (!body || typeof body !== 'object') return 'Invalid JSON body'
  const amount = body.usdAmount ?? body.amountUsd ?? body.amount_usd
  if (amount == null || amount === '') return 'usdAmount is required'
  return null
}

function buildChargeEntries(amountMicrousd, description) {
  if (!mppx) throw new Error('MPP gateway is not configured')
  const entries = []
  if (config.tempoCurrency && config.tempoRecipient) {
    entries.push([
      mppx.tempo.charge,
      {
        amount: toUsdAmountString(amountMicrousd),
        currency: config.tempoCurrency,
        recipient: config.tempoRecipient,
        description,
      },
    ])
  }
  if (config.stripeSecretKey && config.stripeNetworkId) {
    entries.push([
      mppx.stripe.charge,
      {
        amount: toUsdAmountString(amountMicrousd),
        currency: 'usd',
        description,
      },
    ])
  }
  if (entries.length === 0) throw new Error('No charge methods configured')
  return entries
}

async function handleChargeRoute(req, res, { amountMicrousd, description, upstreamPath, routeName }) {
  const abortController = new AbortController()
  res.on('close', () => abortController.abort())

  const paymentRequest = buildRequest(req, abortController.signal)
  const handler = mppx.compose(...buildChargeEntries(amountMicrousd, description))
  const result = await handler(paymentRequest)
  if (result.status === 402) {
    await sendFetchResponse(res, result.challenge)
    return
  }

  const credential = extractCredential(req)
  const challengeId = credential?.challenge?.id || makeId('challenge')
  const paymentMethod = credential?.challenge?.method || 'unknown'
  const payerSource = credential?.source || 'unknown'
  recordSessionAudit({
    challengeId,
    channelId: null,
    route: routeName,
    paymentMethod,
    payerSource,
    status: 'verified',
    requestPath: req.originalUrl,
  })

  const requestId = req.headers['x-request-id'] || makeId('req')
  const upstream = await fetchInternal({
    path: upstreamPath,
    method: req.method,
    body: getRawBody(req),
    payerSource,
    paymentMethod,
    challengeId,
    requestId: String(requestId),
    signal: abortController.signal,
  })
  const wrapped = result.withReceipt(
    new Response(upstream.body, {
      status: upstream.status,
      headers: upstream.headers,
    }),
  )
  const paymentReceipt = wrapped.headers.get('Payment-Receipt')
  if (wrapped.ok) {
    recordUsageEvent({
      challengeId,
      requestId: String(requestId),
      route: routeName,
      paymentMethod,
      payerSource,
      amountMicrousd,
      metadata: {
        upstream_path: upstreamPath,
        payment_receipt: paymentReceipt,
      },
    })
  }
  updateSessionStatus(challengeId, wrapped.ok ? 'completed' : 'upstream_error')
  await sendFetchResponse(res, wrapped)
}

async function handleChatRoute(req, res, { isSessionManagementRequest = false } = {}) {
  if (!mppx) {
    res.status(503).json({ error: { message: 'MPP gateway is not configured', code: 'mpp_not_configured' } })
    return
  }
  if (!config.tempoCurrency || !config.tempoRecipient) {
    res.status(500).json({ error: { message: 'Tempo session payments are not configured', code: 'mpp_not_configured' } })
    return
  }

  const abortController = new AbortController()
  res.on('close', () => abortController.abort())

  const paymentRequest = buildRequest(req, abortController.signal)
  const incomingCredential = extractCredential(req)
  const incomingAction = incomingCredential?.payload?.action || null
  const incomingChannelId = incomingCredential?.payload?.channelId || null
  debugLog('chat-request', {
    hasBody: getRawBody(req).length > 0,
    isSessionManagementRequest,
    action: incomingAction,
    channelId: incomingChannelId,
  })
  const result = await mppx.tempo
    .session({
      amount: '0.000001',
      currency: config.tempoCurrency,
      recipient: config.tempoRecipient,
      suggestedDeposit: config.tempoSuggestedDeposit,
      unitType: 'microusd',
      sse: true,
      waitForConfirmation: false,
    })(paymentRequest)
  debugLog('chat-session-response', {
    status: result.status,
    action: incomingAction,
    channelId: incomingChannelId,
  })

  if (result.status === 402) {
    debugLog('chat-response', { status: 402 })
    await sendFetchResponse(res, result.challenge)
    return
  }

  if (isSessionManagementRequest) {
    const managementResponse = result.withReceipt()
    if (managementResponse instanceof Response) {
      debugLog('chat-management-response', { status: managementResponse.status })
      await sendFetchResponse(res, managementResponse)
      return
    }
  }

  const credential = extractCredential(req)
  const payerSource = credential?.source || 'unknown'
  const paymentMethod = credential?.challenge?.method || 'tempo'
  const requestId = String(req.headers['x-request-id'] || makeId('req'))
  const sessionContext = TempoSession.Sse.fromRequest(paymentRequest)
  const requestBody = parseJsonObject(req)
  recordSessionAudit({
    challengeId: sessionContext.challengeId,
    channelId: sessionContext.channelId,
    route: '/mpp/v1/chat/completions',
    paymentMethod,
    payerSource,
    status: 'streaming',
    requestPath: req.originalUrl,
  })
  await syncChannelAudit(sessionContext.channelId, {
    payerSource,
    paymentMethod,
    challengeId: sessionContext.challengeId,
  })

  let upstream
  try {
    upstream = await fetchInternal({
      path: '/internal/mpp/chat',
      method: req.method,
      body: getRawBody(req),
      payerSource,
      paymentMethod,
      challengeId: sessionContext.challengeId,
      paymentReference: sessionContext.channelId,
      requestId,
      signal: abortController.signal,
    })
  } catch (error) {
    updateSessionStatus(sessionContext.challengeId, 'upstream_error')
    const wrapped = result.withReceipt(
      Response.json(
        {
          error: {
            message: 'Internal upstream request failed.',
            code: 'internal_upstream_error',
          },
        },
        { status: 504 },
      ),
    )
    await sendFetchResponse(res, wrapped)
    return
  }
  if (!upstream.ok || !upstream.body) {
    warnLog('chat-upstream-bad-response', {
      challengeId: sessionContext.challengeId,
      channelId: sessionContext.channelId,
      requestId,
      status: upstream.status,
    })
    updateSessionStatus(sessionContext.challengeId, 'upstream_error')
    const wrapped = result.withReceipt(
      new Response(upstream.body, {
        status: upstream.status,
        headers: upstream.headers,
      }),
    )
    await sendFetchResponse(res, wrapped)
    return
  }

  const created = Math.floor(Date.now() / 1000)
  const responseId = `chatcmpl-${crypto.randomUUID()}`
  const encoder = new TextEncoder()
  const streamBody = new ReadableStream({
    async start(controller) {
    let promptTokens = 0
    let completionTokens = 0
    let inputMicrousd = 0
    let outputMicrousd = 0
    let sentRole = false
    let deltaCount = 0
    let doneEventSeen = false
    let firstDeltaElapsedMs = null
    let lastAuditSyncMs = Date.now()
    let responseModel = typeof requestBody.model === 'string' ? requestBody.model : null
    const streamStartedAt = Date.now()
    const emit = (event, data) =>
      controller.enqueue(encoder.encode(formatSseEvent(event, data)))

    try {
      debugLog('chat-stream-start', {
        challengeId: sessionContext.challengeId,
        channelId: sessionContext.channelId,
        requestId,
        model: responseModel,
      })
      for await (const event of iterateNdjson(upstream.body)) {
        if (!event || typeof event !== 'object') continue

        if (event.type === 'input_charge') {
          promptTokens = Number(event.prompt_tokens || 0)
          inputMicrousd = Number(event.input_microusd || 0)
          if (event.model_id) responseModel = event.model_id
          debugLog('chat-input-charge', {
            challengeId: sessionContext.challengeId,
            channelId: sessionContext.channelId,
            requestId,
            promptTokens,
            inputMicrousd,
          })
          if (inputMicrousd > 0) {
            await chargeMicrousd(sessionContext.channelId, inputMicrousd, {
              signal: abortController.signal,
              emitNeedVoucher: (payload) => emit('payment-need-voucher', payload),
              stage: 'input',
              challengeId: sessionContext.challengeId,
              channelId: sessionContext.channelId,
              requestId,
            })
            await syncChannelAudit(sessionContext.channelId, {
              payerSource,
              paymentMethod,
              challengeId: sessionContext.challengeId,
            })
          }
          if (!sentRole) {
            emit('message', serializeChatChunk({
              id: responseId,
              created,
              model: responseModel,
              delta: { role: 'assistant' },
            }))
            sentRole = true
          }
          continue
        }

        if (event.type === 'delta') {
          const deltaMicrousd = Number(event.output_microusd || 0)
          if (deltaMicrousd > 0) {
            await chargeMicrousd(sessionContext.channelId, deltaMicrousd, {
              signal: abortController.signal,
              emitNeedVoucher: (payload) => emit('payment-need-voucher', payload),
              stage: 'delta',
              challengeId: sessionContext.challengeId,
              channelId: sessionContext.channelId,
              requestId,
            })
            const nowSyncMs = Date.now()
            if (nowSyncMs - lastAuditSyncMs >= 1000) {
              await syncChannelAudit(sessionContext.channelId, {
                payerSource,
                paymentMethod,
                challengeId: sessionContext.challengeId,
              })
              lastAuditSyncMs = nowSyncMs
            }
          }
          deltaCount += 1
          completionTokens += Number(event.output_tokens || 0)
          outputMicrousd += deltaMicrousd
          if (firstDeltaElapsedMs == null) {
            firstDeltaElapsedMs = Date.now() - streamStartedAt
            debugLog('chat-first-delta', {
              challengeId: sessionContext.challengeId,
              channelId: sessionContext.channelId,
              requestId,
              firstDeltaElapsedMs,
              deltaMicrousd,
              deltaTokens: Number(event.output_tokens || 0),
              deltaChars: String(event.text || '').length,
            })
          } else if (deltaCount <= 3 || deltaCount === 10) {
            debugLog('chat-delta', {
              challengeId: sessionContext.challengeId,
              channelId: sessionContext.channelId,
              requestId,
              deltaCount,
              deltaMicrousd,
              deltaTokens: Number(event.output_tokens || 0),
              deltaChars: String(event.text || '').length,
            })
          }
          emit('message', serializeChatChunk({
            id: responseId,
            created,
            model: responseModel,
            delta: { content: event.text || '' },
          }))
          continue
        }

        if (event.type === 'done') {
          doneEventSeen = true
          if (Number.isFinite(Number(event.total_output_tokens))) {
            completionTokens = Math.max(completionTokens, Number(event.total_output_tokens || 0))
          }
          if (Number.isFinite(Number(event.total_output_microusd))) {
            outputMicrousd = Math.max(outputMicrousd, Number(event.total_output_microusd || 0))
          }
          debugLog('chat-done-event', {
            challengeId: sessionContext.challengeId,
            channelId: sessionContext.channelId,
            requestId,
            finishReason: event.finish_reason || 'stop',
            completionTokens,
            outputMicrousd,
            deltaCount,
            elapsedMs: Date.now() - streamStartedAt,
          })
          break
        }

        if (event.type === 'error') {
          updateSessionStatus(sessionContext.challengeId, 'upstream_error')
          warnLog('chat-upstream-error', {
            challengeId: sessionContext.challengeId,
            channelId: sessionContext.channelId,
            requestId,
            deltaCount,
            error: event.message || 'Internal error',
            code: event.code || 'internal_error',
          })
          emit('message', JSON.stringify({
            error: {
              message: event.message || 'Internal error',
              type: 'server_error',
              code: event.code || 'internal_error',
            },
          }))
          emit('message', '[DONE]')
          return
        }
      }

      if (!doneEventSeen) {
        warnLog('chat-upstream-ended-without-done', {
          challengeId: sessionContext.challengeId,
          channelId: sessionContext.channelId,
          requestId,
          deltaCount,
          elapsedMs: Date.now() - streamStartedAt,
        })
      }
      const finalChannel = await syncChannelAudit(sessionContext.channelId, {
        payerSource,
        paymentMethod,
        challengeId: sessionContext.challengeId,
      })
      debugLog('chat-stream-complete', {
        challengeId: sessionContext.challengeId,
        channelId: sessionContext.channelId,
        requestId,
        elapsedMs: Date.now() - streamStartedAt,
        deltaCount,
        doneEventSeen,
        firstDeltaElapsedMs,
        promptTokens,
        completionTokens,
        inputMicrousd,
        outputMicrousd,
        acceptedCumulative: finalChannel?.highestVoucherAmount?.toString() || null,
        spent: finalChannel?.spent?.toString() || null,
      })
      emit('message', serializeChatChunk({
        id: responseId,
        created,
        model: responseModel,
        delta: {},
        finishReason: 'stop',
      }))
      emit('pryv.usage', {
        type: 'pryv.usage',
        prompt_tokens: promptTokens,
        completion_tokens: completionTokens,
        total_tokens: promptTokens + completionTokens,
        input_microusd: inputMicrousd,
        output_microusd: outputMicrousd,
        total_microusd: inputMicrousd + outputMicrousd,
      })

      recordUsageEvent({
        challengeId: sessionContext.challengeId,
        channelId: sessionContext.channelId,
        requestId,
        route: '/mpp/v1/chat/completions',
        paymentMethod,
        payerSource,
        amountMicrousd: inputMicrousd + outputMicrousd,
        promptTokens,
        completionTokens,
        totalTokens: promptTokens + completionTokens,
        metadata: {
          accepted_cumulative: finalChannel?.highestVoucherAmount?.toString() || null,
          spent: finalChannel?.spent?.toString() || null,
          units: finalChannel?.units ?? null,
        },
      })
      updateSessionStatus(sessionContext.challengeId, 'completed')
      emit(
        'payment-receipt',
        createSessionReceiptObject({
          challengeId: sessionContext.challengeId,
          channelId: sessionContext.channelId,
          acceptedCumulative: finalChannel?.highestVoucherAmount?.toString() || '0',
          spent: finalChannel?.spent?.toString() || '0',
          units: finalChannel?.units ?? 0,
        }),
      )
      emit('message', '[DONE]')
    } catch (error) {
      updateSessionStatus(sessionContext.challengeId, 'stream_error')
      warnLog('chat-stream-error', {
        challengeId: sessionContext.challengeId,
        channelId: sessionContext.channelId,
        requestId,
        elapsedMs: Date.now() - streamStartedAt,
        deltaCount,
        doneEventSeen,
        firstDeltaElapsedMs,
        promptTokens,
        completionTokens,
        inputMicrousd,
        outputMicrousd,
        error: error instanceof Error ? error.message : String(error),
      })
      emit('message', JSON.stringify({
        error: {
          message: 'Internal server error',
          type: 'server_error',
          code: 'internal_error',
        },
      }))
      emit('message', '[DONE]')
    } finally {
      controller.close()
    }
    },
  })

  const response = new Response(streamBody, {
    headers: {
      'Content-Type': 'text/event-stream; charset=utf-8',
      'Cache-Control': 'no-cache, no-transform',
      Connection: 'keep-alive',
    },
  })
  await sendFetchResponse(res, response)
}

app.get('/health', async (_req, res) => {
  res.json({
    ok: true,
    gateway: 'mpp',
    configured: gatewayConfigured,
    settlementConfigured: Boolean(config.tempoRpcUrl && settleAccount),
  })
})

app.get('/mpp/v1/models', async (req, res) => {
  if (!baseConfigured) {
    res.status(503).json({ error: { message: 'MPP gateway is not configured', code: 'mpp_not_configured' } })
    return
  }
  const requestId = String(req.headers['x-request-id'] || makeId('req'))
  const upstream = await fetchInternal({
    path: '/internal/mpp/models',
    method: 'GET',
    body: Buffer.alloc(0),
    payerSource: 'mpp-gateway',
    paymentMethod: 'none',
    challengeId: 'free-models',
    requestId,
  })
  await sendFetchResponse(res, upstream)
})

app.get('/mpp/v1/chat/completions/capabilities', async (req, res) => {
  if (!baseConfigured) {
    res.status(503).json({ error: { message: 'MPP gateway is not configured', code: 'mpp_not_configured' } })
    return
  }
  const requestId = String(req.headers['x-request-id'] || makeId('req'))
  const upstream = await fetchInternal({
    path: '/internal/mpp/chat/capabilities',
    method: 'GET',
    body: Buffer.alloc(0),
    payerSource: 'mpp-gateway',
    paymentMethod: 'none',
    challengeId: 'free-chat-capabilities',
    requestId,
  })
  await sendFetchResponse(res, upstream)
})

app.post('/mpp/v1/pii/preview', async (req, res) => {
  if (!mppx) {
    res.status(503).json({ error: { message: 'MPP gateway is not configured', code: 'mpp_not_configured' } })
    return
  }
  try {
    const body = parseJsonObject(req)
    const validationError = validatePreviewBody(body)
    if (validationError) {
      res.status(400).json({ error: { message: validationError, code: 'invalid_params' } })
      return
    }
    await handleChargeRoute(req, res, {
      amountMicrousd: 50_000,
      description: 'Pryv PII preview',
      upstreamPath: '/internal/mpp/preview',
      routeName: '/mpp/v1/pii/preview',
    })
  } catch (error) {
    res.status(400).json({ error: { message: error.message, code: 'invalid_params' } })
  }
})

app.post('/mpp/api/v1/keys', async (req, res) => {
  if (!mppx) {
    res.status(503).json({ error: { message: 'MPP gateway is not configured', code: 'mpp_not_configured' } })
    return
  }
  try {
    const body = parseJsonObject(req)
    const validationError = validateKeyBody(body)
    if (validationError) {
      res.status(400).json({ error: { message: validationError, code: 'invalid_params' } })
      return
    }
    const usdAmount = Number(body.usdAmount ?? body.amountUsd ?? body.amount_usd)
    const amountMicrousd = Math.round(usdAmount * 1_000_000)
    await handleChargeRoute(req, res, {
      amountMicrousd,
      description: 'Pryv API key purchase',
      upstreamPath: '/internal/mpp/issue-key',
      routeName: '/mpp/api/v1/keys',
    })
  } catch (error) {
    res.status(400).json({ error: { message: error.message, code: 'invalid_params' } })
  }
})

app.post('/mpp/v1/chat/completions', async (req, res) => {
  try {
    const hasBody = getRawBody(req).length > 0
    const credential = extractCredential(req)
    const isSessionManagementRequest = Boolean(credential && !hasBody)

    if (!isSessionManagementRequest) {
      const body = parseJsonObject(req)
      const validationError = validateChatBody(body)
      if (validationError) {
        res.status(400).json({ error: { message: validationError, code: 'invalid_params' } })
        return
      }
    }
    await handleChatRoute(req, res, { isSessionManagementRequest })
  } catch (error) {
    res.status(400).json({ error: { message: error.message, code: 'invalid_params' } })
  }
})

let settlementTimer = null
let settlingDirtyChannels = false

async function settleDirtyChannels() {
  if (!settleAccount || settlingDirtyChannels) return
  settlingDirtyChannels = true
  try {
    const rows = sql.selectDirtyChannels.all()
    for (const row of rows) {
      const settlementId = makeId('settlement')
      const startedAt = nowMs()
      try {
        let chainId = Number.isFinite(row.chain_id) ? Number(row.chain_id) : undefined
        let escrowContract = typeof row.escrow_contract === 'string' && row.escrow_contract ? row.escrow_contract : undefined
        if ((!chainId || !escrowContract) && typeof row.state_json === 'string' && row.state_json) {
          try {
            const state = Json.parse(row.state_json)
            if (!chainId && Number.isFinite(state?.chainId)) chainId = Number(state.chainId)
            if (!escrowContract && typeof state?.escrowContract === 'string' && state.escrowContract) {
              escrowContract = state.escrowContract
            }
          } catch {}
        }
        const tempoClient = getTempoClient({ chainId })
        if (!tempoClient) throw new Error('Missing Tempo RPC client for settlement.')
        const txHash = await tempo.settle(channelStore, tempoClient, row.channel_id, {
          feePayer: settleAccount,
          ...(escrowContract ? { escrowContract } : {}),
        })
        const channel = await channelStore.getChannel(row.channel_id)
        sql.insertSettlement.run(
          settlementId,
          row.channel_id,
          row.accepted_cumulative,
          txHash,
          'success',
          null,
          startedAt,
          nowMs(),
        )
        sql.markChannelSettled.run(
          channel?.highestVoucherAmount?.toString() || row.accepted_cumulative,
          txHash,
          nowMs(),
          row.channel_id,
        )
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error)
        const detail =
          !settleAccountMatchesRecipient && /execution reverted/i.test(message)
            ? `${message}\nPossible cause: MPP_TEMPO_SETTLER_PRIVATE_KEY does not control MPP_TEMPO_RECIPIENT, and Tempo settle() must be sent by the payee account.`
            : message
        sql.insertSettlement.run(
          settlementId,
          row.channel_id,
          row.accepted_cumulative,
          null,
          'error',
          detail,
          startedAt,
          nowMs(),
        )
      }
    }
  } finally {
    settlingDirtyChannels = false
  }
}

settlementTimer = setInterval(() => {
  settleDirtyChannels().catch(() => {})
}, config.settlementIntervalMs)

const server = app.listen(config.port, '127.0.0.1')

async function shutdown() {
  if (settlementTimer) clearInterval(settlementTimer)
  try {
    await settleDirtyChannels()
  } catch {}
  await new Promise((resolve) => server.close(resolve))
  db.close()
  process.exit(0)
}

process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)
