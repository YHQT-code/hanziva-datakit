import { mkdirSync, readFileSync, readdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const workspace = fileURLToPath(new URL('../', import.meta.url))
const readJson = path => JSON.parse(readFileSync(path, 'utf8'))
const lock = readJson(join(workspace, 'package-lock.json'))
const noticeName = /^(?:licen[sc]e|notice|copying|copyright)(?:$|[_.-]|notice)/i

function noticesIn(root, prefix = '') {
  const paths = []
  for (const item of readdirSync(join(root, prefix), {withFileTypes: true})) {
    const path = prefix ? `${prefix}/${item.name}` : item.name
    if (item.isDirectory() && (prefix || /^licen[sc]es$/i.test(item.name))) {
      paths.push(...noticesIn(root, path))
    } else if (item.isFile() && (prefix || noticeName.test(item.name))) {
      paths.push(path)
    }
  }
  return paths.sort()
}

const blocks = []
for (const path of Object.keys(lock.packages).sort()) {
  const entry = lock.packages[path]
  if (!path || entry.dev) continue
  const root = join(workspace, path)
  let metadata
  try {
    metadata = readJson(join(root, 'package.json'))
  } catch (error) {
    if (error.code === 'ENOENT' && entry.optional) continue
    throw error
  }
  if (metadata.version !== entry.version) {
    throw new Error(`Run npm ci before building. ${metadata.name} is ${metadata.version}, expected ${entry.version}.`)
  }
  const files = noticesIn(root)
  if (!files.length) {
    throw new Error(`The installed ${metadata.name} package is missing a license or notice file.`)
  }
  const header = `${metadata.name} ${entry.version}\nDeclared license ${entry.license || metadata.license || 'See the included terms'}`
  const contents = files.map(name => `${name}\n\n${readFileSync(join(root, name), 'utf8').replace(/\r\n/g, '\n').trimEnd()}`)
  blocks.push([header, ...contents].join('\n\n'))
}

const output = join(workspace, 'public')
mkdirSync(output, {recursive: true})
writeFileSync(join(output, 'third-party-notices.txt'), [
  'HANZIVA DataKit Workbench\nThird-party licenses and notices',
  'The following notices come from the production dependencies of the workbench.',
  ...blocks,
].join('\n\n------------------------------------------------------------------------\n\n') + '\n', 'utf8')
console.log(`Included third-party notices for ${blocks.length} production packages.`)
