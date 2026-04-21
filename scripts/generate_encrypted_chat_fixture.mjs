import {buildFixture} from './encrypted_chat_fixture_common.mjs'

const fixture = await buildFixture()
process.stdout.write(`${JSON.stringify(fixture, null, 2)}\n`)
