const fs = require("node:fs")
const src = fs.readFileSync(process.argv[2], "utf8")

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
const tagRe = /<\s*(\/?)\s*([A-Za-z][A-Za-z0-9_.]*)/g
let m
const events = []
while ((m = tagRe.exec(bare)) !== null) {
  events.push({
    closing: m[1] === "/",
    name: m[2],
    pos: m.index,
    // 截取到本行结尾，便于肉眼核对
    snippet: bare.slice(m.index, m.index + 60).replace(/\s+/g, " "),
  })
}
for (const e of events) {
  const line = bare.slice(0, e.pos).split("\n").length
  console.log(line, e.closing ? "CLOSE" : "OPEN ", e.name, "|", e.snippet)
}
