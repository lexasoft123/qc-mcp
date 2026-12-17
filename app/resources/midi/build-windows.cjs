// The ABI in Microsoft's Preview 15 SDK is locked. Use its metadata only,
// never ship preview runtime binaries or install anything on the host.
const { execFileSync } = require('node:child_process')
const { createHash } = require('node:crypto')
const { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { dirname, join, resolve } = require('node:path')

const url = 'https://github.com/microsoft/MIDI/releases/download/inbox-preview-15/Windows.Devices.Midi2.0.99.107-preview.15.nupkg'
const sdkHash = '267a321f3d07ab4c6702684c674cf001f4198a91cc73d5d061dd03f160ff5c3f'
const metadataHash = 'a2475ee2bf79d8892f9b8a8f3485f873325548c88e31154538e6e217e330339c'
const metadata = 'Windows.Devices.Midi2.winmd'
const hash = (bytes) => createHash('sha256').update(bytes).digest('hex')

async function projectMetadata(work) {
  const cached = resolve(__dirname, '../../../build/midi', metadata)
  if (!existsSync(cached)) {
    const response = await fetch(url)
    if (!response.ok) throw new Error(`Windows MIDI SDK download failed: HTTP ${response.status}`)
    const bytes = Buffer.from(await response.arrayBuffer())
    if (hash(bytes) !== sdkHash) throw new Error('Unexpected Windows MIDI SDK package hash')
    writeFileSync(join(work, 'sdk.zip'), bytes)
    execFileSync('tar', ['-xf', 'sdk.zip', 'ref/native/' + metadata], { cwd: work })
    mkdirSync(dirname(cached), { recursive: true })
    copyFileSync(join(work, 'ref/native', metadata), cached)
  }
  const bytes = readFileSync(cached)
  if (hash(bytes) !== metadataHash) throw new Error('Unexpected Windows MIDI SDK metadata hash')
  writeFileSync(join(work, metadata), bytes)
}

module.exports = async function buildMidi(destination) {
  if (process.platform !== 'win32') throw new Error('Build the Windows MIDI helper on Windows with Visual Studio C++ Build Tools')
  const vswhere = join(process.env['ProgramFiles(x86)'], 'Microsoft Visual Studio/Installer/vswhere.exe')
  const vs = execFileSync(vswhere, ['-latest', '-products', '*', '-requires',
    'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property', 'installationPath'], { encoding: 'utf8' }).trim()
  if (!vs) throw new Error('Install Visual Studio Build Tools with Desktop development with C++ and Windows SDK')
  const work = mkdtempSync(join(tmpdir(), 'patchbay-midi-'))
  try {
    await projectMetadata(work)
    copyFileSync(join(__dirname, 'patchbay-midi.cpp'), join(work, 'patchbay-midi.cpp'))
    writeFileSync(join(work, 'build.cmd'), [
      '@echo off',
      'call "%PATCHBAY_VCVARS%" || exit /b 1',
      'cppwinrt.exe -in Windows.Devices.Midi2.winmd -ref sdk -out generated || exit /b 1',
      'cl.exe /nologo /std:c++20 /EHsc /O2 /MT /W4 /Igenerated patchbay-midi.cpp /Fe:patchbay-midi.exe /link windowsapp.lib || exit /b 1'
    ].join('\r\n') + '\r\n')
    execFileSync('cmd.exe', ['/d', '/c', 'build.cmd'], {
      cwd: work, stdio: 'inherit',
      env: { ...process.env, PATCHBAY_VCVARS: join(vs, 'VC/Auxiliary/Build/vcvars64.bat') }
    })
    mkdirSync(dirname(destination), { recursive: true })
    copyFileSync(join(work, 'patchbay-midi.exe'), destination)
  } finally {
    rmSync(work, { recursive: true, force: true })
  }
}
