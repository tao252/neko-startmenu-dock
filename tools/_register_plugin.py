import json, urllib.request, urllib.error

BASE = "http://127.0.0.1:48916"
SRC = r"C:\Users\pc\AppData\Local\n.e.k.o\plugins\startmenu_dock"


def req(path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


token = json.loads(req("/security/csrf-token")[1])["csrf_token"]
print("token:", token)

for hname in ["X-CSRF-Token", "X-CSRFToken", "X-CSRF"]:
    code, text = req("/plugins/development/registrations", "POST",
                     {"source_dir": SRC}, {hname: token})
    print(f"[{hname}] {code} {text[:300]}")
    if code == 200:
        break
