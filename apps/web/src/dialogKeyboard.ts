import type { KeyboardEvent } from 'react'

export function wrapDialogTab(event: KeyboardEvent<HTMLDialogElement>) {
  if (event.key !== 'Tab' || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return
  const stops = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
    'a[href], button, input, select, textarea, summary, [tabindex]',
  )).filter(element => element.tabIndex >= 0 && !element.matches(':disabled') &&
    element.getClientRects().length > 0 && getComputedStyle(element).visibility === 'visible')
  // WebKit can skip buttons and leave a modal depending on the system's Tab setting.
  event.preventDefault()
  if (!stops.length) return
  const current = stops.findIndex(element => element === document.activeElement)
  const next = event.shiftKey ? (current <= 0 ? stops.length - 1 : current - 1) : (current + 1) % stops.length
  stops[next].focus()
}
