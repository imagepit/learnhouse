import { createHash } from 'node:crypto'
import { test, expect } from 'bun:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { Window } from 'happy-dom'
import { render } from 'pele'
import RichMarkdown, { richMarkdownTree } from '../components/Objects/RichMarkdown/RichMarkdown'
import { leaveToBrowser } from '../components/Objects/Editor/Extensions/RichMarkdown/readerEvents'
import { highlightAnnotated, highlightCode } from '../components/Objects/RichMarkdown/vendor/highlight'
import { markCommandPrompts } from '../components/Objects/RichMarkdown/vendor/blocks'
import { ExampleOutput, inlineCodeTree, needsExternalLibrary, parseExecutableExample, readsStdin, runnableSource, verifyExecutableExample } from '../components/Objects/RichMarkdown/ExecutableExample'

test('renders callouts, steps with divider and both file tree forms', () => {
  const markdown = [
    ':::note Caution', 'Check the branch.', ':::',
    '', ':::step', '1. Prepare the repository', '', '   Main text', '',
    '   <!--divider-->', '', '   Side text', ':::',
    '', ':::file-tree', '- root/', '  - README.md', ':::',
    '', '```tree title="Layout"', '.', '└── ++ docs.md <--[Read me]', '```',
  ].join('\n')
  const html = renderToStaticMarkup(createElement(RichMarkdown, { source: markdown, format: 'markdown' }))
  for (const text of ['rw-learning-callout--info', 'rw-learning-callout__icon', 'ui-step__marker', 'ui-step__aside', 'Side text', '<details open', 'ui-file-tree__icon', 'README.md', 'Layout', 'Read me']) {
    expect(html).toContain(text)
  }
})

test('leaves plain content alone and treats unsafe Markdown as text', () => {
  const source = '<script>alert(1)</script>\n\n[x](javascript:alert%281%29)\n\n**Bold**'
  const plain = renderToStaticMarkup(createElement(RichMarkdown, { source }))
  const rich = renderToStaticMarkup(createElement(RichMarkdown, { source, format: 'markdown' }))
  expect(plain).toContain('**Bold**')
  expect(rich).toContain('<strong>Bold</strong>')
  expect(rich).not.toContain('<script>')
  expect(rich).not.toContain('javascript:')
})

test('keeps code copy clean and places callouts on the highlighted line', async () => {
  const { code, tree } = await highlightAnnotated([
    '//highlightstart', '// v--[Before]', 'const x = 1 // <--[Same line]', '// ^--[After]', '//highlightend',
  ].join('\n'), 'javascript', { callouts: true, turnCallouts: true })
  expect(code).toBe('const x = 1')
  const rendered = JSON.stringify(tree)
  for (const text of ['line--highlight', 'Before', 'Same line', 'After']) expect(rendered).toContain(text)
})

test('Pele renders Mermaid graph placeholders and keeps separate SVG IDs', () => {
  const source = 'flowchart TB\n A["course <course-id>"] --> B[Preview]'
  expect(richMarkdownTree('```mermaid\n' + source + '\n```').tree.children[0].lang).toBe('mermaid')
  expect(render(source, { idPrefix: 'first-', links: false }).svg).toContain('&lt;course-id&gt;')
  expect(render(source, { idPrefix: 'second-', links: false }).svg).not.toContain('first-')
})

test('keeps an authenticated Outline image inside its step with the original size limit', () => {
  const src = '/api/v1/courses/course_37ba374f-33fc-47ad-a6ce-dd68267c2c45/activities/activity_6777435b-e27e-4c24-b810-d8a78e0a69b8/outline-images/65feaeab-9dc6-4e19-ac4b-bcb721c5ca33'
  const source = [':::step', '1. フォルダーを作る', '', `   ![フォルダーの作成](${src})`, ':::'].join('\n')
  const html = renderToStaticMarkup(createElement(RichMarkdown, { source, format: 'markdown' }))
  expect(html).toContain('ui-step__body')
  expect(html).not.toContain(`src="${src}"`)
  expect(html).toContain('aria-label="フォルダーの作成"')
  expect(html).toContain('max-width:min(100%, 600px)')
  expect(html).toContain('type="button"')
})

const example = {
  id: 'example', language: 'typescript', source: '// ## 例\nconsole.log("確認")',
  stdin: '入力\n', runtimeVersion: 'TypeScript 5.9.3', output: '<b>確認</b>\n',
  sha256: '',
}
example.sha256 = createHash('sha256').update(JSON.stringify(Object.values(example).slice(0, -1))).digest('hex')
const fence = '```lh-exec\n' + JSON.stringify(example) + '\n```'

test('only enables standalone executable fences when the lesson opts in', () => {
  const renderMarkdown = (source, allowExecutableExamples) => renderToStaticMarkup(createElement(RichMarkdown, {
    source, format: 'markdown', allowExecutableExamples,
  }))
  expect(renderMarkdown(fence)).not.toContain('lh-exec-example')
  expect(renderMarkdown(fence, true)).toContain('lh-exec-example')
  expect(renderMarkdown(fence, true)).not.toContain('lh-exec-recorded')
  expect(renderMarkdown(fence.slice(0, -3), true)).not.toContain('lh-exec-example')
  expect(renderMarkdown(fence.replace('lh-exec', 'lh-exec other'), true)).not.toContain('lh-exec-example')
  expect(renderMarkdown(fence.split('\n').map(line => '> ' + line).join('\n'), true)).not.toContain('lh-exec-example')
  expect(renderMarkdown(fence + '\n\n' + fence, true)).not.toContain('lh-exec-example')
  expect(renderMarkdown('```typescript\nconsole.log(1)\n```', true)).toContain('ui-code-block')
})

test('keeps identical quoted and parameterized fences inert beside a standalone example', () => {
  const quoted = fence.split('\n').map(line => '> ' + line).join('\n')
  const withMeta = fence.replace('lh-exec', 'lh-exec other')
  const source = [quoted, ':::note\nExample\n:::', fence, withMeta].join('\n\n')
  const html = renderToStaticMarkup(createElement(RichMarkdown, {
    source, format: 'markdown', allowExecutableExamples: true,
  }))
  const { document } = new Window()
  document.body.innerHTML = html
  expect(document.querySelectorAll('.lh-exec-example')).toHaveLength(1)
  expect(document.querySelector('blockquote .ui-code-block')).toBeTruthy()
  expect(document.querySelector('.lh-exec-example + .ui-code-block')).toBeTruthy()
})

test('shows every line and a single run button while disconnected', () => {
  const lines = Array.from({ length: 30 }, (_, index) => `console.log(${index}) // <b>${index}</b>`).join('\n')
  const source = '```lh-exec\n' + JSON.stringify({ ...example, source: lines }) + '\n```'
  const { document } = new Window()
  document.body.innerHTML = renderToStaticMarkup(createElement(RichMarkdown, {
    source, format: 'markdown', allowExecutableExamples: true,
  }))
  const card = document.querySelector('.lh-exec-example')
  expect([...card.querySelectorAll('.lh-exec-code')].map(code => code.textContent)).toEqual([lines, example.stdin])
  expect(card.querySelectorAll('textarea')).toHaveLength(0)
  expect(card.querySelectorAll('button')).toHaveLength(1)
  expect(card.querySelector('.lh-exec-result').textContent).toBe('')
})

test('shows highlights, callouts and the title of an executable example but runs plain code', () => {
  const annotated = ['//highlightstart', 'const price = 3000; // <--[Changed]', '//highlightend', 'console.log(price); // keep'].join('\n')
  const plain = 'const price = 3000;\nconsole.log(price); // keep'
  const source = '```lh-exec title="3,000円の注文"\n' + JSON.stringify({ ...example, source: annotated }) + '\n```'
  const { document } = new Window()
  document.body.innerHTML = renderToStaticMarkup(createElement(RichMarkdown, {
    source, format: 'markdown', allowExecutableExamples: true,
  }))
  const card = document.querySelector('.lh-exec-example')
  expect(card.querySelector('.lh-exec-header strong').textContent).toBe('3,000円の注文')
  expect(card.querySelector('.ui-code-block__pre').textContent).toBe(plain)
  expect(runnableSource(annotated)).toBe(plain)
  expect(runnableSource(example.source)).toBe(example.source)
})

test('names a code block by its title', () => {
  const html = renderToStaticMarkup(createElement(RichMarkdown, { source: '```java title="誤った条件式"\nint n = 1;\n```', format: 'markdown' }))
  expect(html).toContain('誤った条件式</span>')
})

test('shows an annotated shell example as program code, not as a terminal command', () => {
  const shell = { ...example, language: 'bash', source: 'echo "hi" # <--[Greets]' }
  const { document } = new Window()
  document.body.innerHTML = renderToStaticMarkup(createElement(RichMarkdown, {
    source: '```lh-exec\n' + JSON.stringify(shell) + '\n```', format: 'markdown', allowExecutableExamples: true,
  }))
  const frame = document.querySelector('.lh-exec-example .ui-code-block')
  expect(frame.classList.contains('ui-code-block--command')).toBe(false)
  expect(document.querySelector('.lh-exec-header strong').textContent).toBe('bash')
})

test('shows terminal commands in the command frame and program code in the plain frame', () => {
  const frame = language => {
    const { document } = new Window()
    document.body.innerHTML = renderToStaticMarkup(createElement(RichMarkdown, { source: '```' + language + '\ncd ~/work\n```', format: 'markdown' }))
    return document.querySelector('.ui-code-block')
  }
  for (const language of ['bash', 'cmd', 'powershell']) {
    expect(frame(language).classList.contains('ui-code-block--command')).toBe(true)
    expect(frame(language).querySelector('.ui-code-block__filename').textContent).toBe('COMMAND')
  }
  // A shell script saved in a file is program code. Only what is typed in a terminal is a command.
  for (const language of ['java', 'text', 'sh']) expect(frame(language).classList.contains('ui-code-block--command')).toBe(false)
  expect(frame('sh').querySelector('.ui-code-block__filename').textContent).toBe('SH')
})

test('colors a shell script like other program code', async () => {
  const { code, tree } = await highlightAnnotated('#!/usr/bin/env bash\necho "hi" # <--[説明]', 'sh', { callouts: true, turnCallouts: true })
  expect(code).toBe('#!/usr/bin/env bash\necho "hi"')
  expect(JSON.stringify(tree)).toContain('--shiki-token-string')
  expect(JSON.stringify(tree)).toContain('説明')
})

test('joins a command and the output right after it into one frame, also inside steps and lists', () => {
  const pair = (command, output) => ['```' + command, 'cc main.c', '```', '', '```' + output, 'main.c:4:29: error // <--[4行目を見る]', '```']
  const frames = (lines) => {
    const { document } = new Window()
    document.body.innerHTML = renderToStaticMarkup(createElement(RichMarkdown, { source: lines.join('\n'), format: 'markdown' }))
    return [...document.querySelectorAll('.ui-code-block')]
  }
  const indent = (lines) => lines.map(line => line && `   ${line}`)
  for (const lines of [
    pair('bash', 'bash-output'),
    pair('bash', 'bash-stdout title="エラーの表示"'),
    pair('powershell', 'output'),
    [':::step', '1. コンパイルする', '', ...indent(pair('bash', 'bash-output')), ':::'],
    ['1. コンパイルする', '', ...indent(pair('bash', 'bash-output'))],
  ]) {
    const [frame, ...rest] = frames(lines)
    expect(rest).toHaveLength(0)
    expect(frame.classList.contains('ui-code-block--command')).toBe(true)
    expect(frame.querySelector('.ui-code-block__output').textContent).toBe('\nmain.c:4:29: error')
    expect(frame.querySelector('.ui-code-block__pre code').textContent).toBe('cc main.c')
  }
  expect(frames(pair('bash', 'bash-stdout title="エラーの表示"'))[0].querySelector('[aria-label="エラーの表示を隠す"]')).not.toBeNull()
  // Only an output of the same shell, right after the command, belongs to it.
  expect(frames(pair('bash', 'text'))).toHaveLength(2)
  expect(frames(pair('bash', 'powershell-output'))).toHaveLength(2)
  expect(frames(pair('python', 'output'))).toHaveLength(2)
  expect(frames([...pair('bash', 'bash-output'), '', ...pair('bash', 'bash-output').slice(4)])).toHaveLength(2)
  expect(frames(['```bash', 'ls', '```', '', '確かめます。', '', '```bash-output', 'main.c', '```'])).toHaveLength(2)
})

test('marks the first line of each command without changing the text', async () => {
  const { code, tree } = await highlightAnnotated('cd ~/work # <--[Move]\n\ngradle test \\\n  --info', 'text', { callouts: true, turnCallouts: true })
  const lines = []
  const visit = node => {
    if (node.properties && 'dataPrompt' in node.properties) lines.push(node.properties.dataPrompt)
    node.children?.forEach(visit)
  }
  visit(markCommandPrompts(tree, code, 'bash'))
  expect(lines).toEqual(['command', 'command', 'continued'])
  expect(JSON.stringify(tree)).not.toContain('❯')
})

test.each(['java', 'csharp'])('colors %s executable code without changing its text', async language => {
  const text = node => node.type === 'text' ? node.value : (node.children ?? []).map(text).join('')
  const source = 'class A {\n\n  // <--[x]\n  int n = 1;\n}\n'
  const tree = inlineCodeTree(await highlightCode(source, language))
  expect(text(tree)).toBe(source)
  expect(JSON.stringify(tree)).toContain('--shiki-token-keyword')
  expect(text(inlineCodeTree(await highlightCode(source, 'unknown')))).toBe(source)
})

test('verifies canonical executable examples and invalidates changed recordings', async () => {
  const parse = value => parseExecutableExample(JSON.stringify(value))
  const normalized = parse({ ...example, source: example.source.replace('\n', '\r\n') })
  expect(await verifyExecutableExample(normalized)).toBe(true)
  expect(await verifyExecutableExample(parse({ ...example, source: 'console.log(0)' }))).toBe(false)
  expect(await verifyExecutableExample(parse({ ...example, output: '' }))).toBe(false)
  expect(parse({ ...example, output: '' }).output).toBe('')
  expect(parse({ ...example, output: null }).output).toBeNull()
  expect(parse({ ...example, output: undefined })).toBeNull()
})

test('finds Java examples that import more than the standard library', () => {
  const needs = (source, language = 'java') => needsExternalLibrary({ language, source })
  for (const line of ['import lombok.Value;', 'import org.thymeleaf.context.Context;', 'import static org.junit.Assert.*;', '  import javafx.scene.Node;']) {
    expect(needs(`import java.util.List;\n${line}\nclass Main {}`)).toBe(true)
  }
  expect(needs('import java.sql.*;\nimport  javax.sql.DataSource;\nimport static java.lang.Math.max;\nclass Main {}')).toBe(false)
  expect(needs('class Main { String text = "import lombok.Value;"; }')).toBe(false)
  expect(needs('import lombok', 'python')).toBe(false)
})

test('recognizes code that reads standard input in every local language', () => {
  for (const [language, reads, ignores] of [
    ['python', ['n = int(input())', 'import sys\nsys.stdin.read()', 'open(0).read()'], ['print(42)', 'user_input = 1']],
    ['typescript', ['require("node:fs").readFileSync(0, "utf8")', 'process.stdin.on("data", f)'], ['console.log(42)', 'readFileSync("a.txt")']],
    ['java', ['new Scanner(System.in)'], ['System.out.println(42);', 'System.info()']],
    ['go', ['bufio.NewReader(os.Stdin)', 'fmt.Scanln(&n)'], ['fmt.Println(42)', 'fmt.Sscan("1", &n)']],
    ['rust', ['std::io::stdin().read_line(&mut s)'], ['println!("42");']],
    ['csharp', ['Console.ReadLine()', 'Console.In.ReadToEnd()', 'using static System.Console; ReadLine();'], ['Console.WriteLine(42);']],
  ]) {
    for (const code of reads) expect([language, code, readsStdin(language, code)]).toEqual([language, code, true])
    for (const code of ignores) expect([language, code, readsStdin(language, code)]).toEqual([language, code, false])
  }
  expect(readsStdin('ruby', 'gets')).toBe(false)
})

test('renders executable example output as literal text', () => {
  const html = renderToStaticMarkup(createElement(ExampleOutput, { text: '<img src=x onerror=alert(1)>\n<b>確認</b>' }))
  expect(html).toContain('&lt;img src=x onerror=alert(1)&gt;\n&lt;b&gt;確認&lt;/b&gt;')
  expect(html).not.toContain('<img')
})

test('leaves selecting and copying lesson text to the browser', () => {
  const window = new Window()
  const previous = globalThis.Element
  globalThis.Element = window.Element
  try {
    window.document.body.innerHTML = '<div id="block"><div class="lh-rich-markdown"><p>Text</p><button>Copy</button></div></div>'
    const text = window.document.querySelector('p')
    const block = window.document.querySelector('#block')
    for (const type of ['mousedown', 'copy']) {
      expect(leaveToBrowser({ type, target: text })).toBe(true)
      expect(leaveToBrowser({ type, target: block })).toBe(false)
    }
    expect(leaveToBrowser({ type: 'mousedown', target: window.document.querySelector('button') })).toBe(true)
  } finally {
    globalThis.Element = previous
  }
})

test('colors code for short language names and for languages loaded on demand', async () => {
  const colors = async (code, language) => JSON.stringify((await highlightAnnotated(code, language)).tree).includes('--shiki-token-')
  for (const [language, code] of [
    ['ts', 'const x: number = 1'], ['js', 'const x = "a"'], ['c', 'int main(void) { return 0; }'],
    ['kotlin', 'fun main() { println("a") }'], ['swift', 'let x = "a"'], ['vue', '<template><p>a</p></template>'],
  ]) expect(await colors(code, language)).toBe(true)
  for (const language of ['text', 'unknown', 'constructor']) expect(await colors('const x = 1', language)).toBe(false)
})
