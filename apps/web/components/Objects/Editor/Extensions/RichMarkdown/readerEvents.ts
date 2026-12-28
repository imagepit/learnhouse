/** Events TipTap handles itself on a block: dragging, the clipboard and selecting the whole block. */
const EDITOR_EVENTS = /^(drag|drop|copy|cut|paste|mousedown)/

/**
 * Whether the editor must leave an event inside a rich Markdown block to the browser.
 *
 * Lessons are drawn by the editor, which would otherwise take a press on the text
 * as "select the whole block" and copy nothing. Learners must be able to select
 * and copy the text they read.
 */
export function leaveToBrowser(event: Event): boolean {
  const target = event.target instanceof Element ? event.target : null
  if (!target) return false
  if (target.closest('input, button, select, textarea')) return !/^(drag|drop)/.test(event.type)
  return target.closest('.lh-rich-markdown') !== null || !EDITOR_EVENTS.test(event.type)
}
