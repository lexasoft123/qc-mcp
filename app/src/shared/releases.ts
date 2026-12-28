// Newest first. Each highlight has a title and body in both dictionaries.
export const releases = [
  { version: '0.9.0', highlights: ['cloudBrowser', 'liveSwitch', 'signalChains', 'usbRecovery', 'qcAsio', 'cloudRemember'] },
  { version: '0.8.0', highlights: ['phasing', 'cloudAudition', 'liveGuitar', 'sharedTakes', 'qcEdits', 'thanks080'] },
  { version: '0.7.0', highlights: ['dspMonitor', 'dspFit', 'windowsFixes', 'assetChecks', 'thanks070'] },
  { version: '0.6.1', highlights: ['verifiedEdits', 'pedalBypass', 'tempoControl', 'directCpu', 'contributors'] },
  { version: '0.6.0', highlights: ['realRiffs', 'offlinePlayer', 'benchEdits', 'macAudio'] },
  { version: '0.5.0', highlights: ['coros42', 'liveMidi', 'scenes', 'devices'] },
  { version: '0.4.0', highlights: ['midi', 'pitch', 'usb', 'controls'] },
  { version: '0.3.1', highlights: ['browse', 'meters'] },
  { version: '0.3.0', highlights: ['cloud', 'saves'] },
  { version: '0.2.0', highlights: ['measure'] },
  { version: '0.1.4', highlights: ['language'] },
  { version: '0.1.3', highlights: ['updates'] },
  { version: '0.1.2', highlights: ['leveling'] },
  { version: '0.1.1', highlights: ['signed'] },
  { version: '0.1.0', highlights: ['connect'] }
] as const

export type Release = typeof releases[number]
