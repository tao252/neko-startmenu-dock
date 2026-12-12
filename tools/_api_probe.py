import json, urllib.request

BASE = "http://127.0.0.1:48916"
spec = json.load(urllib.request.urlopen(BASE + "/openapi.json", timeout=5))

for path in ["/plugin-cli/install", "/plugin-cli/plugins", "/plugin-cli/packages",
             "/plugin-cli/inspect", "/plugins/development",
             "/plugins/development/registrations"]:
    item = spec["paths"].get(path)
    if not item:
        print(f"== {path}: not in spec")
        continue
    print(f"== {path}")
    for method, op in item.items():
        print(f"   {method.upper()} summary={op.get('summary')!r}")
        rb = op.get("requestBody")
        if rb:
            for ct, media in rb.get("content", {}).items():
                schema = media.get("schema", {})
                print(f"   body[{ct}] {json.dumps(schema, ensure_ascii=False)[:400]}")
        for p in op.get("parameters", []):
            print(f"   param {p.get('name')} in={p.get('in')} required={p.get('required')}")

print("== components schema names")
print(", ".join(list(spec.get("components", {}).get("schemas", {}).keys()))[:800])
