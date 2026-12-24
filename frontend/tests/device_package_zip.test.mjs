import assert from 'node:assert/strict'
import {
  buildDevicePackageZip,
  createEmptyDevicePackageDraft,
  listZipEntryNames,
  readDevicePackageZip,
  rewritePackageForPublicRelease,
} from '../src/features/customization/devicePackageZip.ts'

const draft = createEmptyDevicePackageDraft(`schema: ies.device-model
schema_version: "1.0.0"
device:
  id: acme.device.zip_check
  names: {en-US: ZIP Check}
`)
draft.docs.readmeEn = 'Device documentation'
draft.docs.changelogEn = 'Initial revision'
draft.mediaFiles = [{ path: 'assets/diagram.svg', bytes: new TextEncoder().encode('<svg/>'), mediaType: 'image/svg+xml' }]

const built = buildDevicePackageZip(draft)
assert.ok(listZipEntryNames(built.zipBytes).every((name) => !name.startsWith('data/')))
const restored = await readDevicePackageZip(built.zipBytes)
assert.equal(restored.yamlText, draft.yamlText)
assert.deepEqual(restored.docs, draft.docs)
assert.deepEqual(restored.mediaFiles, draft.mediaFiles)
assert.equal('dataFiles' in restored, false)
const released = rewritePackageForPublicRelease(restored, {
  publisher: 'acme', slug: 'released', revision: 2, license: 'MPL-2.0', description: 'Release',
})
assert.equal('dataFiles' in released, false)

// Rename both ZIP filename headers without changing the payload or its CRC.
// Same-length names keep the stored archive's offsets valid.
function renameEntry(zipBytes, oldName, newName) {
  const oldBytes = new TextEncoder().encode(oldName)
  const newBytes = new TextEncoder().encode(newName)
  assert.equal(oldBytes.length, newBytes.length)
  const renamed = new Uint8Array(zipBytes)
  let replacements = 0
  for (let offset = 0; offset <= renamed.length - oldBytes.length; offset++) {
    if (oldBytes.every((byte, index) => renamed[offset + index] === byte)) {
      renamed.set(newBytes, offset)
      replacements++
      offset += oldBytes.length - 1
    }
  }
  assert.equal(replacements, 2)
  return renamed
}

for (const [oldName, forbiddenName] of [
  ['README.md', 'data/a.md'],
  ['CHANGELOG.md', 'data/foo.csv'],
]) {
  await assert.rejects(
    readDevicePackageZip(renameEntry(built.zipBytes, oldName, forbiddenName)),
    /Device ZIP must not contain bundled data\/ files/,
  )
}
console.log('Device ZIP: round-trip and data/ rejection passed')
