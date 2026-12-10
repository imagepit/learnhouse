"""Parse the quiz callouts in a registered Outline quiz document."""

import re
from dataclasses import dataclass, field

from markdown_it import MarkdownIt


MARKDOWN = MarkdownIt("commonmark")
DIRECTIVE = re.compile(r"^ {0,3}:::(?:([a-z][\w-]*)(?:[ \t]+(.*))?)?[ \t]*$")
OPTION = re.compile(r"^([1-9][0-9]*)\.[ \t]+(.+)$")
ANSWER = re.compile(r"[1-9][0-9]*(?:[ \t]*,[ \t]*[1-9][0-9]*)*")


@dataclass
class Quiz:
    document_id: str
    title: str
    revision: int
    questions: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)


class UnimportableQuestion(ValueError):
    def __init__(self, reason, question_format="unknown"):
        super().__init__(reason)
        self.question_format = question_format


def markdown_token_types(source):
    return {
        child.type
        for token in MARKDOWN.parse(source)
        for child in (token.children or [])
    }


def option_text(source):
    tokens = MARKDOWN.parseInline(source)[0].children or []
    if any(token.type in {"image", "link_open", "html_inline"} for token in tokens):
        raise UnimportableQuestion("unsupported_option_content")
    return "".join(token.content for token in tokens if token.type in {"code_inline", "text"})


def parse_question(title, lines, calls):
    shape = [name for _, name, _ in calls]
    if (len(shape) == 7 and shape[:2] == ["question", None]
            and shape[3:] == [None, "correct", None, None] and shape[2] != "select"):
        question_format = "written" if shape[2] in {"text", "short-answer"} else shape[2] or "unknown"
        raise UnimportableQuestion("unsupported_question_format", question_format)
    if shape != ["question", None, "select", None, "correct", None, None]:
        raise UnimportableQuestion("invalid_quiz_callouts")

    (question_start, _, _), (question_end, _, _), (choices_start, _, _), (choices_end, _, _), \
        (answer_start, _, answer), (answer_end, _, _), (quiz_end, _, _) = calls
    sections = [(0, question_start), (question_end + 1, choices_start),
                (choices_end + 1, answer_start), (answer_end + 1, quiz_end), (quiz_end + 1, len(lines))]
    if any(any(line.strip() for line in lines[start:end]) for start, end in sections):
        raise UnimportableQuestion("invalid_quiz_callouts")
    if not answer or not ANSWER.fullmatch(answer.strip()):
        raise UnimportableQuestion("invalid_correct_numbers")

    numbers = [number.strip() for number in answer.split(",")]
    question_format = "multiple" if len(numbers) > 1 else "single"
    if len(set(numbers)) != len(numbers):
        raise UnimportableQuestion("invalid_correct_numbers", question_format)

    def body(start, end):
        return "\n".join(lines[start + 1:end]).strip()

    question = body(question_start, question_end)
    explanation = body(answer_start, answer_end)
    if not question or not explanation:
        raise UnimportableQuestion("missing_question_or_explanation", question_format)
    if "image" in markdown_token_types(question + "\n\n" + explanation):
        raise UnimportableQuestion("unsupported_question_image", question_format)

    options = {}
    for line in body(choices_start, choices_end).splitlines():
        if not line.strip():
            continue
        match = OPTION.fullmatch(line)
        if not match or match[1] in options:
            raise UnimportableQuestion("invalid_numbered_options", question_format)
        number, source = match.groups()
        try:
            text = option_text(source).strip()
        except UnimportableQuestion as error:
            raise UnimportableQuestion(str(error), question_format) from None
        if not text:
            raise UnimportableQuestion("invalid_numbered_options", question_format)
        options[number] = f"{number}. {text}"
    if len(options) < 2:
        raise UnimportableQuestion("invalid_numbered_options", question_format)
    if set(numbers) - options.keys():
        raise UnimportableQuestion("correct_number_not_in_options", question_format)

    return {
        "prompt": f"### {title}\n\n{question}" if title else question,
        "solution": explanation,
        "title": title,
        "response_type": question_format,
        "options": [{"text": text, "correct": number in numbers} for number, text in options.items()],
    }


def parse_quiz(doc):
    quiz = Quiz(doc["id"], doc["title"], doc["revision"])
    source = doc["text"].replace("\r\n", "\n").replace("\r", "\n")
    lines = source.splitlines()
    code_lines = {
        line
        for token in MARKDOWN.parse(source)
        if token.type in {"fence", "code_block"} and token.map
        for line in range(*token.map)
    }
    directives = [
        (i, match[1], (match[2] or "").strip())
        for i, line in enumerate(lines)
        if i not in code_lines and (match := DIRECTIVE.fullmatch(line))
    ]
    starts = [index for index, (_, name, _) in enumerate(directives) if name == "quiz"]
    for index, next_index in zip(starts, starts[1:] + [len(directives)]):
        start_line, _, title = directives[index]
        end_line = directives[next_index][0] if next_index < len(directives) else len(lines)
        nested = [(line - start_line - 1, name, args) for line, name, args in directives[index + 1:next_index]]
        try:
            quiz.questions.append(parse_question(title, lines[start_line + 1:end_line], nested))
        except UnimportableQuestion as error:
            quiz.skipped.append({
                "document_id": quiz.document_id,
                "line": start_line + 1,
                "format": error.question_format,
                "reason": str(error),
            })
    return quiz
