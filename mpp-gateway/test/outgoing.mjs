// Loaded into the gateway process by start.test.mjs: once the gateway has started, connect like its payment libraries do.
import process from 'node:process'

setTimeout(async () => {
  const result = await fetch(process.env.TEST_URL).then(
    () => 'connected',
    (error) => `refused ${error.cause?.code}`,
  )
  console.log(result)
  process.exit(0)
}, 500)
