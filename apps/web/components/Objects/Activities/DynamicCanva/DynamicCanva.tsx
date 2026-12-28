import { useMemo } from 'react'
import type { JSONContent } from '@tiptap/core'
import LessonSectionReader from './LessonSectionReader'
import { splitLessonSections } from './lessonSections'
import { courseDefaultLocale, servedLocale } from '@/lib/contentLanguage'
import dynamic from 'next/dynamic'
import { useEditor, EditorContent } from '@tiptap/react'

import EditorOptionsProvider from '@components/Contexts/Editor/EditorContext'
import { LessonRuntimeBar, LessonRuntimeProvider } from '@components/Objects/RichMarkdown/LessonRuntime'
import TableOfContents from './TableOfContents'
import { getActivityExtensions, normalizeActivityContent } from './activityExtensions'
import BlockThemeScope, { type BlockThemeRequest } from '@components/Objects/Activities/BlockTheme/BlockThemeScope'

// Suggest an edit / give feedback / credits, on courses that take contributions.
const ContributionLayer = dynamic(() => import('@components/Objects/Contributions/ContributionLayer'), {
  ssr: false,
  loading: () => null,
})

interface Editor {
  content: string | JSONContent
  sectionReader?: boolean
  allowExecutableExamples?: boolean
  chapterLabel?: string
  activity: any
  hideTableOfContents?: boolean
  // Passed by the activity/embed/board renderers so the video block can build
  // stream URLs even where the Org/Course React contexts aren't populated.
  courseUuid?: string
  orgUuid?: string
  /** Block theme: 'auto' (default) adapts to the background behind the lesson;
   *  'light' / 'dark' force one (see BlockTheme/blockTheme.ts). */
  theme?: BlockThemeRequest
  /** The learner page: offer contributions when the course takes them. */
  contributions?: boolean
}

export default function Canva(props: Editor) {
  const document: JSONContent = useMemo(() => normalizeActivityContent(props.content), [props.content])
  const sections = useMemo(() => props.sectionReader ? splitLessonSections(document) : [], [document, props.sectionReader])

  const activityUuid = props.activity?.activity_uuid
  const lessonKey = useMemo(() => props.allowExecutableExamples ? JSON.stringify([activityUuid, document]) : undefined,
    [props.allowExecutableExamples, activityUuid, document])

  const blocks = document.content
  const lesson = sections.length && blocks ? <LessonSectionReader sections={sections} chapterLabel={props.chapterLabel}
      // IMAGEPIT: 翻訳版は小見出しのIDが原文と違うため、学習の記録を取らない
      studyActivity={servedLocale(props.activity) === courseDefaultLocale(props.activity) ? activityUuid : undefined}
      renderSection={section => {
      const preceding = sections.slice(0, sections.indexOf(section))
      const startIndex = preceding.reduce((count, item) => count + (item.content.content?.length ?? 0), 0)
      return (
        <CanvaBody
          key={section.id}
          {...props}
          content={section.content}
          hideTableOfContents
          contributionSection={{ blocks, startIndex }}
        />
      )
    }} /> : <CanvaBody {...props} content={document} />
  return lessonKey === undefined ? lesson : <LessonRuntimeProvider key={lessonKey}>{lesson}</LessonRuntimeProvider>
}

function hasRichMarkdown(content: string | JSONContent): boolean {
  return typeof content !== 'string' &&
    (content.type === 'blockRichMarkdown' || !!content.content?.some(hasRichMarkdown))
}

function CanvaBody(props: Editor & { contributionSection?: { blocks: JSONContent[]; startIndex: number } }) {
  /**
   * Important Note : This is a workaround to enable user interaction features to be implemented easily, like text selection, AI features and other planned features, this is set to true but otherwise it should be set to false.
   * Another workaround is implemented below to disable the editor from being edited by the user by setting the caret-color to transparent and using a custom extension to filter out transactions that add/edit/remove text.
   * To let the various Custom Extensions know that the editor is not editable, React context (EditorOptionsProvider) will be used instead of props.extension.options.editable.
   */
  // IMAGEPIT: リッチMarkdownの本文は1つのブロックなので、編集可能なままだと全体が選択された扱いになり、文字を選択もコピーもできない。
  const isEditable = !hasRichMarkdown(props.content)

  const editor: any = useEditor({
    immediatelyRender: false,
    editable: isEditable,
    // The surface is contenteditable only so selection works (see above). On a
    // phone that would raise the keyboard and spellcheck squiggles on every
    // tap into the text, so ask for neither.
    editorProps: {
      attributes: {
        inputmode: 'none',
        spellcheck: 'false',
        autocorrect: 'off',
        autocapitalize: 'off',
      },
    },
    extensions: getActivityExtensions(props),

    content: props.content,
  })

  return (
    <EditorOptionsProvider options={{ isEditable: false }}>
      <BlockThemeScope theme={props.theme} className="w-full mx-auto">
        <LessonRuntimeBar />
        <div className="canva-content-wrapper" data-lesson-content="">
          {!props.hideTableOfContents && <TableOfContents editor={editor} />}
          {props.contributions ? (
            // The lesson body column (the wrapper's last child), with the
            // contribution overlay positioned over it.
            <div className="relative">
              {editor && (
                <ContributionLayer
                  editor={editor}
                  activity={props.activity}
                  courseUuid={props.courseUuid}
                  orgUuid={props.orgUuid}
                  section={props.contributionSection}
                />
              )}
              <EditorContent editor={editor} />
            </div>
          ) : (
            <EditorContent editor={editor} />
          )}
        </div>
      </BlockThemeScope>
    </EditorOptionsProvider>
  )
}
