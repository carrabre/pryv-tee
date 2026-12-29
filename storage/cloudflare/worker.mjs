// The backend's storage on Cloudflare: the part of Pinata's v3 API that pinata.py uses, in one Durable
// Object with SQLite. A listing always shows the last write, and Cloudflare can restore any minute of the
// last 30 days. Nothing is public: every request, downloads included, needs the token.
import {DurableObject} from 'cloudflare:workers'

const PART_BYTES = 1_500_000 // a row holds 2 MB at most
const MAX_FILE_BYTES = 25 * 1024 * 1024 // the largest document is an encrypted chat of 17 MiB

const json = (data, status = 200) => Response.json(data, {status, headers: {'cache-control': 'no-store'}})
const problem = (status, message) => json({error: {code: status, message}}, status)
const hex = (bytes) => Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, '0')).join('')
const sha256 = (data) => crypto.subtle.digest('SHA-256', data)

export function createTables(sql) {
  for (const statement of [
    'CREATE TABLE IF NOT EXISTS groups (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)',
    `CREATE TABLE IF NOT EXISTS files (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, cid TEXT NOT NULL,
      name TEXT, group_id TEXT NOT NULL, keyvalues TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL)`,
    'CREATE INDEX IF NOT EXISTS files_by_group ON files (group_id, seq)',
    'CREATE INDEX IF NOT EXISTS files_by_cid ON files (cid)',
    `CREATE TABLE IF NOT EXISTS keyvalues (key TEXT NOT NULL, value TEXT NOT NULL, file INTEGER NOT NULL,
      PRIMARY KEY (key, value, file)) WITHOUT ROWID`,
    'CREATE INDEX IF NOT EXISTS keyvalues_by_file ON keyvalues (file)',
    'CREATE TABLE IF NOT EXISTS contents (cid TEXT NOT NULL, part INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY (cid, part))',
  ])
    sql.exec(statement)
}

const shown = ({seq, keyvalues, ...file}) => ({...file, keyvalues: JSON.parse(keyvalues)})

async function upload(request, sql, atomically) {
  const form = await request.formData()
  const file = form.get('file')
  const group = form.get('group_id')
  if (!file || typeof file === 'string') return problem(400, 'file is missing')
  if (file.size > MAX_FILE_BYTES) return problem(413, 'The file is too large')
  const keyvalues = JSON.parse(form.get('keyvalues') || '{}')
  if (!keyvalues || typeof keyvalues !== 'object' || Array.isArray(keyvalues)) return problem(400, 'keyvalues must be an object')
  const bytes = new Uint8Array(await file.arrayBuffer())
  const cid = `bafy${hex(await sha256(bytes))}`
  const record = {
    id: crypto.randomUUID(),
    cid,
    name: form.get('name'),
    group_id: group,
    keyvalues: JSON.stringify(keyvalues),
    size: bytes.length,
    created_at: new Date().toISOString(),
  }
  return atomically(() => {
    if (!sql.exec('SELECT 1 FROM groups WHERE id = ?', group ?? '').toArray().length) return problem(400, 'Unknown group')
    if (!sql.exec('SELECT 1 FROM contents WHERE cid = ? LIMIT 1', cid).toArray().length) {
      for (let part = 0; part === 0 || part * PART_BYTES < bytes.length; part++) {
        sql.exec('INSERT INTO contents VALUES (?, ?, ?)', cid, part, bytes.slice(part * PART_BYTES, (part + 1) * PART_BYTES))
      }
    }
    const [{seq}] = sql
      .exec(
        'INSERT INTO files (id, cid, name, group_id, keyvalues, size, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING seq',
        ...Object.values(record),
      )
      .toArray()
    for (const [key, value] of Object.entries(keyvalues)) sql.exec('INSERT INTO keyvalues VALUES (?, ?, ?)', key, String(value), seq)
    return json({data: shown(record)})
  })
}

function list(params, sql) {
  const group = params.get('group')
  if (!group) return problem(400, 'group is missing') // never the files of everybody
  const ascending = params.get('order')?.toUpperCase() === 'ASC'
  const limit = Math.min(Math.max(Number.parseInt(params.get('limit') ?? '10', 10) || 10, 1), 1000)
  let where = 'group_id = ?'
  const values = [group]
  for (const [name, value] of params) {
    const key = name.match(/^keyvalues\[(.+)\]$/)?.[1]
    if (!key) continue
    where += ' AND seq IN (SELECT file FROM keyvalues WHERE key = ? AND value = ?)'
    values.push(key, value)
  }
  const after = params.get('pageToken')
  if (after) {
    if (!/^\d{1,15}$/.test(after)) return problem(400, 'pageToken is invalid')
    where += ascending ? ' AND seq > ?' : ' AND seq < ?'
    values.push(Number(after))
  }
  const rows = sql.exec(`SELECT * FROM files WHERE ${where} ORDER BY seq ${ascending ? 'ASC' : 'DESC'} LIMIT ?`, ...values, limit + 1).toArray()
  const page = rows.slice(0, limit)
  return json({data: {files: page.map(shown), next_page_token: rows.length > limit ? String(page.at(-1).seq) : null}})
}

function remove(id, sql, atomically) {
  return atomically(() => {
    const [file] = sql.exec('SELECT seq, cid FROM files WHERE id = ?', id).toArray()
    if (!file) return problem(404, 'Not found')
    sql.exec('DELETE FROM keyvalues WHERE file = ?', file.seq)
    sql.exec('DELETE FROM files WHERE seq = ?', file.seq)
    // Equal contents are stored once, so they go with the last file that has them.
    sql.exec('DELETE FROM contents WHERE cid = ? AND NOT EXISTS (SELECT 1 FROM files WHERE cid = ?)', file.cid, file.cid)
    return json({data: null})
  })
}

function download(cid, sql) {
  const parts = sql.exec('SELECT data FROM contents WHERE cid = ? ORDER BY part', cid).toArray()
  if (!parts.length) return problem(404, 'Not found')
  return new Response(new Blob(parts.map(({data}) => new Uint8Array(data))), {
    headers: {'content-type': 'application/json', 'cache-control': 'no-store'},
  })
}

/** One request. `atomically` runs its function as a transaction. */
export async function handle(request, sql, atomically) {
  const {method, url} = request
  const {origin, pathname, searchParams} = new URL(url)
  if (pathname === '/v3/groups/private') {
    if (method === 'GET') {
      return json({data: {groups: sql.exec('SELECT id, name, created_at FROM groups ORDER BY rowid').toArray(), next_page_token: null}})
    }
    if (method === 'POST') {
      const {name} = await request.json()
      if (typeof name !== 'string' || !name) return problem(400, 'name is missing')
      sql.exec('INSERT OR IGNORE INTO groups VALUES (?, ?, ?)', crypto.randomUUID(), name, new Date().toISOString())
      return json({data: sql.exec('SELECT id, name, created_at FROM groups WHERE name = ?', name).toArray()[0]})
    }
  }
  if (pathname === '/v3/files' && method === 'POST') return upload(request, sql, atomically)
  if (pathname === '/v3/files/private' && method === 'GET') return list(searchParams, sql)
  if (pathname === '/v3/files/private/download_link' && method === 'POST') {
    const cid = String((await request.json()).url).split('/').at(-1)
    return json({data: `${origin}/v3/contents/${encodeURIComponent(cid)}`})
  }
  const file = pathname.match(/^\/v3\/files\/private\/([0-9a-f-]{36})$/)
  if (file && method === 'DELETE') return remove(file[1], sql, atomically)
  const content = pathname.match(/^\/v3\/contents\/(bafy[0-9a-f]{64})$/)
  if (content && method === 'GET') return download(content[1], sql)
  return problem(404, 'Unknown route')
}

/** Compares hashes, so the time it takes says nothing about the token. */
export async function authorized(request, token) {
  if (typeof token !== 'string' || token.length < 32) return false
  const given = request.headers.get('authorization')?.match(/^Bearer (\S+)$/)?.[1]
  if (!given) return false
  const [a, b] = (await Promise.all([given, token].map((text) => sha256(new TextEncoder().encode(text))))).map((hash) => new Uint8Array(hash))
  return a.reduce((difference, byte, i) => difference | (byte ^ b[i]), 0) === 0
}

export class PryvStore extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env)
    createTables(ctx.storage.sql)
  }

  async fetch(request) {
    try {
      return await handle(request, this.ctx.storage.sql, (work) => this.ctx.storage.transactionSync(work))
    } catch (error) {
      console.error('[storage]', error?.name, error?.message)
      return problem(500, 'Storage error')
    }
  }
}

export default {
  async fetch(request, env) {
    if (!(await authorized(request, env.STORE_TOKEN))) return problem(401, 'Unauthorized')
    return env.STORE.get(env.STORE.idFromName('pryv'), {locationHint: 'enam'}).fetch(request)
  },
}
