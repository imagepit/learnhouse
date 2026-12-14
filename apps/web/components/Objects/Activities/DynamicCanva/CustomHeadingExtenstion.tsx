import Heading from '@tiptap/extension-heading'
import type { Node } from '@tiptap/pm/model'
import { Plugin, PluginKey } from '@tiptap/pm/state'
import { Decoration, DecorationSet } from '@tiptap/pm/view'
import { computeHeadingIds } from './headingIds'

export const headingIdsKey = new PluginKey<DecorationSet>('lhHeadingIds')

function decorate(doc: Node): DecorationSet {
  const headings = computeHeadingIds(doc).map((heading) => ({
    ...heading,
    node: doc.nodeAt(heading.pos)!,
  }))
  const readerIds = new Set(headings.map(({ node }) => node.attrs.readerId))
  const decorations = headings.flatMap(({ pos, id, node }) => {
    const readerId = node.attrs.readerId
    if (!readerId && readerIds.has(id)) return []
    return [Decoration.node(pos, pos + node.nodeSize, readerId
      ? { id: readerId, tabindex: '-1', contenteditable: 'false' }
      : { id })]
  })
  return DecorationSet.create(doc, decorations)
}

/**
 * Headings with ids the "On this page" outline can link to. The ids are
 * computed over the whole document (headingIds.ts), so duplicate titles get
 * distinct ids and an empty heading keeps the same id on every render; a
 * per-node renderHTML can't see the other headings, which is why this is a
 * decoration rather than an attribute.
 */
export const CustomHeading = Heading.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      readerId: { default: null, rendered: false },
    }
  },

  addProseMirrorPlugins() {
    return [
      ...(this.parent?.() ?? []),
      new Plugin<DecorationSet>({
        key: headingIdsKey,
        state: {
          init: (_config, state) => decorate(state.doc),
          apply: (tr, old) => (tr.docChanged ? decorate(tr.doc) : old),
        },
        props: {
          decorations(state) {
            return headingIdsKey.getState(state)
          },
        },
      }),
    ]
  },
})
