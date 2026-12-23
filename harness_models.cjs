// Read only the two model settings from DSH Desktop. The desktop profile also
// contains UI, network and plugin settings that do not belong in an ACP process.
const fs = require('node:fs')
const path = require('node:path')

const [, , cli, file] = process.argv
const yaml = require(require.resolve('yaml', { paths: [path.dirname(cli)] }))
const rows = yaml.parse(fs.readFileSync(file, 'utf8'), { logLevel: 'silent' })
if (!Array.isArray(rows)) throw new Error('Unexpected desktop profile')
const result = {}
for (const row of rows) {
  if (!row || row.disabled || !row.config) continue
  const { provider, model, reasoningEffort, providers } = row.config
  if (row.id === 'agent-default-model' && typeof provider === 'string' && typeof model === 'string') {
    result.provider = provider
    result.model = model
    if (typeof reasoningEffort === 'string') result.reasoning = reasoningEffort
  }
  if (row.id === 'llm-pi-ai' && providers && typeof providers === 'object' && !Array.isArray(providers)) {
    result.providers = providers
  }
}
process.stdout.write(JSON.stringify(result))
