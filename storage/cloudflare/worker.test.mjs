// node --test storage/cloudflare/worker.test.mjs
import assert from 'node:assert/strict'
import {registerHooks} from 'node:module'
import {DatabaseSync} from 'node:sqlite'
import {beforeEach, test} from 'node:test'

const hooks = registerHooks({
  resolve: (specifier, context, next) =>
    specifier === 'cloudflare:workers'
      ? {shortCircuit: true, url: 'data:text/javascript,export class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env } }'}
      : next(specifier, context),
})
const {default: worker, PryvStore, authorized} = await import('./worker.mjs')
hooks.deregister()

const TOKEN = 't'.repeat(40)
let db
let env
beforeEach(() => {
  db = new DatabaseSync(':memory:')
  const sql = {
    exec(query, ...values) {
      const statement = db.prepare(query)
      const rows = /^\s*SELECT|RETURNING/i.test(query) ? statement.all(...values) : (statement.run(...values), [])
      return {toArray: () => rows.map((row) => ({...row}))}
    },
  }
  const transactionSync = (work) => {
    db.exec('BEGIN')
    try {
      const result = work()
      db.exec('COMMIT')
      return result
    } catch (error) {
      db.exec('ROLLBACK')
      throw error
    }
  }
  const store = new PryvStore({storage: {sql, transactionSync}}, {})
  env = {STORE_TOKEN: TOKEN, STORE: {idFromName: String, get: () => store}}
})

const call = async (path, init = {}, token = TOKEN) => {
  const url = path.startsWith('https:') ? path : `https://store.example.com/v3${path}`
  const response = await worker.fetch(new Request(url, {...init, headers: {authorization: `Bearer ${token}`, ...init.headers}}), env)
  return [response.status, await response.json()]
}
const group = async (name) => (await call('/groups/private', {method: 'POST', body: JSON.stringify({name})}))[1].data.id
const put = async (group_id, keyvalues, content, name = 'user.json') => {
  const body = new FormData()
  for (const [key, value] of Object.entries({network: 'private', group_id, keyvalues: JSON.stringify(keyvalues), name})) body.set(key, value)
  body.set('file', new File([JSON.stringify(content)], name, {type: 'application/json'}))
  return (await call('/files', {method: 'POST', body}))[1].data
}
const list = async (params) => (await call(`/files/private?${new URLSearchParams(params)}`))[1].data
const read = async (cid) => {
  const [, link] = await call('/files/private/download_link', {method: 'POST', body: JSON.stringify({url: `https://gateway/files/${cid}`, expires: 60})})
  return call(link.data)
}
const count = (table) => db.prepare(`SELECT count(*) AS n FROM ${table}`).get().n

test('nothing answers without the token, not even a download', async () => {
  const users = await group('users')
  const {cid} = await put(users, {user_id: 'a'}, {tier: 'pro'})
  for (const path of ['/groups/private', `/files/private?group=${users}`, `/contents/${cid}`]) {
    assert.equal((await call(path, {}, 'x'.repeat(40)))[0], 401, path)
  }
  assert.equal((await worker.fetch(new Request('https://store.example.com/v3/groups/private'), env)).status, 401)
  for (const token of [undefined, '', 'short']) {
    assert.equal(await authorized(new Request('https://x', {headers: {authorization: `Bearer ${token}`}}), token), false)
  }
})

test('a group keeps its id, and groups never mix', async () => {
  const users = await group('users')
  const chats = await group('chats')
  assert.equal(await group('users'), users)
  assert.notEqual(users, chats)
  await put(users, {user_id: 'a'}, 1)
  assert.equal((await list({group: chats})).files.length, 0)
  assert.equal((await call('/files/private'))[0], 400)
  assert.equal(await put('no-such-group', {}, 1), undefined)
  assert.deepEqual((await call('/groups/private'))[1].data.groups.map(({name}) => name), ['users', 'chats'])
})

test('listings match every key and value, newest first, page by page', async () => {
  const users = await group('users')
  for (let i = 0; i < 25; i++) await put(users, {user_id: i % 2 ? 'odd' : 'even', type: 'chat'}, {i})
  assert.equal((await list({group: users})).files.length, 10)
  const seen = []
  let pageToken
  do {
    const page = await list({group: users, 'keyvalues[user_id]': 'odd', 'keyvalues[type]': 'chat', order: 'DESC', limit: 5, ...(pageToken && {pageToken})})
    for (const {cid} of page.files) seen.push((await read(cid))[1].i)
    pageToken = page.next_page_token
  } while (pageToken)
  assert.deepEqual(seen, [23, 21, 19, 17, 15, 13, 11, 9, 7, 5, 3, 1])
  const [oldest] = (await list({group: users, order: 'ASC', limit: 1})).files
  assert.deepEqual((await read(oldest.cid))[1], {i: 0})
  assert.deepEqual(oldest.keyvalues, {user_id: 'even', type: 'chat'})
  assert.equal((await list({group: users, 'keyvalues[user_id]': "odd' OR 1=1 --"})).files.length, 0)
})

test('a deleted file is gone, but equal contents of another file stay', async () => {
  const users = await group('users')
  const [one, two] = [await put(users, {user_id: 'a'}, {tier: 'free'}), await put(users, {user_id: 'b'}, {tier: 'free'})]
  assert.equal(one.cid, two.cid)
  assert.equal((await call(`/files/private/${one.id}`, {method: 'DELETE'}))[0], 200)
  assert.equal((await call(`/files/private/${one.id}`, {method: 'DELETE'}))[0], 404)
  assert.deepEqual((await read(two.cid))[1], {tier: 'free'})
  await call(`/files/private/${two.id}`, {method: 'DELETE'})
  assert.equal((await read(two.cid))[0], 404)
  assert.deepEqual([count('files'), count('keyvalues'), count('contents')], [0, 0, 0])
})

test('a long encrypted chat comes back byte for byte', async () => {
  const chats = await group('chat_encrypted_v2')
  const content = {ciphertext: 'ä€𝄞'.repeat(500_000)}
  const {cid, size} = await put(chats, {chat_id: 'c'}, content)
  assert.ok(count('contents') > 2 && size > 4_000_000)
  assert.deepEqual((await read(cid))[1], content)
})

test('a failed write leaves nothing behind', async () => {
  const users = await group('users')
  db.exec("CREATE TRIGGER full BEFORE INSERT ON keyvalues BEGIN SELECT RAISE(ABORT, 'disk full'); END")
  assert.equal(await put(users, {user_id: 'a'}, {tier: 'pro'}), undefined)
  assert.deepEqual([count('files'), count('contents')], [0, 0])
})
