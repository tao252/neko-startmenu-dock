import json, urllib.request, urllib.error, uuid, pathlib

BASE = "http://127.0.0.1:48916"
ZIP = pathlib.Path(r"G:\代码库\猫娘计划插件\dist\startmenu_dock.zip")

spec = json.load(urllib.request.urlopen(BASE + "/openapi.json", timeout=6))
print("body schema:", json.dumps(
    spec["components"]["schemas"].get(
        "Body_plugin_cli_upload_and_install_plugin_cli_upload_and_install_post"),
    ensure_ascii=False))

t = json.load(urllib.request.urlopen(BASE + "/security/csrf-token", timeout=6))["csrf_token"]
b = "----neko" + uuid.uuid4().hex
data = ZIP.read_bytes()
parts = [
    f"--{b}\r\n".encode(),
    b'Content-Disposition: form-data; name="file"; filename="startmenu_dock.zip"\r\n',
    b"Content-Type: application/zip\r\n\r\n",
    data,
    f"\r\n--{b}\r\n".encode(),
    b'Content-Disposition: form-data; name="on_conflict"\r\n\r\n',
    b"fail",
    f"\r\n--{b}--\r\n".encode(),
]
body = b"".join(parts)

req = urllib.request.Request(BASE + "/plugin-cli/upload-and-install", data=body, method="POST")
req.add_header("Content-Type", f"multipart/form-data; boundary={b}")
req.add_header("X-CSRF-Token", t)
try:
    with urllib.request.urlopen(req, timeout=40) as r:
        print("UPLOAD", r.status, r.read().decode("utf-8", "replace")[:800])
except urllib.error.HTTPError as e:
    print("UPLOAD ERR", e.code, e.read().decode("utf-8", "replace")[:800])
