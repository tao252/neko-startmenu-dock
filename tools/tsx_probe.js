const fs = require("node:fs")
const src = fs.readFileSync(process.argv[2], "utf8")
const idx = src.indexOf("<Grid")
let k = idx - 1
while (k >= 0 && /\s/.test(src[k])) k -= 1
console.log("prev char:", JSON.stringify(src[k]), "code:", src.charCodeAt(k), "pos", idx)
console.log("context:", JSON.stringify(src.slice(Math.max(0, idx - 40), idx + 20)))
