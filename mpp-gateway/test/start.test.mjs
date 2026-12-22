import assert from 'node:assert/strict'
import { execFile, execFileSync, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import https from 'node:https'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { promisify } from 'node:util'

const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'mpp-gateway-'))
test.after(() => fs.rmSync(directory, { recursive: true }))
const gateway = new URL('../src/server.mjs', import.meta.url).pathname
const complete = {
  MPP_SECRET_KEY: 'a', MPP_INTERNAL_SHARED_SECRET: 'b', STRIPE_SECRET_KEY: 'sk_test_x', MPP_STRIPE_NETWORK_ID: 'net',
}

function start(env, ...args) {
  return spawnSync(process.execPath, ['--no-warnings', ...args, gateway], {
    encoding: 'utf8',
    timeout: 20_000,
    env: { PATH: process.env.PATH, MPP_SQLITE_PATH: path.join(directory, 'mpp.db'), MPP_GATEWAY_PORT: '0', ...env },
  })
}

test('a missing setting stops the gateway with one line that names it', () => {
  const nothing = start({})
  assert.equal(nothing.status, 1)
  assert.match(nothing.stderr, /^MPP gateway not started\. .*MPP_SECRET_KEY, MPP_INTERNAL_SHARED_SECRET, STRIPE_SECRET_KEY, MPP_STRIPE_NETWORK_ID.*\n$/)
  for (const name of Object.keys(complete)) {
    const { status, stderr } = start({ ...complete, [name]: '' })
    assert.equal(status, 1)
    assert.match(stderr, new RegExp(`^MPP gateway not started\\. These settings are missing: ${name}\\..*\\n$`))
  }
  assert.equal(fs.existsSync(path.join(directory, 'mpp.db')), false)
})

test('Tempo payments cannot be switched on, because one of them could be spent many times', () => {
  const { status, stderr } = start({
    ...complete, MPP_TEMPO_RECIPIENT: `0x${'1'.repeat(40)}`, MPP_TEMPO_CURRENCY: '0x20c0000000000000000000000000000000000000',
    MPP_TEMPO_RPC_URL: 'https://rpc.example', MPP_TEMPO_SETTLER_PRIVATE_KEY: `0x${'2'.repeat(64)}`,
  })
  assert.equal(status, 1)
  assert.match(stderr, /^MPP gateway not started\. Tempo payments are switched off.*Not ready for real payments.*\n$/)
})

test('unsafe TLS settings stop the gateway', () => {
  assert.equal(start({ ...complete, NODE_TLS_REJECT_UNAUTHORIZED: '0' }).status, 1)
  assert.equal(start({ ...complete, PRYV_TLS_MODE: 'off' }).status, 1)
})

const hybrid = Number.parseInt(process.versions.node) >= 24
test('outgoing connections follow PRYV_TLS_MODE', { skip: !hybrid && 'needs Node 24' }, async (t) => {
  const [key, cert] = ['key.pem', 'cert.pem'].map((name) => path.join(directory, name))
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=localhost',
    '-addext', 'subjectAltName=DNS:localhost', '-keyout', key, '-out', cert], { stdio: 'ignore' })
  const servers = {
    hybrid: { ecdhCurve: 'X25519MLKEM768', minVersion: 'TLSv1.3' },
    classical: { ecdhCurve: 'X25519', minVersion: 'TLSv1.3' },
    old: { maxVersion: 'TLSv1.2', ciphers: 'AES256-GCM-SHA384' },
  }
  const expected = { prefer: { hybrid: true, classical: true, old: false }, require: { hybrid: true, classical: false, old: false } }
  for (const [name, options] of Object.entries(servers)) {
    const server = https.createServer({ key: fs.readFileSync(key), cert: fs.readFileSync(cert), ...options }, (_req, res) => res.end())
    await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
    for (const mode of ['prefer', 'require']) {
      await t.test(`${mode}, ${name} server`, async () => {
        const { stdout } = await promisify(execFile)(
          process.execPath,
          ['--no-warnings', '--import', new URL('./outgoing.mjs', import.meta.url).href, gateway],
          { timeout: 20_000, env: {
            ...complete, PATH: process.env.PATH, NODE_EXTRA_CA_CERTS: cert, MPP_SQLITE_PATH: path.join(directory, 'mpp.db'),
            MPP_GATEWAY_PORT: '0', PRYV_TLS_MODE: mode, TEST_URL: `https://localhost:${server.address().port}`,
          } },
        )
        assert.equal(stdout.startsWith('connected'), expected[mode][name], stdout)
      })
    }
    server.closeAllConnections()
    await new Promise((resolve) => server.close(resolve))
  }
})
