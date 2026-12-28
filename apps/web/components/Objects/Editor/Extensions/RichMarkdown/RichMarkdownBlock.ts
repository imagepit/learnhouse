import { Node, type NodeViewRendererProps } from '@tiptap/core'
import { lhNodeView } from '@components/Objects/Editor/core/nodeView'
import RichMarkdownBlockView from './RichMarkdownBlockView'
import { leaveToBrowser } from './readerEvents'

export default Node.create({
  name: 'blockRichMarkdown',
  group: 'block',
  atom: true,

  addAttributes() {
    return { source: { default: '' } }
  },

  addNodeView() {
    const render = lhNodeView(RichMarkdownBlockView, { stopEvent: ({ event }) => leaveToBrowser(event) })
    return Object.assign((props: NodeViewRendererProps) => {
      const view = render(props)
      // TipTap only passes its own option on for blocks with editable content. Without this
      // the editor turns text selected inside the block into a selection of the whole block.
      view.ignoreMutation = () => true
      return view
    }, { component: render.component })
  },

  renderHTML() {
    return ['div', { 'data-block': 'rich-markdown' }]
  },
})
