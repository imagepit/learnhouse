// シェル実行系のfence言語。packages/md-react/src/exec-kind.ts の COMMAND_LANGUAGES と同じ集合。
// "sh" は含めない。ファイルに書くシェルスクリプトとして、他の言語と同じ枠に色を付けて表示する。
const COMMAND_LANGUAGES = new Set([
  "bash", "shell", "shellscript", "zsh", "fish", "console", "terminal",
  "powershell", "pwsh", "ps1", "cmd", "bat", "batch",
]);

export const isCommandLanguage = (language: string) => COMMAND_LANGUAGES.has(language);

/** コマンドのすぐ後のfenceが、その実行結果か。packages/md-react/src/react.tsx の outputMatches と同じ条件。 */
export function isCommandOutput(commandLanguage: string, outputLanguage: string): boolean {
  const command = commandLanguage.trim().toLowerCase();
  const base = /^(?:(.+)-)?(?:stdout|output)$/u.exec(outputLanguage.trim().toLowerCase());
  return isCommandLanguage(command) && base !== null && (base[1] === undefined || base[1] === command);
}

/** 表示用の軽量な継続判定。コードを実行せず、引用・コメント内の構文記号を除いて数える。 */
export function commandPromptLines(lines: readonly string[], language: string): boolean[] {
  const powershell = /^(?:powershell|pwsh|ps1)$/iu.test(language);
  const shell = /^(?:bash|sh|shell|shellscript|zsh|console|terminal)$/iu.test(language);
  // 他言語では従来のバックスラッシュ継続だけを維持する。
  if (!powershell && !shell) return lines.map((_, index) => index === 0 || !/(?:^|[^\\])(?:\\\\)*\\\r?$/u.test(lines[index - 1]));

  const blocks: string[] = [];
  const delimiters: string[] = [];
  let quote = "";
  let continued = false;
  let commandStart = true;
  const escape = powershell ? "`" : "\\";
  return lines.map((line) => {
    const showPrompt = !continued && !quote && blocks.length === 0 && delimiters.length === 0;
    if (!continued && !quote) commandStart = true;
    continued = false;
    let word = "";
    const flush = () => {
      if (!word) return;
      if (shell && commandStart) {
        if (word === "if") blocks.push("fi");
        else if (["for", "while", "until", "select"].includes(word)) blocks.push("done");
        else if (word === "case") blocks.push("esac");
        else if (word === blocks.at(-1)) blocks.pop();
      }
      commandStart = shell && commandStart && ["then", "do", "else", "elif"].includes(word);
      word = "";
    };
    for (let index = 0; index < line.length; index++) {
      const char = line[index];
      if (quote) {
        if (char === escape && quote !== "'") {
          if (index + 1 < line.length) index++;
          continue;
        }
        if (char === quote) {
          if (powershell && line[index + 1] === quote) index++;
          else quote = "";
        }
        continue;
      }
      if (char === escape) {
        if (index + 1 === line.length || (line[index + 1] === "\r" && index + 2 === line.length)) continued = true;
        else { continued = false; word += "_"; index++; }
        continue;
      }
      if (char === "'" || char === '"') { continued = false; word += "_"; quote = char; continue; }
      if (char === "#" && !word) break;
      if (/\s/u.test(char)) { flush(); continue; }
      if (";|&(){}".includes(char)) {
        flush();
        if ("({".includes(char)) delimiters.push(char === "(" ? ")" : "}");
        else if (char === delimiters.at(-1)) delimiters.pop();
        commandStart = true;
        if (char === "|" || (char === "&" && (line[index - 1] === "&" || line[index + 1] === "&"))) continued = true;
        continue;
      }
      // 後続の実コードがあれば、行末operatorによる継続を解除する。
      continued = false;
      word += char;
    }
    flush();
    return showPrompt;
  });
}
