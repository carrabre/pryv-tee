import crypto from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import {createRequire} from 'node:module'
import {fileURLToPath} from 'node:url'

const require = createRequire(import.meta.url)

function loadExternalDependency(specifier) {
  try {
    return require(specifier)
  } catch (error) {
    const message =
      error instanceof Error ? error.message : `Unable to load ${specifier}`
    throw new Error(
      `Missing dependency ${specifier}. This helper expects ../pryv-chat-ui/node_modules to be present. ${message}`,
    )
  }
}

const {xchacha20poly1305} = loadExternalDependency('../../pryv-chat-ui/node_modules/@noble/ciphers/chacha')
const {hkdf} = loadExternalDependency('../../pryv-chat-ui/node_modules/@panva/hkdf')
const {privateKeyToAccount} = loadExternalDependency('../../pryv-chat-ui/node_modules/viem/accounts')

export const FIXTURE_PATH = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '..',
  'test_data',
  'encrypted_chat_e2e_fixture.json',
)

export const ENCRYPTED_CHAT_CONSTANTS = {
  hkdf: 'sha256',
  algorithm: 'xchacha20poly1305',
  encoding: 'base64url',
  wrapInfo: 'pryv/chat-wrap/v1',
  keyWrapAad: 'pryv/chat-key-wrap/v1',
  messageAad: 'pryv/chat-message/v1',
  historyAad: 'pryv/chat-history/v1',
  walletHashSalt: 'wallet-salt',
  wrapSalt: 'fixture-wrap-salt-v1',
}

const FIXTURE_TIMESTAMPS = {
  createdAt: 1760000000000,
  updatedAt: 1760000005000,
}

const FIXTURE_IDS = {
  chatId: 'chat-encrypted-e2e-fixture-1234567890',
  userMessageId: 'msg-user-encrypted-e2e-fixture-1234567890',
  assistantMessageId: 'msg-assistant-encrypted-e2e-fixture-1234567890',
  historyItemId: 'chat-encrypted-e2e-fixture-1234567890',
}

const FIXTURE_NONCES = {
  keyWrap: Buffer.from('000102030405060708090a0b0c0d0e0f1011121314151617', 'hex'),
  userMessage: Buffer.from('18191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f', 'hex'),
  assistantMessage: Buffer.from('303132333435363738393a3b3c3d3e3f4041424344454647', 'hex'),
  assistantSummary: Buffer.from('48494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f', 'hex'),
  piiParameters: Buffer.from('606162636465666768696a6b6c6d6e6f7071727374757677', 'hex'),
  historyTitle: Buffer.from('78797a7b7c7d7e7f808182838485868788898a8b8c8d8e8f', 'hex'),
}

const FIXTURE_WALLETS = {
  walletA: {
    privateKey: `0x${'11'.repeat(32)}`,
    ownedSecretHex: `${'11'.repeat(32)}`,
  },
  walletB: {
    privateKey: `0x${'22'.repeat(32)}`,
    ownedSecretHex: `${'22'.repeat(32)}`,
  },
}

const FIXTURE_CHAT_KEY_HEX = `${'33'.repeat(32)}`

const FIXTURE_PLAINTEXT = {
  sentinel: 'SENTINEL_ENCRYPTED_CHAT_FIXTURE_7f6d6fb0',
  userMessage:
    'SENTINEL_ENCRYPTED_CHAT_FIXTURE_7f6d6fb0 user payload for Ada Lovelace at ada@example.com.',
  assistantMessage:
    'SENTINEL_ENCRYPTED_CHAT_FIXTURE_7f6d6fb0 assistant reply visible only after decrypt.',
  assistantSummary: 'Encrypted fixture reply summary',
  historyTitle: 'Encrypted Fixture Chat',
  piiParameters: {
    '<EMAIL_0>': 'ada@example.com',
    '<PERSON_0>': 'Ada Lovelace',
  },
}

function b64u(buffer) {
  return Buffer.from(buffer).toString('base64url')
}

function hexToBuffer(hex) {
  return Buffer.from(hex.replace(/^0x/i, ''), 'hex')
}

function sha256Hex(value) {
  return crypto.createHash('sha256').update(value).digest('hex')
}

function walletFromPrivateKey(privateKey) {
  const account = privateKeyToAccount(privateKey)
  return {
    account,
    address: account.address.toLowerCase(),
    privateKey,
    ownedSecretHex: privateKey.replace(/^0x/i, '').toLowerCase(),
  }
}

export function makeAccountFromPrivateKey(privateKey) {
  return privateKeyToAccount(privateKey)
}

export async function deriveUserWrapKey({
  walletOwnedSecretHex,
  salt = ENCRYPTED_CHAT_CONSTANTS.wrapSalt,
  info = ENCRYPTED_CHAT_CONSTANTS.wrapInfo,
}) {
  const derived = await hkdf(
    ENCRYPTED_CHAT_CONSTANTS.hkdf,
    hexToBuffer(walletOwnedSecretHex),
    Buffer.from(salt, 'utf8'),
    Buffer.from(info, 'utf8'),
    32,
  )
  return Buffer.from(derived)
}

export function encryptEnvelope({plaintext, key, aad, nonce}) {
  const cipher = xchacha20poly1305(Buffer.from(key), Buffer.from(nonce), Buffer.from(aad))
  const ciphertext = Buffer.from(cipher.encrypt(Buffer.from(plaintext)))
  return {
    algorithm: ENCRYPTED_CHAT_CONSTANTS.algorithm,
    nonce: b64u(nonce),
    ciphertext: b64u(ciphertext),
    aad: b64u(aad),
  }
}

export function decryptEnvelope({envelope, key, aad}) {
  if (!envelope || envelope.algorithm !== ENCRYPTED_CHAT_CONSTANTS.algorithm) {
    throw new Error('Unsupported encrypted envelope')
  }
  const nonce = Buffer.from(envelope.nonce, 'base64url')
  const ciphertext = Buffer.from(envelope.ciphertext, 'base64url')
  const additionalData = aad ? Buffer.from(aad) : Buffer.from(envelope.aad, 'base64url')
  const cipher = xchacha20poly1305(Buffer.from(key), nonce, additionalData)
  return Buffer.from(cipher.decrypt(ciphertext))
}

export function wrapChatKey({chatKey, userWrapKey, nonce}) {
  const envelope = encryptEnvelope({
    plaintext: chatKey,
    key: userWrapKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.keyWrapAad, 'utf8'),
    nonce,
  })
  return {
    algorithm: envelope.algorithm,
    nonce: envelope.nonce,
    wrappedKey: envelope.ciphertext,
    aad: envelope.aad,
  }
}

export function unwrapChatKey({envelope, userWrapKey}) {
  const ciphertext = envelope?.wrappedKey ?? envelope?.wrapped_key ?? envelope?.ciphertext
  if (typeof ciphertext !== 'string' || !ciphertext) {
    throw new Error('Missing wrapped key ciphertext')
  }
  return decryptEnvelope({
    envelope: {
      algorithm: envelope.algorithm,
      nonce: envelope.nonce,
      ciphertext,
      aad: envelope.aad,
    },
    key: userWrapKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.keyWrapAad, 'utf8'),
  })
}

export function buildTeeAuthMessage(action, options = {}) {
  const nonce =
    typeof options.nonce === 'string' && options.nonce.trim()
      ? options.nonce.trim()
      : crypto.randomUUID()
  const timestamp =
    typeof options.timestamp === 'string' && options.timestamp.trim()
      ? options.timestamp.trim()
      : new Date().toISOString()
  return ['Pryv TEE', `action=${action}`, `nonce=${nonce}`, `ts=${timestamp}`].join(' | ')
}

export async function signTeeAuthMessage(account, action, options) {
  const message = buildTeeAuthMessage(action, options)
  const signature = await account.signMessage({message})
  return {message, signature}
}

function buildExpectedUserHash(walletAddress) {
  return sha256Hex(`${ENCRYPTED_CHAT_CONSTANTS.walletHashSalt}${walletAddress.toLowerCase()}`)
}

export async function buildFixture() {
  const walletA = walletFromPrivateKey(FIXTURE_WALLETS.walletA.privateKey)
  const walletB = walletFromPrivateKey(FIXTURE_WALLETS.walletB.privateKey)
  const walletAWrapKey = await deriveUserWrapKey({
    walletOwnedSecretHex: walletA.ownedSecretHex,
  })
  const chatKey = hexToBuffer(FIXTURE_CHAT_KEY_HEX)
  const wrappedChatKeyEnvelope = wrapChatKey({
    chatKey,
    userWrapKey: walletAWrapKey,
    nonce: FIXTURE_NONCES.keyWrap,
  })

  const userMessageEnvelope = encryptEnvelope({
    plaintext: Buffer.from(FIXTURE_PLAINTEXT.userMessage, 'utf8'),
    key: chatKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.messageAad, 'utf8'),
    nonce: FIXTURE_NONCES.userMessage,
  })
  const assistantMessageEnvelope = encryptEnvelope({
    plaintext: Buffer.from(FIXTURE_PLAINTEXT.assistantMessage, 'utf8'),
    key: chatKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.messageAad, 'utf8'),
    nonce: FIXTURE_NONCES.assistantMessage,
  })
  const assistantSummaryEnvelope = encryptEnvelope({
    plaintext: Buffer.from(FIXTURE_PLAINTEXT.assistantSummary, 'utf8'),
    key: chatKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.messageAad, 'utf8'),
    nonce: FIXTURE_NONCES.assistantSummary,
  })
  const piiParametersEnvelope = encryptEnvelope({
    plaintext: Buffer.from(JSON.stringify(FIXTURE_PLAINTEXT.piiParameters), 'utf8'),
    key: chatKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.messageAad, 'utf8'),
    nonce: FIXTURE_NONCES.piiParameters,
  })
  const historyTitleEnvelope = encryptEnvelope({
    plaintext: Buffer.from(FIXTURE_PLAINTEXT.historyTitle, 'utf8'),
    key: chatKey,
    aad: Buffer.from(ENCRYPTED_CHAT_CONSTANTS.historyAad, 'utf8'),
    nonce: FIXTURE_NONCES.historyTitle,
  })

  return {
    version: 1,
    constants: ENCRYPTED_CHAT_CONSTANTS,
    ids: FIXTURE_IDS,
    timestamps: FIXTURE_TIMESTAMPS,
    wallets: {
      walletA: {
        address: walletA.address,
        privateKey: walletA.privateKey,
        ownedSecretHex: walletA.ownedSecretHex,
        expectedUserHash: buildExpectedUserHash(walletA.address),
      },
      walletB: {
        address: walletB.address,
        privateKey: walletB.privateKey,
        ownedSecretHex: walletB.ownedSecretHex,
        expectedUserHash: buildExpectedUserHash(walletB.address),
      },
    },
    generatedChatKeyHex: FIXTURE_CHAT_KEY_HEX,
    wrappedChatKeyEnvelope,
    encryptedValues: {
      userMessage: userMessageEnvelope,
      assistantMessage: assistantMessageEnvelope,
      assistantSummary: assistantSummaryEnvelope,
      piiParameters: piiParametersEnvelope,
      historyTitle: historyTitleEnvelope,
    },
    expectedPlaintext: FIXTURE_PLAINTEXT,
    documents: {
      chat: {
        version: 2,
        chatId: FIXTURE_IDS.chatId,
        revision: 1,
        createdAt: FIXTURE_TIMESTAMPS.createdAt,
        updatedAt: FIXTURE_TIMESTAMPS.updatedAt,
        encryption: wrappedChatKeyEnvelope,
        messages: [
          {
            id: FIXTURE_IDS.userMessageId,
            role: 'user',
            createdAt: FIXTURE_TIMESTAMPS.createdAt,
            content: userMessageEnvelope,
          },
          {
            id: FIXTURE_IDS.assistantMessageId,
            role: 'assistant',
            createdAt: FIXTURE_TIMESTAMPS.updatedAt,
            content: assistantMessageEnvelope,
            summary: assistantSummaryEnvelope,
          },
        ],
        piiParameters: piiParametersEnvelope,
      },
      chatHistory: {
        version: 2,
        revision: 1,
        createdAt: FIXTURE_TIMESTAMPS.createdAt,
        updatedAt: FIXTURE_TIMESTAMPS.updatedAt,
        encryption: wrappedChatKeyEnvelope,
        items: [
          {
            id: FIXTURE_IDS.historyItemId,
            createdAt: FIXTURE_TIMESTAMPS.createdAt,
            updatedAt: FIXTURE_TIMESTAMPS.updatedAt,
            isPinned: false,
            pinnedAt: null,
            title: historyTitleEnvelope,
          },
        ],
      },
    },
  }
}

export async function loadFixture() {
  const raw = await fs.readFile(FIXTURE_PATH, 'utf8')
  return JSON.parse(raw)
}
