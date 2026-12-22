import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {randomBytes} from 'node:crypto'
import {mkdtemp, readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {fileURLToPath} from 'node:url'
import {prepareArchive, restoreArchive, unwrapAccountKey} from './archive_v3.mjs'
import {deriveUserWrapKey, loadFixture} from './encrypted_chat_fixture_common.mjs'

const v2 = await loadFixture()
const vector = JSON.parse(await readFile(new URL('../test_data/archive_v3_recovery.json', import.meta.url)))
const account = v2.wallets.walletA.expectedUserHash
const wrap = await deriveUserWrapKey({walletOwnedSecretHex: v2.wallets.walletA.ownedSecretHex})
const recovery = Buffer.from(vector.recoveryKey, 'base64url')
const source = {format: 'pryv.indexed_encrypted_chat_export.v1', version: 1, encrypted: true, userId: account,
  history: {cid: 'history-cid', document: v2.documents.chatHistory},
  chats: [{cid: 'chat-cid', chatId: v2.documents.chat.chatId, document: v2.documents.chat}], missingChatIds: []}

function checkRecovered(output) {
  assert.equal(output.account, account)
  assert.equal(output.history.items[0].title, v2.expectedPlaintext.historyTitle)
  assert.equal(output.chats[0].messages[0].content, v2.expectedPlaintext.userMessage)
  assert.equal(output.chats[0].messages[1].summary, v2.expectedPlaintext.assistantSummary)
  assert.deepEqual(output.chats[0].piiParameters, v2.expectedPlaintext.piiParameters)
}

test('portable V3 recovery vector', () => checkRecovered(restoreArchive(vector.archive, account, recovery)))

test('fresh-process recovery with an independent key and preserved branch metadata', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'pryv-synthetic-archive-'))
  const local = name => path.join(dir, name)
  const script = fileURLToPath(new URL('./archive_v3.mjs', import.meta.url))
  const exportBody = structuredClone(source)
  exportBody.chats[0].document.parentChatId = 'synthetic-parent'
  try {
    await writeFile(local('input'), JSON.stringify(exportBody))
    await writeFile(local('recovery'), randomBytes(32), {mode: 0o600})
    await writeFile(local('wrap'), wrap, {mode: 0o600})
    execFileSync(process.execPath, [script, 'prepare', account, local('input'), local('archive'), local('recovery'), local('wrap')])
    await rm(local('wrap'))
    await rm(local('input'))
    execFileSync(process.execPath, [script, 'restore', account, local('archive'), local('output'), local('recovery')])
    const restored = JSON.parse(await readFile(local('output')))
    checkRecovered(restored)
    assert.equal(restored.chats[0].parentChatId, 'synthetic-parent')
    assert.equal((await readFile(local('archive'), 'utf8')).includes(v2.expectedPlaintext.sentinel), false)
  } finally {
    await rm(dir, {recursive: true, force: true})
  }
})

test('rejects wrong account, wrong key, and altered V3 records', () => {
  assert.throws(() => restoreArchive(vector.archive, v2.wallets.walletB.expectedUserHash, recovery))
  assert.throws(() => restoreArchive(vector.archive, account, randomBytes(32)))
  for (const mutate of [
    a => { a.suite = 'unknown' }, a => { a.version = 4 }, a => { a.epoch++ },
    a => { a.generation = '1'.repeat(32) }, a => a.documents.pop(), a => a.documents.reverse(),
    a => { a.index = a.recovery }, a => { a.documents[0].nonce = '' },
    a => { a.documents[1].ciphertext = a.index.ciphertext },
  ]) {
    const archive = structuredClone(vector.archive)
    mutate(archive)
    assert.throws(() => restoreArchive(archive, account, recovery))
  }
})

test('refuses partial V2 exports, duplicate IDs, incorrect keys and mismatched documents', () => {
  for (const mutate of [
    s => { s.format = 'pryv.encrypted_chat_export.v1' }, s => s.missingChatIds.push('absent'),
    s => s.chats.pop(), s => s.chats.push(s.chats[0]), s => { s.chats[0].document.chatId = 'wrong' },
    s => s.history.document.items.push(s.history.document.items[0]),
    s => s.chats[0].document.messages.push(s.chats[0].document.messages[0]),
    s => { s.chats[0].document.messages[0].content.aad = '' },
    s => { s.chats[0].document.extraEncryptedField = s.chats[0].document.messages[0].content },
  ]) {
    const input = structuredClone(source)
    mutate(input)
    assert.throws(() => prepareArchive(input, account, wrap, recovery))
  }
  assert.throws(() => prepareArchive(source, account, randomBytes(32), recovery))
  assert.throws(() => prepareArchive(source, account, wrap, wrap))
})

test('an account on account keys: unwrap its key, then prepare and restore in fresh processes', async () => {
  // test_data/account_keys_v1_vectors.json is an unchanged copy of pryv-chat-ui tests/local/account-keys-v1-vectors.json.
  const keys = JSON.parse(await readFile(new URL('../test_data/account_keys_v1_vectors.json', import.meta.url)))
  const {inputs, chat, history} = keys
  const user = inputs.userHash
  const state = {storageEpoch: 'committed', manifest: {version: 1, revision: 2, storageEpoch: 'committed',
    keyEpoch: inputs.keyEpoch, accountKeyId: inputs.accountKeyId, wraps: [keys.wraps.recovery.wrap]}}
  const accountRecovery = Buffer.from(inputs.recoveryKey, 'hex')
  const accountKey = Buffer.from(inputs.accountKey, 'hex')
  assert.deepEqual(unwrapAccountKey(state, user, accountRecovery), accountKey)
  assert.throws(() => unwrapAccountKey(state, user, randomBytes(32)))
  assert.throws(() => unwrapAccountKey(state, '0'.repeat(64), accountRecovery))
  // The vector history also lists a chat whose document is not in the vectors, so index the first only.
  const exportBody = {format: 'pryv.indexed_encrypted_chat_export.v1', version: 1, encrypted: true, userId: user,
    history: {cid: 'history-cid', document: {...history.document, items: history.document.items.slice(0, 1)}},
    chats: [{cid: 'chat-cid', chatId: chat.document.chatId, document: chat.document}], missingChatIds: []}
  const dir = await mkdtemp(path.join(tmpdir(), 'pryv-account-key-archive-'))
  const local = name => path.join(dir, name)
  const script = fileURLToPath(new URL('./archive_v3.mjs', import.meta.url))
  try {
    await writeFile(local('account-keys.json'), JSON.stringify(state))
    await writeFile(local('account-recovery'), accountRecovery, {mode: 0o600})
    await writeFile(local('recovery'), randomBytes(32), {mode: 0o600})
    await writeFile(local('input'), JSON.stringify(exportBody))
    execFileSync(process.execPath, [script, 'account-key', user, local('account-keys.json'), local('account-key'), local('account-recovery')])
    assert.deepEqual(await readFile(local('account-key')), accountKey)
    execFileSync(process.execPath, [script, 'prepare', user, local('input'), local('archive'), local('recovery'), local('account-key')])
    execFileSync(process.execPath, [script, 'restore', user, local('archive'), local('output'), local('recovery')])
    const restored = JSON.parse(await readFile(local('output')))
    assert.deepEqual(restored.chats[0].messages, chat.plaintext.messages)
    assert.deepEqual(restored.chats[0].piiParameters, chat.plaintext.piiParameters)
    assert.equal(restored.history.items[0].title, history.plaintext.items[0].title)
  } finally {
    await rm(dir, {recursive: true, force: true})
  }
  // Any key other than the account key (a wallet-derived one included) is refused.
  assert.throws(() => prepareArchive(exportBody, user, randomBytes(32), randomBytes(32)))
  const mixed = structuredClone(exportBody)
  delete mixed.chats[0].document.keyEpoch
  delete mixed.chats[0].document.accountKeyId
  assert.throws(() => prepareArchive(mixed, user, accountKey, randomBytes(32)), /Finish or roll back/)
  const flipped = structuredClone(exportBody)
  flipped.chats[0].document.messages[0].role = 'assistant'
  assert.throws(() => prepareArchive(flipped, user, accountKey, randomBytes(32)))
})
