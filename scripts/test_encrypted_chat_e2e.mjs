import assert from 'node:assert/strict'
import crypto from 'node:crypto'

import {
  decryptEnvelope,
  deriveUserWrapKey,
  loadFixture,
  makeAccountFromPrivateKey,
  signTeeAuthMessage,
  unwrapChatKey,
} from './encrypted_chat_fixture_common.mjs'

function parseArgs(argv) {
  const defaults = {
    baseUrl: process.env.ENCRYPTED_CHAT_E2E_BASE_URL || 'http://127.0.0.1:5001',
    expectPromptAccepted: false,
    skipBackend: false,
  }

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index]
    if (arg === '--baseUrl') {
      defaults.baseUrl = String(argv[index + 1] || '').trim()
      index += 1
    } else if (arg === '--expectPromptAccepted') {
      defaults.expectPromptAccepted = true
    } else if (arg === '--skipBackend') {
      defaults.skipBackend = true
    } else if (arg === '--help' || arg === '-h') {
      process.stdout.write(
        [
          'Usage: node scripts/test_encrypted_chat_e2e.mjs [options]',
          '',
          'Options:',
          `  --baseUrl               Backend base URL (default ${defaults.baseUrl})`,
          '  --expectPromptAccepted  Fail unless encrypted async /prompt returns 202',
          '  --skipBackend           Only verify the shared fixture crypto locally',
          '',
        ].join('\n'),
      )
      process.exit(0)
    }
  }

  defaults.baseUrl = defaults.baseUrl.replace(/\/+$/, '')
  return defaults
}

function logStep(label, details) {
  const payload = details == null ? '' : ` ${JSON.stringify(details)}`
  process.stdout.write(`${label}${payload}\n`)
}

function mutateBase64url(value) {
  const bytes = Buffer.from(value, 'base64url')
  bytes[0] ^= 0x01
  return bytes.toString('base64url')
}

function makeJsonRequestOptions({method, body, headers}) {
  const requestHeaders = new Headers(headers || {})
  if (body != null && !requestHeaders.has('content-type')) {
    requestHeaders.set('content-type', 'application/json')
  }
  if (!requestHeaders.has('accept')) {
    requestHeaders.set('accept', 'application/json')
  }
  return {
    method,
    headers: requestHeaders,
    body: body != null ? JSON.stringify(body) : undefined,
  }
}

async function requestJson(url, options) {
  const response = await fetch(url, options)
  const text = await response.text().catch(() => '')
  let json = null
  try {
    json = text ? JSON.parse(text) : null
  } catch {}
  return {response, text, json}
}

async function buildAuthHeaders(wallet, action) {
  const {message, signature} = await signTeeAuthMessage(wallet.account, action)
  return {
    'x-wallet-address': wallet.address,
    'x-pryv-tee-auth-message': message,
    'x-pryv-tee-auth-signature': signature,
  }
}

function assertOpaqueDocument(document, sentinel) {
  const serialized = JSON.stringify(document)
  assert.equal(serialized.includes(sentinel), false, 'ciphertext document leaked plaintext sentinel')
}

async function buildUserHashUrl(baseUrl, wallet) {
  const {message, signature} = await signTeeAuthMessage(wallet.account, 'user_hash')
  const search = new URLSearchParams({
    walletAddress: wallet.address,
    message,
    signature,
  })
  return `${baseUrl}/user-hash?${search.toString()}`
}

async function verifyLocalFixtureCrypto(fixture) {
  const walletA = fixture.wallets.walletA
  const walletB = fixture.wallets.walletB
  const walletAWrapKey = await deriveUserWrapKey({
    walletOwnedSecretHex: walletA.ownedSecretHex,
    salt: fixture.constants.wrapSalt,
    info: fixture.constants.wrapInfo,
  })
  const walletBWrapKey = await deriveUserWrapKey({
    walletOwnedSecretHex: walletB.ownedSecretHex,
    salt: fixture.constants.wrapSalt,
    info: fixture.constants.wrapInfo,
  })

  const chatKey = unwrapChatKey({
    envelope: fixture.wrappedChatKeyEnvelope,
    userWrapKey: walletAWrapKey,
  })

  const userMessage = decryptEnvelope({
    envelope: fixture.encryptedValues.userMessage,
    key: chatKey,
    aad: Buffer.from(fixture.constants.messageAad, 'utf8'),
  }).toString('utf8')
  const assistantMessage = decryptEnvelope({
    envelope: fixture.encryptedValues.assistantMessage,
    key: chatKey,
    aad: Buffer.from(fixture.constants.messageAad, 'utf8'),
  }).toString('utf8')
  const assistantSummary = decryptEnvelope({
    envelope: fixture.encryptedValues.assistantSummary,
    key: chatKey,
    aad: Buffer.from(fixture.constants.messageAad, 'utf8'),
  }).toString('utf8')
  const historyTitle = decryptEnvelope({
    envelope: fixture.encryptedValues.historyTitle,
    key: chatKey,
    aad: Buffer.from(fixture.constants.historyAad, 'utf8'),
  }).toString('utf8')
  const piiParameters = JSON.parse(
    decryptEnvelope({
      envelope: fixture.encryptedValues.piiParameters,
      key: chatKey,
      aad: Buffer.from(fixture.constants.messageAad, 'utf8'),
    }).toString('utf8'),
  )

  assert.equal(userMessage, fixture.expectedPlaintext.userMessage)
  assert.equal(assistantMessage, fixture.expectedPlaintext.assistantMessage)
  assert.equal(assistantSummary, fixture.expectedPlaintext.assistantSummary)
  assert.equal(historyTitle, fixture.expectedPlaintext.historyTitle)
  assert.deepEqual(piiParameters, fixture.expectedPlaintext.piiParameters)

  assert.throws(() => {
    unwrapChatKey({
      envelope: fixture.wrappedChatKeyEnvelope,
      userWrapKey: walletBWrapKey,
    })
  })

  const tamperedEnvelope = {
    ...fixture.encryptedValues.assistantMessage,
    ciphertext: mutateBase64url(fixture.encryptedValues.assistantMessage.ciphertext),
  }
  assert.throws(() => {
    decryptEnvelope({
      envelope: tamperedEnvelope,
      key: chatKey,
      aad: Buffer.from(fixture.constants.messageAad, 'utf8'),
    })
  })

  assertOpaqueDocument(fixture.documents.chat, fixture.expectedPlaintext.sentinel)
  assertOpaqueDocument(fixture.documents.chatHistory, fixture.expectedPlaintext.sentinel)

  logStep('fixture.crypto.ok', {
    walletAUserHash: walletA.expectedUserHash,
    walletBUserHash: walletB.expectedUserHash,
    sentinel: fixture.expectedPlaintext.sentinel,
  })
}

async function verifyBackend(baseUrl, fixture, {expectPromptAccepted}) {
  const walletA = fixture.wallets.walletA
  const walletB = fixture.wallets.walletB

  const userHashA = await requestJson(
    await buildUserHashUrl(baseUrl, walletA),
    {method: 'GET', headers: {accept: 'application/json'}},
  )
  assert.equal(userHashA.response.ok, true, `wallet A /user-hash failed: ${userHashA.text}`)
  assert.equal(userHashA.json?.userHash ?? userHashA.json?.user_hash ?? userHashA.json?.userId, walletA.expectedUserHash)

  const userHashB = await requestJson(
    await buildUserHashUrl(baseUrl, walletB),
    {method: 'GET', headers: {accept: 'application/json'}},
  )
  assert.equal(userHashB.response.ok, true, `wallet B /user-hash failed: ${userHashB.text}`)
  assert.equal(userHashB.json?.userHash ?? userHashB.json?.user_hash ?? userHashB.json?.userId, walletB.expectedUserHash)

  logStep('backend.user_hash.ok', {
    walletAUserHash: walletA.expectedUserHash,
    walletBUserHash: walletB.expectedUserHash,
  })

  const chatWriteHeaders = await buildAuthHeaders(walletA, 'chat_write')
  const chatPut = await requestJson(
    `${baseUrl}/v2/chat`,
    makeJsonRequestOptions({
      method: 'PUT',
      headers: chatWriteHeaders,
      body: {
        userId: walletA.expectedUserHash,
        chatId: fixture.documents.chat.chatId,
        document: fixture.documents.chat,
      },
    }),
  )
  assert.equal(chatPut.response.ok, true, `/v2/chat PUT failed: ${chatPut.text}`)

  const historyWriteHeaders = await buildAuthHeaders(walletA, 'chat_history_write')
  const historyPut = await requestJson(
    `${baseUrl}/v2/chat-history`,
    makeJsonRequestOptions({
      method: 'PUT',
      headers: historyWriteHeaders,
      body: {
        userId: walletA.expectedUserHash,
        document: fixture.documents.chatHistory,
      },
    }),
  )
  assert.equal(historyPut.response.ok, true, `/v2/chat-history PUT failed: ${historyPut.text}`)

  const chatReadHeaders = await buildAuthHeaders(walletA, 'chat_read')
  const chatGet = await requestJson(
    `${baseUrl}/v2/chat?${new URLSearchParams({
      userId: walletA.expectedUserHash,
      chatId: fixture.documents.chat.chatId,
    }).toString()}`,
    {
      method: 'GET',
      headers: {
        ...chatReadHeaders,
        accept: 'application/json',
      },
    },
  )
  assert.equal(chatGet.response.ok, true, `/v2/chat GET failed: ${chatGet.text}`)
  assert.equal(chatGet.response.headers.get('cache-control')?.includes('no-store'), true)
  assert.equal(chatGet.json?.encrypted, true)
  assert.equal(chatGet.json?.chatId ?? chatGet.json?.chat_id, fixture.documents.chat.chatId)
  assertOpaqueDocument(chatGet.json?.document, fixture.expectedPlaintext.sentinel)

  const historyReadHeaders = await buildAuthHeaders(walletA, 'chat_history_read')
  const historyGet = await requestJson(
    `${baseUrl}/v2/chat-history?${new URLSearchParams({
      userId: walletA.expectedUserHash,
    }).toString()}`,
    {
      method: 'GET',
      headers: {
        ...historyReadHeaders,
        accept: 'application/json',
      },
    },
  )
  assert.equal(historyGet.response.ok, true, `/v2/chat-history GET failed: ${historyGet.text}`)
  assert.equal(historyGet.response.headers.get('cache-control')?.includes('no-store'), true)
  assert.equal(historyGet.json?.encrypted, true)
  assertOpaqueDocument(historyGet.json?.document, fixture.expectedPlaintext.sentinel)

  logStep('backend.v2_storage.ok', {
    chatId: fixture.documents.chat.chatId,
  })

  const piiPreviewHeaders = await buildAuthHeaders(walletA, 'pii_preview')
  const piiPreview = await requestJson(
    `${baseUrl}/pii/preview`,
    makeJsonRequestOptions({
      method: 'POST',
      headers: piiPreviewHeaders,
      body: {
        userId: walletA.expectedUserHash,
        chatId: fixture.documents.chat.chatId,
        modelId: 'gpt-5.5',
        encryptedChatV2: true,
        privacyMode: 'confidential_compute',
        chatPiiParameters: fixture.expectedPlaintext.piiParameters,
        message: {
          id: fixture.ids.userMessageId,
          role: 'user',
          content: 'Encrypted chat preview check',
          createdAt: fixture.timestamps.createdAt,
        },
      },
    }),
  )
  assert.equal(piiPreview.response.ok, true, `/pii/preview failed: ${piiPreview.text}`)
  assert.equal(piiPreview.json?.stateless, true)
  assert.equal(piiPreview.json?.encryptedChatV2 ?? piiPreview.json?.encrypted_chat_v2, true)

  const previewParams = piiPreview.json?.piiParameters ?? piiPreview.json?.pii_parameters ?? {}
  for (const [placeholder, value] of Object.entries(fixture.expectedPlaintext.piiParameters)) {
    assert.equal(previewParams[placeholder], value)
  }

  logStep('backend.pii_preview.ok', {
    piiParameterKeys: Object.keys(previewParams),
  })

  const promptHeaders = await buildAuthHeaders(walletA, 'prompt')
  const promptReject = await requestJson(
    `${baseUrl}/prompt`,
    makeJsonRequestOptions({
      method: 'POST',
      headers: promptHeaders,
      body: {
        userId: walletA.expectedUserHash,
        chatId: fixture.documents.chat.chatId,
        modelId: 'gpt-5.5',
        encryptedChatV2: true,
        privacyMode: 'confidential_compute',
        message: {
          id: crypto.randomUUID(),
          role: 'user',
          content: 'Encrypted prompt contract check',
          createdAt: Date.now(),
        },
      },
    }),
  )
  assert.equal(promptReject.response.status, 409, `/prompt noSave contract failed: ${promptReject.text}`)
  assert.equal(promptReject.json?.code, 'ENCRYPTED_CHAT_REQUIRES_NO_SAVE')

  logStep('backend.prompt.no_save_contract.ok', {
    status: promptReject.response.status,
  })

  const promptAcceptHeaders = await buildAuthHeaders(walletA, 'prompt')
  const promptAccept = await requestJson(
    `${baseUrl}/prompt`,
    makeJsonRequestOptions({
      method: 'POST',
      headers: {
        ...promptAcceptHeaders,
        prefer: 'respond-async',
      },
      body: {
        userId: walletA.expectedUserHash,
        chatId: fixture.documents.chat.chatId,
        modelId: 'gpt-5.5',
        encryptedChatV2: true,
        noSave: true,
        privacyMode: 'confidential_compute',
        chatPiiParameters: fixture.expectedPlaintext.piiParameters,
        resultEncryption: {
          version: 1,
          algorithm: 'xchacha20poly1305',
          key: crypto.randomBytes(32).toString('base64url'),
        },
        message: {
          id: crypto.randomUUID(),
          role: 'user',
          content: 'Encrypted prompt async contract check',
          createdAt: Date.now(),
        },
      },
    }),
  )

  if (promptAccept.response.status === 202) {
    assert.equal(promptAccept.response.headers.get('cache-control'), 'no-store')
    assert.equal(promptAccept.json?.accepted, true)
    assert.equal(promptAccept.json?.encryptedChatV2, true)
    assert.equal(promptAccept.json?.privacyMode, 'confidential_compute')
    assert.equal(
      typeof (promptAccept.json?.piiParameters ?? promptAccept.json?.pii_parameters),
      'object',
    )
    logStep('backend.prompt.accepted.ok', {
      jobId: promptAccept.json?.jobId,
      requestId: promptAccept.json?.requestId,
    })
  } else if (promptAccept.response.status === 402 && !expectPromptAccepted) {
    logStep('backend.prompt.accepted.skipped', {
      reason: 'subscription_required',
      status: promptAccept.response.status,
      code: promptAccept.json?.code,
    })
  } else {
    throw new Error(`/prompt async encrypted flow failed: ${promptAccept.text}`)
  }

  const wrongWalletHeaders = await buildAuthHeaders(walletB, 'chat_read')
  const wrongWalletGet = await requestJson(
    `${baseUrl}/v2/chat?${new URLSearchParams({
      userId: walletA.expectedUserHash,
      chatId: fixture.documents.chat.chatId,
    }).toString()}`,
    {
      method: 'GET',
      headers: {
        ...wrongWalletHeaders,
        accept: 'application/json',
      },
    },
  )
  assert.equal(
    wrongWalletGet.response.status >= 401 && wrongWalletGet.response.status < 500,
    true,
    `wrong-wallet read unexpectedly succeeded: ${wrongWalletGet.text}`,
  )

  logStep('backend.wrong_wallet.ok', {
    status: wrongWalletGet.response.status,
  })
}

async function main() {
  const options = parseArgs(process.argv.slice(2))
  const fixture = await loadFixture()
  fixture.wallets.walletA.account = makeAccountFromPrivateKey(fixture.wallets.walletA.privateKey)
  fixture.wallets.walletB.account = makeAccountFromPrivateKey(fixture.wallets.walletB.privateKey)

  await verifyLocalFixtureCrypto(fixture)
  if (!options.skipBackend) {
    await verifyBackend(options.baseUrl, fixture, options)
  }
  logStep('encrypted_chat_e2e.ok', {
    baseUrl: options.baseUrl,
    skipBackend: options.skipBackend,
  })
}

main().catch((error) => {
  const message = error instanceof Error ? error.stack || error.message : String(error)
  process.stderr.write(`${message}\n`)
  process.exit(1)
})
