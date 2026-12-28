import type { PhaseTake } from '@shared/types'

export const steps = [
  { id: 'setup', target: '.ph-scope', stage: 'start' },
  { id: 'riff', target: '.cs-reference .xport', stage: 'start' },
  { id: 'measure', target: 'header button', stage: 'start' },
  { id: 'angles', target: '.ph-report', stage: 'scan' },
  { id: 'spectrum', target: '.ph-field', stage: 'scan' },
  { id: 'test', target: '.ph-plan button', stage: 'scan' },
  { id: 'result', target: '.ph-summary', stage: 'result' },
  { id: 'listen', target: '.ph-plan button', stage: 'result' }
] as const

// Display-only band readings from Squid Vs Vixen H. No recordings or live edit tokens.
export const example: PhaseTake = {
  preset: 'Squid Vs Vixen', scene: 7, token: '', audio: '', layoutChanged: false,
  measurementOnly: false, testSlots: [{ row: 2, column: 4 }], proposed: [], gain: 0,
  amps: [
    { row: 0, name: 'Corn Vixen 1', cab: '412 Brit 35A GB55Hz 75 (M)', db: -28.34 },
    { row: 2, name: 'Victor Mega Squid 5', cab: '412 Brit 35A GB55Hz 75 (M)', db: -33.48 }
  ],
  bands: [80, 150, 350, 800, 2500, 6000],
  pairs: [{ a: 0, b: 1, degrees: [-36.2, 55.1, 174, 93.6, 119.9], correlation: -0.234 }],
  interaction: [0.81, 0.91, -5.93, -0.05, -0.16], stereoLevels: [-25.76, -25.78, -25.75],
  predicted: [], phaseSpectrum: [], predictedSpectrum: [], stereoSpectrum: []
}

export const result: PhaseTake = {
  ...example, kept: true, normalRows: [2], measuredGain: 0.93, channelGain: [0.96, 0.90],
  pairs: [{ a: 0, b: 1, degrees: [-45.4, 33.1, 118.4, -11.9, -7.4], correlation: 0.022 }],
  interaction: [0.71, 1.27, -2, 0.74, 0.3], stereoLevels: [-24.83, -24.81, -24.85],
  trials: [
    { inverted: [2], gain: -3.14, channels: [-3.04, -3.24] },
    { inverted: [], gain: 0.87, channels: [0.84, 0.89] }
  ]
}
