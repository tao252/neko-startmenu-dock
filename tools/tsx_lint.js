// 极简 TSX 结构自检：宿主没有提供 @neko/plugin-ui 的类型声明，
// 这里只做文本级检查（括号配平 / 未使用 import / 组件标签配对）。
// 真正的语法错误由宿主 hosted-tsx 编译阶段暴露。
const fs = require("node:fs")
const path = require("node:path")

const file = process.argv[2]
if (!file) {
  console.error("usage: node tsx_lint.js <panel.tsx>")
  process.exit(2)
}
const src = fs.readFileSync(file, "utf8")
const problems = []

function stripStrings(text) {
  let out = ""
  let i = 0
  while (i < text.length) {
    const ch = text[i]
    if (ch === '"' || ch === "'" || ch === "`") {
      const quote = ch
      out += " "
      i += 1
      while (i < text.length && text[i] !== quote) {
        if (text[i] === "\\") i += 1
        i += 1
      }
      i += 1
      continue
    }
    if (ch === "/" && text[i + 1] === "/") {
      while (i < text.length && text[i] !== "\n") i += 1
      continue
    }
    if (ch === "/" && text[i + 1] === "*") {
      i += 2
      while (i < text.length && !(text[i] === "*" && text[i + 1] === "/")) i += 1
      i += 2
      continue
    }
    out += ch
    i += 1
  }
  return out
}

const bare = stripStrings(src)

// 1. 括号配平
for (const [open, close] of [["{", "}"], ["(", ")"], ["[", "]"]]) {
  const opens = (bare.match(new RegExp("\\" + open, "g")) || []).length
  const closes = (bare.match(new RegExp("\\" + close, "g")) || []).length
  if (opens !== closes) problems.push(`括号不配平: ${open}=${opens} ${close}=${closes}`)
}

// 2. import 了但没用到的符号
const importBlocks = [...src.matchAll(/import\s*(?:type\s*)?\{([\s\S]*?)\}\s*from\s*"[^"]+"/g)]
const body = src.replace(/import[\s\S]*?from\s*"[^"]+"\s*/g, "")
for (const block of importBlocks) {
  for (const raw of block[1].split(",")) {
    const name = raw.trim().split(/\s+as\s+/).pop()
    if (!name) continue
    if (!new RegExp("\\b" + name + "\\b").test(body)) problems.push(`import 了但未使用: ${name}`)
  }
}

// 3. 组件标签配对：只认出现在 JSX 位置的 `<Name`。
//    判定 JSX 位置的方式：`<` 前一个非空白字符是 `(`, `{`, `=`, `>`, `,`, `&` 或行首，
//    这样可以自动排除 `type Foo = {...}`、`useForm<Foo>(...)` 这类类型语法。
function isJsxStart(text, index) {
  let k = index - 1
  while (k >= 0 && /\s/.test(text[k])) k -= 1
  if (k < 0) return true
  // JSX 里的 `<Name` 一定出现在这些之后：值或表达式结束符。
  // 排除标识符/点号之后的 <（那是 TS 泛型，如 `useForm<X>`、`foo<Bar>`）。
  // 判定：前一个非空白字符不属于 `[A-Za-z0-9_$.]` 时视为 JSX 开标签。
  return !/[A-Za-z0-9_$.]/.test(text[k])
}

// 泛型参数：`<Foo, Bar>` / `<string, any>` —— 类型上下文里的尖括号
function isGenericArgs(text, ltIndex) {
  const close = text.indexOf(">", ltIndex)
  if (close < 0) return false
  const inner = text.slice(ltIndex + 1, close)
  if (!/^[\w\s,.[\]|&]+$/.test(inner)) return false
  // 泛型之后通常是 `(`（函数调用）或出现 in 类型声明里
  const after = text.slice(close + 1).trimStart()
  return after.startsWith("(") || after.startsWith(">") || after.startsWith("=")
}

function scanTags(text) {
  const stack = []
  const errors = []
  let i = 0
  while (i < text.length) {
    if (text[i] !== "<") {
      i += 1
      continue
    }
    const nextIsSlash = text[i + 1] === "/"
    // 闭合标签 `</X>` 一定在 JSX 里；开标签才需要判断是否处在 JSX 位置
    if (!nextIsSlash && !isJsxStart(text, i)) {
      i += 1
      continue
    }
    let j = i + 1
    const closing = text[j] === "/"
    if (closing) j += 1
    while (j < text.length && /\s/.test(text[j])) j += 1
    const nameStart = j
    while (j < text.length && /[A-Za-z0-9_.$]/.test(text[j])) j += 1
    const name = text.slice(nameStart, j)
    if (!name || !/[A-Z]/.test(name[0])) {
      i += 1
      continue
    }
    // 类型泛型（<string, any> / <T extends X>）不是 JSX
    if (isGenericArgs(text, i)) {
      i = j
      continue
    }
    // 从 name 之后扫到配平的 '>'（属性区的 {} 表达式整体跳过，里面的 ">" 不算结束）
    let k = j
    let end = -1
    while (k < text.length) {
      const ch = text[k]
      if (ch === "{") {
        // 跳过整段 {...}（花括号配平）
        let depth = 0
        while (k < text.length) {
          if (text[k] === "{") depth += 1
          else if (text[k] === "}") {
            depth -= 1
            if (depth === 0) {
              k += 1
              break
            }
          }
          k += 1
        }
        continue
      }
      if (ch === ">") {
        end = k
        break
      }
      k += 1
    }
    if (end < 0) {
      i += 1
      continue
    }
    const selfClose = text.slice(j, end).trimEnd().endsWith("/")
    if (process.env.SMD_TSX_DEBUG) {
      const line = text.slice(0, i).split("\n").length
      console.log(line, closing ? "CLOSE" : selfClose ? "SELF " : "OPEN ", name)
    }
    if (closing) {
      if (!stack.length || stack[stack.length - 1] !== name) {
        errors.push(`闭合标签不匹配: </${name}> 栈顶 ${stack[stack.length - 1] || "(空)"}`)
        return { stack, errors }
      }
      stack.pop()
    } else if (!selfClose) {
      stack.push(name)
    }
    i = end + 1
  }
  return { stack, errors }
}

const scanned = scanTags(bare)
problems.push(...scanned.errors)
if (scanned.stack.length) problems.push(`有未闭合的组件标签: ${scanned.stack.join(" > ")}`)

if (problems.length) {
  console.error(`FAIL ${path.basename(file)}`)
  for (const p of problems) console.error("  - " + p)
  process.exit(1)
}
console.log(`OK ${path.basename(file)} (${src.split("\n").length} 行)`)
