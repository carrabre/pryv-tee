import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {randomBytes} from 'node:crypto'
import {mkdtemp, readFile, rm, writeFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import path from 'node:path'
import test from 'node:test'
import {fileURLToPath} from 'node:url'
import {prepareArchive, restoreArchive} from './archive_v3.mjs'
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
