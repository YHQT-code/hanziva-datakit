const SVG = 'http://www.w3.org/2000/svg'
const FONT = 'system-ui, sans-serif'
const SIDE = 22

function wrapText(text: string, context: CanvasRenderingContext2D, width: number) {
  const lines: string[] = []
  const words = text.match(/\p{Script=Han}|[^\s\p{Script=Han}]+|\s+/gu) ?? []
  let line = ''
  for (const word of words) {
    const next = (line + word).trimStart()
    if (context.measureText(next).width <= width) {
      line = next
      continue
    }
    if (line.trimEnd()) lines.push(line.trimEnd())
    line = ''
    for (const glyph of word.trimStart()) {
      if (line && context.measureText(line + glyph).width > width) {
        lines.push(line)
        line = ''
      }
      line += glyph
    }
  }
  if (line.trimEnd()) lines.push(line.trimEnd())
  return lines
}

export function chartImage(raw: string, width: number, plotHeight: number, title: string, notes: string[],
  foreground: string, background: string) {
  const document = new DOMParser().parseFromString(raw, 'image/svg+xml')
  const svg = document.documentElement
  const measure = window.document.createElement('canvas').getContext('2d')
  if (svg.namespaceURI !== SVG || svg.localName !== 'svg' || !measure) throw new Error('Cannot prepare the chart image.')
  const innerWidth = Math.max(20, width - 2 * SIDE)
  const titleSize = 16
  const captionSize = 13
  measure.font = `600 ${titleSize}px ${FONT}`
  const titleLines = wrapText(title, measure, innerWidth)
  measure.font = `${captionSize}px ${FONT}`
  const captionLines = notes.flatMap(note => wrapText(note, measure, innerWidth))
  const top = 14 + titleLines.length * 22
  const height = top + plotHeight + 18 + captionLines.length * 18

  function element(name: string, attributes: Record<string, string | number>, content?: string) {
    const node = document.createElementNS(SVG, name)
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value))
    if (content !== undefined) node.textContent = content
    return node
  }

  const plot = element('g', {transform: `translate(0 ${top})`})
  while (svg.firstChild) plot.appendChild(svg.firstChild)
  for (const [key, value] of Object.entries({width, height, viewBox: `0 0 ${width} ${height}`, role: 'img',
    'aria-labelledby': 'datakit-chart-title', 'aria-describedby': 'datakit-chart-notes'})) svg.setAttribute(key, String(value))
  svg.append(
    element('title', {id: 'datakit-chart-title'}, title),
    element('desc', {id: 'datakit-chart-notes'}, notes.join('\n')),
    element('rect', {width, height, fill: background}),
    plot,
  )
  const typography = {x: SIDE, fill: foreground, 'font-family': FONT}
  titleLines.forEach((line, index) => svg.append(element('text', {
    ...typography, y: 22 + index * 22, 'font-size': titleSize, 'font-weight': 600,
  }, line)))
  captionLines.forEach((line, index) => svg.append(element('text', {
    ...typography, y: top + plotHeight + 14 + index * 18, 'font-size': captionSize,
  }, line)))
  return {blob: new Blob([new XMLSerializer().serializeToString(svg)], {type: 'image/svg+xml'}), height}
}
