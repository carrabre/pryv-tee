// Client-side reference for an offline V3 archive rehearsal. No network or storage API.
import {randomBytes} from 'node:crypto'
import {createRequire} from 'node:module'
import {link, open as openFile, readFile, unlink} from 'node:fs/promises'
import {pathToFileURL} from 'node:url'
import {ENCRYPTED_CHAT_CONSTANTS as V2, decryptEnvelope} from './encrypted_chat_fixture_common.mjs'

const require = createRequire(new URL('../mpp-gateway/package.json', import.meta.url))
const {xchacha20poly1305} = require('@noble/ciphers/chacha')
const SUITE = 'xchacha20poly1305'
const utf8 = new TextDecoder('utf-8', {fatal: true})

function requireValue(ok, message) {
  if (!ok) throw new Error(message)
}

function keyBytes(value) {
  requireValue(value instanceof Uint8Array && value.length === 32, 'Expected a 32-byte key')
  return value
}

function decode(value) {
  requireValue(typeof value === 'string', 'Expected base64url')
  const bytes = Buffer.from(value, 'base64url')
  requireValue(bytes.toString('base64url') === value, 'Invalid base64url')
  return bytes
}

function associatedData(header, purpose, record) {
  const fields = ['pryv.archive', 3, SUITE, header.account, header.generation, header.epoch, purpose]
  if (record) fields.push(record.kind, record.id, record.revision)
  return Buffer.from(JSON.stringify(fields))
}

function seal(bytes, key, aad) {
  const nonce = randomBytes(24)
  const ciphertext = xchacha20poly1305(keyBytes(key), nonce, aad).encrypt(bytes)
  return {nonce: nonce.toString('base64url'), ciphertext: Buffer.from(ciphertext).toString('base64url')}
}

function open(envelope, key, aad) {
  const nonce = decode(envelope.nonce)
  const ciphertext = decode(envelope.ciphertext)
  requireValue(nonce.length === 24 && ciphertext.length >= 16, 'Invalid sealed envelope')
  return xchacha20poly1305(keyBytes(key), nonce, aad).decrypt(ciphertext)
}

function uniqueIds(records) {
  const ids = new Set()
  for (const record of records) {
    requireValue(typeof record.id === 'string' && record.id.length > 0 && !ids.has(record.id), 'Invalid or repeated ID')
    ids.add(record.id)
  }
  return ids
}

function isAccountFormat(document) {
  return document.keyEpoch !== undefined || document.accountKeyId !== undefined
}

// Account-key documents (pryv-chat-ui docs/ACCOUNT_KEYS.md) bind each field to its place.
// The storage key is then the account key instead of the wallet-derived V2 wrap key.
function readV2(kind, source, storageKey, account) {
  const {encryption, version, keyEpoch, accountKeyId, ...body} = source
  requireValue([2, '2', 'v2'].includes(version), 'Unsupported source version')
  const accountFormat = isAccountFormat(source)
  requireValue(!accountFormat || (Number.isSafeInteger(keyEpoch) && keyEpoch > 0 &&
    /^[0-9a-f]{32}$/.test(accountKeyId) && Number.isSafeInteger(body.revision) && body.revision > 0),
  'Invalid account-key document')
  const aad = (...parts) => JSON.stringify(parts)
  const fieldAad = (messageId, role, field) =>
    accountFormat ? aad('pryv.chat-field', 1, body.chatId, messageId, role, field) : V2.messageAad
  function validateEnvelope(envelope, expectedAad, encoded) {
    requireValue(envelope.algorithm === SUITE && decode(envelope.nonce).length === 24 &&
      envelope.aad === Buffer.from(expectedAad).toString('base64url'), 'Invalid V2 envelope context')
    return decode(encoded).length
  }
  const keyAad = accountFormat
    ? aad('pryv.document-key', 1, account, keyEpoch, accountKeyId, kind, kind === 'chat' ? body.chatId : '', body.revision)
    : V2.keyWrapAad
  const wrappedKey = encryption.wrappedKey ?? encryption.wrapped_key
  requireValue(validateEnvelope(encryption, keyAad, wrappedKey) === 48, 'Invalid wrapped V2 document key')
  const key = decryptEnvelope({envelope: {...encryption, ciphertext: wrappedKey}, key: keyBytes(storageKey), aad: Buffer.from(keyAad)})
  function text(envelope, aad) {
    requireValue(validateEnvelope(envelope, aad, envelope.ciphertext) >= 16, 'Invalid V2 ciphertext')
    return utf8.decode(decryptEnvelope({envelope, key, aad: Buffer.from(aad)}))
  }
  if (kind === 'history') {
    uniqueIds(body.items)
    body.items = body.items.map(item => ({
      ...item,
      title: text(item.title, accountFormat ? aad('pryv.history-field', 1, item.id, 'title') : V2.historyAad),
    }))
  } else {
    uniqueIds(body.messages)
    body.messages = body.messages.map(message => {
      const decoded = {...message, content: text(message.content, fieldAad(message.id, message.role, 'content'))}
      if (message.summary != null) decoded.summary = text(message.summary, fieldAad(message.id, message.role, 'summary'))
      return decoded
    })
    if (body.piiParameters != null) body.piiParameters = JSON.parse(text(body.piiParameters, fieldAad('', '', 'piiParameters')))
  }
  return body
}

/** The account key from a GET /v2/account-keys response and the account's recovery key. */
export function unwrapAccountKey(state, account, recoveryKey) {
  const manifest = state?.manifest ?? state
  requireValue(typeof account === 'string' && /^[a-f0-9]{64}$/.test(account) && Number.isSafeInteger(manifest?.keyEpoch) &&
    /^[0-9a-f]{32}$/.test(manifest?.accountKeyId) && Array.isArray(manifest?.wraps), 'Invalid account-key manifest')
  const wrap = manifest.wraps.find(candidate => candidate?.kind === 'recovery')
  requireValue(wrap && /^[0-9a-f]{32}$/.test(wrap.wrapId) && wrap.algorithm === SUITE, 'No recovery wrap')
  const aad = Buffer.from(JSON.stringify(
    ['pryv.account-key-wrap', 1, account, manifest.keyEpoch, manifest.accountKeyId, 'recovery', wrap.wrapId]))
  requireValue(wrap.aad === aad.toString('base64url'), 'Invalid recovery wrap context')
  const key = Buffer.from(open({nonce: wrap.nonce, ciphertext: wrap.wrappedKey}, keyBytes(recoveryKey), aad))
  requireValue(key.length === 32, 'Invalid account key')
  return key
}

function encodeMigratedBody(body) {
  // Reject unrecognized V2 ciphertext before retiring the original document key.
  return Buffer.from(JSON.stringify(body, (_name, value) => {
    if (value && typeof value === 'object' && 'nonce' in value &&
        ('ciphertext' in value || 'wrappedKey' in value || 'wrapped_key' in value)) {
      throw new Error('Unsupported encrypted V2 field')
    }
    return value
  }))
}

/** storageKey is the V2 wrap key, or the account key for an account migrated to account keys. */
export function prepareArchive(source, account, storageKey, recoveryKey) {
  keyBytes(storageKey)
  keyBytes(recoveryKey)
  requireValue(!Buffer.from(storageKey).equals(recoveryKey), 'Recovery needs an independent key')
  requireValue(source.format === 'pryv.indexed_encrypted_chat_export.v1' && source.version === 1 &&
    source.encrypted === true && Array.isArray(source.missingChatIds) && source.missingChatIds.length === 0,
    'An indexed encrypted export is required')
  requireValue(typeof account === 'string' && /^[a-f0-9]{64}$/.test(account) && source.userId === account,
    'Source account mismatch')
  const formats = new Set([source.history.document, ...source.chats.map(entry => entry.document)].map(isAccountFormat))
  requireValue(formats.size === 1, 'Finish or roll back the account-key migration before preparing an archive')
  const header = {version: 3, suite: SUITE, account, epoch: 1, generation: randomBytes(16).toString('hex')}
  const root = randomBytes(32)
  const descriptors = []
  const documents = []
  function add(kind, id, body, sourceRef) {
    requireValue(Number.isSafeInteger(body.revision) && body.revision >= 0, 'Missing source revision')
    requireValue(typeof sourceRef.cid === 'string' && sourceRef.cid.length > 0, 'Missing source CID')
    const key = randomBytes(32)
    const descriptor = {kind, id, revision: body.revision, sourceCid: sourceRef.cid, key: key.toString('base64url')}
    descriptors.push(descriptor)
    documents.push(seal(encodeMigratedBody(body), key, associatedData(header, 'document', descriptor)))
  }
  const history = readV2('history', source.history.document, storageKey, account)
  add('history', 'history', history, source.history)
  const remaining = uniqueIds(history.items)
  for (const entry of source.chats) {
    requireValue(remaining.delete(entry.chatId) && entry.document.chatId === entry.chatId, 'Chat inventory mismatch')
    add('chat', entry.chatId, readV2('chat', entry.document, storageKey, account), entry)
  }
  requireValue(remaining.size === 0, 'Indexed chat missing')
  return {...header, recovery: seal(root, recoveryKey, associatedData(header, 'recovery-root')),
    index: seal(Buffer.from(JSON.stringify(descriptors)), root, associatedData(header, 'document-index')), documents}
}

export function restoreArchive(archive, account, recoveryKey) {
  requireValue(archive.version === 3 && archive.suite === SUITE && archive.epoch === 1, 'Unsupported archive')
  requireValue(typeof account === 'string' && /^[a-f0-9]{64}$/.test(account) &&
    archive.account === account && typeof archive.generation === 'string' && /^[a-f0-9]{32}$/.test(archive.generation),
    'Invalid archive context')
  const root = open(archive.recovery, recoveryKey, associatedData(archive, 'recovery-root'))
  const descriptors = JSON.parse(utf8.decode(open(archive.index, root, associatedData(archive, 'document-index'))))
  requireValue(Array.isArray(descriptors) && Array.isArray(archive.documents) &&
    descriptors.length > 0 && descriptors.length === archive.documents.length, 'Incomplete archive')
  const bodies = descriptors.map((record, position) => {
    requireValue(record.kind === (position === 0 ? 'history' : 'chat') &&
      typeof record.id === 'string' && record.id.length > 0 && Number.isSafeInteger(record.revision) &&
      record.revision >= 0, 'Invalid document descriptor')
    const aad = associatedData(archive, 'document', record)
    const body = JSON.parse(utf8.decode(open(archive.documents[position], decode(record.key), aad)))
    requireValue(record.revision === body.revision &&
      (record.kind === 'history' ? record.id === 'history' : record.id === body.chatId), 'Document identity mismatch')
    return body
  })
  const [history, ...chats] = bodies
  const remaining = uniqueIds(history.items)
  for (const chat of chats) {
    requireValue(remaining.delete(chat.chatId), 'Unexpected chat')
    uniqueIds(chat.messages)
  }
  requireValue(remaining.size === 0, 'Incomplete recovered history')
  return {account, history, chats}
}

async function main([command, account, source, output, recoveryFile, storageKeyFile, ...extra]) {
  requireValue(!extra.length && recoveryFile &&
    (command === 'prepare' ? storageKeyFile : ['restore', 'account-key'].includes(command) && !storageKeyFile),
  'Usage: archive_v3.mjs prepare ACCOUNT INDEXED_EXPORT OUTPUT RECOVERY_KEY STORAGE_KEY' +
    ' | restore ACCOUNT ARCHIVE OUTPUT RECOVERY_KEY | account-key ACCOUNT ACCOUNT_KEYS_JSON OUTPUT ACCOUNT_RECOVERY_KEY')
  const input = JSON.parse(await readFile(source, 'utf8'))
  const recovery = keyBytes(await readFile(recoveryFile))
  let result
  if (command === 'prepare') {
    result = prepareArchive(input, account, await readFile(storageKeyFile), recovery)
    restoreArchive(result, account, recovery)
  } else if (command === 'account-key') {
    result = unwrapAccountKey(input, account, recovery)
  } else {
    result = restoreArchive(input, account, recovery)
  }
  const temporary = output + '.' + randomBytes(12).toString('hex') + '.part'
  const file = await openFile(temporary, 'wx', 0o600)
  try {
    await file.writeFile(command === 'account-key' ? result : JSON.stringify(result))
    await file.sync()
    await link(temporary, output)
  } finally {
    await file.close()
    await unlink(temporary)
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2)).catch(() => {
    console.error('Archive operation failed. Check the command, input inventory, account, key files and output path.' +
      ' Accounts on account keys need their account key; see "Offline archive migration rehearsal" in docs/ENCRYPTED_CHAT_V2.md.')
    process.exitCode = 1
  })
}
