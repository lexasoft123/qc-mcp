import { memo } from 'react'
import type { CloudLane } from '@shared/types'
import { t } from '../i18n.js'

type Block = CloudLane['blocks'][number]
const utility = 'M3 21 5 4Q6 1 7 4L7 13 14 6Q16 4 15 7L11 15 20 12Q23 12 21 14L13 18 21 20Q23 22 20 22ZM3 21 7 13M3 21 11 15M3 21 13 18'
const capture = 'M8 3h8M4 6h16M2 9h20M1 12h22M2 15h20M4 18h16M8 21h8'
const shade = 'M0 0h12v24H0z'
const symbols: Record<number | 'pedal' | 'combo', [string, string]> = {
  0: ['#ff7000', 'M2 12 5 3h5l5 18h5l3-9'],
  1: ['#ff2727', 'M2 6.5h20v11H2zM2 13h20M19 10h.2M5 15.3h.2m3 0h.2m3 0h.2'],
  4: ['#0a74e0', 'M5 3v3m0 5v10M12 3v10m0 5v3M19 3v8m0 5v5'],
  5: ['#45f862', 'M2 12Q7 2 12 12T22 12'],
  6: ['#00ffdd', 'M2 3C6 3 6 21 10 21S12 3 16 3 19 21 22 21M6 3C10 3 9 21 13 21S15 3 19 3M5 21C9 21 8 3 12 3S15 21 19 21'],
  7: ['#3500f1', 'M2 12C4-1 6-1 8 12S12 25 14 12 18 10 19 12Q21 16 22 13'],
  8: ['#00ffdd', 'M3 10h11v11H3zM3 10l7-7h11v11l-7 7M14 10l7-7M10 3v11h11M3 21l7-7'],
  9: ['#45f862', 'M6 3h12l-1 18H7zM10 6v11h4V6'],
  12: ['#6954ff', 'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M3 3h.2M21 3h.2M3 21h.2M21 21h.2'],
  13: ['#fbda63', 'M8 5h9a5 5 0 0 1 0 10h-2M16 19H7a5 5 0 0 1 0-10h2M6 6l3 3-3 3M18 12l-3 3 3 3'],
  14: ['#aaa', capture],
  16: ['#959595', utility],
  18: ['#ffd236', 'M3 2v20M3 12h18M3 20C14 20 10 4 21 4'],
  24: ['#2bd06b', 'M3 19l5-13h8l5 13'],
  27: ['#ed77ab', 'M4 7h12l-3-3m7 13H8l3 3M4 7a6 6 0 0 0 0 10M20 7a6 6 0 0 1 0 10'],
  29: ['#8872ff', 'M2 12h5l2-9 4 18 2-9h7'],
  30: ['#ed77ab', 'M2 12h3V5h7v14h7v-7h3'],
  // Capture-specific glyphs.
  pedal: ['#ff7000', 'M8 2h8q2 0 2 2v16q0 2-2 2H8q-2 0-2-2V4q0-2 2-2zM5 7v3M19 7v3M9 5h.2M12 5h.2M15 5h.2M12 18h.2'],
  combo: ['#ff2727', 'M3 3h18v18H3zM3 8h18M6 5.5h.2m3 0h.2m3 0h.2M16 14a4 4 0 1 1-8 0 4 4 0 1 1 8 0']
}
const sameSymbol: Record<number, number> = { 2: 1, 3: 0, 19: 16, 20: 14, 21: 12, 32: 12, 33: 12 }
const captureSymbol = new Map<string, keyof typeof symbols>([
  ['amp_head', 1], ['amp_combo', 'combo'], ['amp_and_cab', 'combo'], ['cab', 12],
  ['pedal', 'pedal'], ['fuzz', 'pedal'], ['overdrive', 'pedal'], ['compressor', 5]
])

export function BlockIcon({ block, mini = false }: { block: Block; mini?: boolean }): React.JSX.Element {
  const cat = block.category ?? -1
  const isCapture = cat === 14 || cat === 20 || !!block.captureType
  const kind = isCapture ? (captureSymbol.get(block.captureType ?? '') ?? 14) : (sameSymbol[cat] ?? cat)
  const [color, path] = symbols[kind] ?? ['#959595', 'M4 12h16M12 4v16']
  const badge = isCapture && kind !== 14
  return <svg viewBox="0 0 40 40" width="100%" height="100%" overflow="visible" aria-hidden
    data-bypassed={block.bypassed || undefined} data-capture={badge ? block.captureType : undefined}>
    <title>{block.name}</title>
    <rect x="1" y="1" width="38" height="38" rx="10" fill={block.bypassed ? '#0a0a0a' : '#121212'}
      stroke={color} strokeOpacity={block.bypassed ? 0.55 : 1} strokeWidth={mini ? 3 : 1.65}/>
    <g transform="translate(8 8)" opacity={block.bypassed ? 0.56 : 1} fill="#fff">
      <path d={path} fill="none" stroke="#fff" strokeWidth={mini ? 2.45 : 1.32} strokeLinecap="round" strokeLinejoin="round"/>
      {kind === 4 && <><circle cx="5" cy="8.5" r="1.45"/><circle cx="12" cy="15.5" r="1.45"/><circle cx="19" cy="13.5" r="1.45"/></>}
      {kind === 5 && <path d="M9 2h6l-3 5zM9 22h6l-3-5z"/>}
      {kind === 12 && <circle cx="12" cy="12" r="2.25"/>}
      {kind === 14 && <path d={shade} fill="#000" opacity=".58"/>}
      {kind === 'pedal' && <path d="M11.5 9a3 3 0 1 0 1 0v3h-1Z"/>}
    </g>
    {kind === 4 && /^Graphic-9( \(Legacy\))?$/.test(block.name) && <circle cx="32" cy="8" r="2.25" fill="#45f862"/>}
    {block.bypassed && <path d="M0 20H40" stroke="#fff" strokeWidth={mini ? 2.2 : 1.25}/>}
    {badge && <g transform="translate(-7 33) scale(.6)">
      <circle cx="12" cy="12" r="13" fill="#000"/>
      <path d={mini ? 'M4 6h16M1 12h22M4 18h16' : 'M5 4h14M2 8h20M1 12h22M2 16h20M5 20h14'} stroke="#fff" strokeWidth={mini ? 3 : 1.9}/>
      <path d={shade} fill="#000" opacity=".58"/>
    </g>}
    {block.unlistedCapture && <g transform="translate(40)">
      <path d="M0-8 8 6H-8Z" fill="#ffd236" stroke="#000" strokeWidth=".8" strokeLinejoin="round"/>
      <path d="M0-3.5V1M0 2.5V4" stroke="#000" strokeWidth="1.6"/>
    </g>}
  </svg>
}

// Port IDs from GainCalInputPortParameter / GainCalOutputPortParameter. Cloud sends labels.
const inputPorts = ['', 'In 1', 'In 2', 'In 1/2', 'Ret 1', 'Ret 2', 'Ret 1/2', 'Prev', 'USB 5', 'USB 6', 'USB 7', 'USB 8', 'USB 5/6', 'USB 7/8', 'Side']
const outputPorts = ['', 'Out 1/2', 'Out 3/4', 'Send 1/2', 'Out 1', 'Out 2', 'Out 3', 'Out 4', 'Send 1', 'Send 2',
  'USB 5', 'USB 6', 'USB 7', 'USB 8', 'USB 5/6', 'USB 7/8', 'Row 3', 'Row 4', 'Row 3/4', 'Multi', 'USB 3', 'USB 4', 'USB 3/4']

function portLabel(value: number | string, ports: string[]): string {
  if (typeof value === 'number') return ports[value] ?? ''
  return value.replace(/^USB (input|output)/i, 'USB').replace(/^Input/, 'In').replace(/^Output/, 'Out')
    .replace(/^Return/, 'Ret').replace('Previous Row', 'Prev').replace('Multiple Outputs', 'Multi')
}

function Port({ x, label, inactive }: { x: number; label: string; inactive?: boolean }): React.JSX.Element {
  const full = label === 'Multi' ? 'Multi Out' : label === 'Prev' ? 'Prev. row' : label
  const lines = full.split(/\s+/)
  return <>
    <rect x={x - 13} y="-16" width="26" height="32" rx="6" fill={inactive ? '#090909' : '#151515'}/>
    {label ? <text x={x} y={lines.length > 1 ? -2 : 3.5} textAnchor="middle" fill={inactive ? '#999' : '#fff'}
      fontSize="9.4" fontWeight="500" aria-label={full}>
      {lines.slice(0, 2).map((line, i) => <tspan key={i} x={x} dy={i ? 11 : 0}
        textLength={line.length > 4 ? 22 : undefined} lengthAdjust="spacingAndGlyphs">{line}</tspan>)}
    </text> : <path d={`M${x - 5} 0h10m-5-5v10`} stroke="#eee" strokeWidth="1"/>}
  </>
}

// A split feeds the start of the entire lower lane. A mixer takes its far end back up.
function Junction({ column, mix = false }: { column: number; mix?: boolean }): React.JSX.Element {
  const edge = mix ? 303 : 15
  const distance = 36 * (mix ? Math.max(0, 7 - column) : Math.min(8, column))
  const turn = distance ? 'V16 q0 4 -4 4 H4 q-4 0 -4 4' : ''
  return <g transform={`translate(${edge} 0) scale(${mix ? -1 : 1} 1)`}>
    <path d={`M${distance} 0 ${turn} V36 q0 4 4 4`} fill="none" stroke="#fff"/>
    <circle cx={distance} r="2.15" fill="#c6c6c6"/>
  </g>
}

export const PresetGrid = memo(function PresetGrid({ lanes, details = false }: {
  lanes: CloudLane[]; details?: boolean
}): React.JSX.Element {
  const outputs = lanes.map(l => portLabel(l.output, outputPorts))
  return <svg className="cs-grid" viewBox={details ? '-18 0 354 160' : '7 0 304 160'}
    strokeWidth={details ? 0.94 : 1.65} role="img" aria-label={t('cs.grid')}>
    {lanes.map((lane, row) => {
      const parent = lanes[row - 1]?.splits
      const fromSplit = parent?.some(([split]) => split >= 0)
      const toMixer = parent?.some(([, mix]) => mix >= 0)
      const prev = row >= 2 && (outputs.includes('Row 3/4') || outputs.includes('Row ' + (row + 1)))
      const input = portLabel(lane.input, inputPorts) || (prev ? 'Prev' : '')
      const active = input || lane.output || fromSplit || toMixer || lane.blocks.length || lane.splits.length
      return <g key={row} transform={`translate(0 ${row * 40 + 20})`}>
        {details && <>
          <Port x={-5} label={fromSplit ? '' : input}/>
          <Port x={323} label={outputs[row]} inactive={toMixer}/>
        </>}
        {active ? <path d={`M${fromSplit ? 19 : 9} 0H${toMixer ? 299 : 309}`} stroke="#fff"/> : null}
        {row % 2 === 1 && !fromSplit && input && <circle cx="9" r="2" fill="#c6c6c6"/>}
        {row % 2 === 1 && !toMixer && outputs[row] && <circle cx="309" r="2" fill="#c6c6c6"/>}
        {row < 3 && lane.splits.map(([split, mix], i) => <g key={i}>
          {split >= 0 && <Junction column={split}/>}
          {mix >= 0 && <Junction column={mix} mix/>}
        </g>)}
        {lane.blocks.map(block => <svg key={block.slot} data-slot={block.slot}
          x={21 + block.slot * 36} y="-12" width="24" height="24" overflow="visible">
          <BlockIcon block={block} mini={!details}/>
        </svg>)}
      </g>
    })}
  </svg>
})
